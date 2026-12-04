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
- Only http(s), no credentials in URLs, no IP-literal, numeric or localhost hosts, and
  every hostname must resolve only to public addresses (checked before each request,
  redirects included). Malformed URLs are denied, never raised.
- The connection itself goes to an address that passed that check: the default client's
  transport resolves the host once at connect time, rejects it if any address is not
  public, and connects to a vetted IP (TLS still verifies the hostname). A DNS answer
  that changes between the check and the connection cannot redirect the request to a
  private, loopback or link-local address.
- Article fetches before scoring are budgeted separately from primary-source fetches,
  so prefetching cannot use up the primary-source budget.
- Every attempt, allowed or denied, is written to the run log.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlsplit

import httpcore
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
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return normalize_host(host) if host else None


_NUMERIC_HOST = re.compile(r"^(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+))*$", re.IGNORECASE)


def resolve_host(host: str) -> list[str]:
    """All addresses the host resolves to. Replaced in tests."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


def address_violation(host: str) -> tuple[list[str], str | None]:
    """Resolve ``host`` once. Return (addresses, None) if every address is public, else
    ([], reason)."""
    try:
        addresses = resolve_host(host)
    except (OSError, UnicodeError):
        return [], "host did not resolve"
    if not addresses:
        return [], "host did not resolve"
    for addr in addresses:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped  # judge ::ffff:a.b.c.d by the IPv4 address it reaches
        if not ip.is_global or ip.is_multicast:
            return [], f"host resolves to a non-public address ({ip})"
    return addresses, None


PINNED_DENY = "connect-time address check failed"


class PinnedBackend(httpcore.NetworkBackend):
    """Network backend that connects only to addresses vetted at connect time.

    httpcore passes the URL's hostname to ``connect_tcp``; this backend resolves it
    once, refuses if any address is non-public, and opens the socket to a vetted IP.
    TLS (SNI and certificate checks) still uses the hostname, which httpcore passes to
    ``start_tls`` separately.
    """

    def __init__(self, inner: httpcore.NetworkBackend | None = None) -> None:
        self._inner = inner or httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        addresses, reason = address_violation(normalize_host(host))
        if reason:
            raise httpcore.ConnectError(f"{PINNED_DENY}: {reason}")
        error: Exception | None = None
        for addr in addresses:
            try:
                return self._inner.connect_tcp(addr, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc  # try the next vetted address, as socket.create_connection does
        raise error or httpcore.ConnectError("no address to connect to")

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("unix sockets are not allowed")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class PinnedTransport(httpx.HTTPTransport):
    """httpx transport whose connection pool uses ``PinnedBackend``. Never uses a proxy:
    a proxy would make the connect-time check apply to the proxy, not the target."""

    def __init__(self, backend: httpcore.NetworkBackend | None = None) -> None:
        super().__init__(trust_env=False)
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=PinnedBackend(backend),
        )


def make_client(limits: Limits, backend: httpcore.NetworkBackend | None = None) -> httpx.Client:
    """The HTTP client used for all fetches in a real run."""
    return httpx.Client(
        transport=PinnedTransport(backend),
        timeout=limits.request_timeout_seconds,
        headers={"User-Agent": USER_AGENT},
        trust_env=False,
    )


def _policy_violation(url: str) -> str | None:
    """Return a reason if the URL is never fetchable, else None."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # raises ValueError on a malformed or out-of-range port
    except ValueError:
        return "malformed URL"
    if parts.scheme not in ("http", "https"):
        return f"scheme not allowed: {parts.scheme or '(none)'}"
    if parts.username or parts.password:
        return "credentials in URL"
    if not host:
        return "no host"
    host = normalize_host(host)
    if host == "localhost" or host.endswith(".localhost"):
        return "localhost target"
    if _NUMERIC_HOST.match(host):
        return "numeric host"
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
        self.client = client or make_client(limits)
        self._one_hop: set[str] = set()
        self._primary_links: set[str] = set()
        self.fetch_count = 0
        self.primary_fetch_count = 0
        self.article_fetch_count = 0

    def allow_links_from(self, parent: FetchResult, links: Iterable[str]) -> int:
        """Register links found in a response. From a depth-0 page any link becomes
        fetchable (depth 1); from a depth-1 page only links to primary hosts do
        (depth 2); a depth-2 page registers nothing."""
        if parent.depth >= 2:
            self.logger.event("one_hop_rejected", parent=parent.final_url, reason="parent depth")
            return 0
        added = primary = 0
        for link in links:
            try:
                absolute, _ = urldefrag(urljoin(parent.final_url, link.strip()))
            except ValueError:
                continue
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

    def _address_violation(self, url: str) -> str | None:
        host = host_of(url)
        if not host:
            return "no host"
        return address_violation(host)[1]

    def get(self, url: str, *, purpose: str = "primary") -> FetchResult:
        """Fetch a URL under the policy. ``purpose="article"`` marks the pre-scoring
        article fetch, which is bounded by the scoring cap instead of the primary-source
        budget."""
        depth = self._depth_for(url)
        if depth >= 1:
            if purpose == "article":
                self.article_fetch_count += 1
            else:
                if self.primary_fetch_count >= self.limits.max_primary_fetches:
                    raise self._deny(url, "max_primary_fetches reached", cap=True)
                self.primary_fetch_count += 1

        current = url
        for hop in range(self.limits.max_redirects + 1):
            if self.fetch_count >= self.limits.max_fetches:
                raise self._deny(current, "max_fetches reached", cap=True)
            self.fetch_count += 1
            reason = self._address_violation(current)
            if reason:
                raise self._deny(current, reason)
            try:
                status, headers, body = self._request(current)
            except httpx.InvalidURL as exc:
                raise self._deny(current, f"invalid URL ({exc})") from exc
            except httpx.ConnectError as exc:
                if PINNED_DENY in str(exc):
                    raise self._deny(current, str(exc)) from exc
                self.logger.event(
                    "fetch_error", url=current, requested=url, depth=depth, error=repr(exc)
                )
                raise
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
                try:
                    target = urldefrag(urljoin(current, location))[0]
                except ValueError as exc:
                    raise self._deny(location, "malformed redirect") from exc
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
