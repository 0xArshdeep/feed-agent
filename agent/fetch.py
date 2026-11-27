"""HTTP fetching with a host allowlist, a one-hop rule, hard caps and URL logging.

Policy:
- Depth 0: any URL whose host is in the allowlist (hosts from sources.yaml).
- Depth 1: a URL on any other host, only if it was registered as a link found in a
  depth-0 response via ``allow_links_from``.
- Depth 2 (primary hosts): a URL on a trusted first-party docs/advisory host
  (``primary_hosts`` in sources.yaml), only if it was found as a link on a depth-0 or
  depth-1 page. This lets the agent reach the primary source behind an article that
  was itself one hop out. A page on a primary host never registers links.
- Depth-1 pages register only primary-host links; depth-2 pages register nothing. So
  the agent reaches at most one arbitrary host past the allowlist, plus primary hosts.
- Redirects are followed manually and each hop is re-checked: a redirect may go to an
  allowlisted host, or, for a depth-1 or depth-2 fetch, stay on the same host.
- Only http(s), no credentials in URLs, no IP-literal or localhost targets.
- Every attempt, allowed or denied, is written to the run log.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from agent.config import Limits
from agent.log import RunLogger

USER_AGENT = "feed-agent/0.1 (personal reading-list bot)"


class FetchDenied(Exception):
    """The URL is outside policy or a cap was reached."""


class FetchCapReached(FetchDenied):
    """A per-run fetch cap was reached."""


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    depth: int

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def host_of(url: str) -> str | None:
    host = urlsplit(url).hostname
    return normalize_host(host) if host else None


def _policy_violation(url: str) -> str | None:
    """Return a reason if the URL is never fetchable, else None."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return f"scheme not allowed: {parts.scheme or '(none)'}"
    if parts.username or parts.password:
        return "credentials in URL"
    host = parts.hostname
    if not host:
        return "no host"
    if normalize_host(host) == "localhost" or normalize_host(host).endswith(".localhost"):
        return "localhost target"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return None
    return "IP-literal target"


class Fetcher:
    def __init__(
        self,
        allowed_hosts: Iterable[str],
        limits: Limits,
        logger: RunLogger,
        client: httpx.Client | None = None,
        primary_hosts: Iterable[str] = (),
    ) -> None:
        self.allowed_hosts = frozenset(normalize_host(h) for h in allowed_hosts)
        self.primary_hosts = frozenset(normalize_host(h) for h in primary_hosts)
        self.limits = limits
        self.logger = logger
        self.client = client or httpx.Client(
            timeout=limits.request_timeout_seconds,
            headers={"User-Agent": USER_AGENT},
        )
        self._one_hop: set[str] = set()
        self._primary_links: set[str] = set()
        self.fetch_count = 0
        self.primary_fetch_count = 0

    def allow_links_from(self, parent: FetchResult, links: Iterable[str]) -> int:
        """Register links found in a response. From a depth-0 page any link becomes
        fetchable (depth 1); from a depth-1 page only links to primary hosts do
        (depth 2); a depth-2 page registers nothing."""
        if parent.depth >= 2:
            self.logger.event("one_hop_rejected", parent=parent.final_url, reason="parent depth")
            return 0
        added = primary = 0
        for link in links:
            absolute, _ = urldefrag(urljoin(parent.final_url, link.strip()))
            if _policy_violation(absolute) is not None:
                continue
            if host_of(absolute) in self.primary_hosts:
                if absolute not in self._primary_links:
                    self._primary_links.add(absolute)
                    primary += 1
            elif parent.depth == 0 and absolute not in self._one_hop:
                self._one_hop.add(absolute)
                added += 1
        self.logger.event(
            "one_hop_registered",
            parent=parent.final_url,
            parent_depth=parent.depth,
            count=added,
            primary=primary,
        )
        return added + primary

    def _deny(self, url: str, reason: str, cap: bool = False) -> FetchDenied:
        self.logger.event("fetch_denied", url=url, reason=reason)
        return (FetchCapReached if cap else FetchDenied)(f"{reason}: {url}")

    def _depth_for(self, url: str) -> int:
        reason = _policy_violation(url)
        if reason:
            raise self._deny(url, reason)
        if host_of(url) in self.allowed_hosts:
            return 0
        clean = urldefrag(url)[0]
        if clean in self._primary_links:
            return 2
        if clean in self._one_hop:
            return 1
        raise self._deny(url, "host not allowlisted and not a registered one-hop link")

    def _redirect_allowed(self, origin_url: str, target: str, depth: int) -> str | None:
        reason = _policy_violation(target)
        if reason:
            return reason
        target_host = host_of(target)
        if target_host in self.allowed_hosts:
            return None
        if depth >= 1 and target_host == host_of(origin_url):
            return None
        return "redirect to a host outside policy"

    def get(self, url: str) -> FetchResult:
        depth = self._depth_for(url)
        if depth >= 1:
            if self.primary_fetch_count >= self.limits.max_primary_fetches:
                raise self._deny(url, "max_primary_fetches reached", cap=True)
            self.primary_fetch_count += 1

        current = url
        for hop in range(self.limits.max_redirects + 1):
            if self.fetch_count >= self.limits.max_fetches:
                raise self._deny(current, "max_fetches reached", cap=True)
            self.fetch_count += 1
            try:
                status, headers, body = self._request(current)
            except httpx.HTTPError as exc:
                self.logger.event(
                    "fetch_error", url=current, requested=url, depth=depth, error=repr(exc)
                )
                raise
            self.logger.event(
                "fetch",
                url=current,
                requested=url,
                depth=depth,
                hop=hop,
                status=status,
                bytes=len(body),
            )
            location = headers.get("location")
            if 300 <= status < 400 and location:
                target = urldefrag(urljoin(current, location))[0]
                reason = self._redirect_allowed(url, target, depth)
                if reason:
                    raise self._deny(target, reason)
                current = target
                continue
            return FetchResult(
                url=url,
                final_url=current,
                status=status,
                content_type=headers.get("content-type", ""),
                body=body,
                depth=depth,
            )
        raise self._deny(current, "max_redirects exceeded")

    def _request(self, url: str) -> tuple[int, httpx.Headers, bytes]:
        cap = self.limits.max_response_bytes
        with self.client.stream("GET", url, follow_redirects=False) as resp:
            chunks: list[bytes] = []
            size = 0
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > cap:
                    raise self._deny(url, f"response larger than {cap} bytes")
                chunks.append(chunk)
            return resp.status_code, resp.headers, b"".join(chunks)
