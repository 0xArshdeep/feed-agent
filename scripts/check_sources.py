"""Check candidate source URLs with real requests before they go into sources.yaml.

For each entry: GET it (following redirects manually), then record the status, final
URL, content type, item count and newest item date. An entry passes when it returns
200, does not redirect to a different host, parses with at least one item, and (where
items carry dates) has an item from the last 30 days.

Usage: uv run python scripts/check_sources.py [path/to/candidates.yaml]
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import feedparser
import httpx
import yaml
from selectolax.lexbor import LexborHTMLParser

from agent.config import REPO_ROOT, load_settings
from agent.fetch import USER_AGENT
from agent.log import RunLogger

STALE_AFTER = timedelta(days=30)
MAX_REDIRECTS = 5


@dataclass
class Check:
    id: str
    kind: str
    url: str
    status: int | None = None
    final_url: str = ""
    content_type: str = ""
    items: int = 0
    newest: datetime | None = None
    link_prefix: str = "/"
    problems: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems


def _bare_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def _get(client: httpx.Client, url: str, log: RunLogger, check: Check) -> httpx.Response | None:
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        try:
            resp = client.get(current)
        except httpx.HTTPError as exc:
            log.event("source_check_error", id=check.id, url=current, error=repr(exc))
            check.problems.append(f"request failed: {type(exc).__name__}")
            return None
        log.event("fetch", id=check.id, url=current, status=resp.status_code)
        location = resp.headers.get("location")
        if resp.is_redirect and location:
            current = urljoin(current, location)
            continue
        check.final_url = current
        return resp
    check.problems.append("too many redirects")
    return None


def _from_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _parse(check: Check, resp: httpx.Response, client: httpx.Client, log: RunLogger) -> None:
    if check.kind == "feed":
        parsed = feedparser.parse(resp.content)
        if parsed.bozo and not parsed.entries:
            check.problems.append(f"feed parse error: {type(parsed.bozo_exception).__name__}")
            return
        check.items = len(parsed.entries)
        dates = [
            datetime(*t[:6], tzinfo=UTC)
            for e in parsed.entries
            if (t := e.get("published_parsed") or e.get("updated_parsed"))
        ]
        check.newest = max(dates, default=None)
    elif check.kind == "json_kev":
        vulns = resp.json().get("vulnerabilities", [])
        check.items = len(vulns)
        check.newest = max((_from_ts(v.get("dateAdded")) for v in vulns), default=None)
    elif check.kind == "json_ghsa":
        advisories = resp.json()
        check.items = len(advisories)
        check.newest = max(
            (d for a in advisories if (d := _from_ts(a.get("published_at")))), default=None
        )
    elif check.kind == "json_hn":
        ids = resp.json()
        check.items = len(ids)
        if ids:
            item_url = f"https://hacker-news.firebaseio.com/v0/item/{ids[0]}.json"
            item = _get(client, item_url, log, check)
            if item is not None and item.status_code == 200:
                check.newest = datetime.fromtimestamp(item.json().get("time", 0), tz=UTC)
            check.final_url = str(resp.url)
    elif check.kind == "html":
        prefix = check.link_prefix
        base = check.final_url
        links = {
            urljoin(base, a.attributes.get("href") or "")
            for a in LexborHTMLParser(resp.text).css("a[href]")
        }
        posts = {
            u
            for u in links
            if _bare_host(u) == _bare_host(base)
            and urlsplit(u).path.startswith(prefix)
            and urlsplit(u).path.rstrip("/") != prefix.rstrip("/")
        }
        check.items = len(posts)
    else:
        check.problems.append(f"unknown kind: {check.kind}")


def run(candidates_path: Path) -> list[Check]:
    settings = load_settings()
    log = RunLogger(REPO_ROOT / settings.paths.logs_dir)
    log.event("source_check_start", candidates=str(candidates_path))
    entries = yaml.safe_load(candidates_path.read_text(encoding="utf-8"))["candidates"]
    now = datetime.now(UTC)
    results: list[Check] = []
    with httpx.Client(
        timeout=settings.limits.request_timeout_seconds,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=False,
    ) as client:
        for entry in entries:
            check = Check(
                id=entry["id"],
                kind=entry["kind"],
                url=entry["url"].strip(),
                link_prefix=entry.get("link_prefix", "/"),
            )
            resp = _get(client, check.url, log, check)
            if resp is not None:
                check.status = resp.status_code
                check.content_type = resp.headers.get("content-type", "").split(";")[0]
                if _bare_host(check.final_url) != _bare_host(check.url):
                    check.problems.append("redirects to a different host")
                if resp.status_code != 200:
                    check.problems.append(f"HTTP {resp.status_code}")
                else:
                    try:
                        _parse(check, resp, client, log)
                    except (ValueError, json.JSONDecodeError) as exc:
                        check.problems.append(f"parse error: {type(exc).__name__}")
                    if check.items == 0 and not check.problems:
                        check.problems.append("no items")
                    if check.newest and now - check.newest > STALE_AFTER:
                        check.problems.append("stale: newest item older than 30 days")
            log.event(
                "source_check",
                id=check.id,
                url=check.url,
                final_url=check.final_url,
                status=check.status,
                content_type=check.content_type,
                items=check.items,
                newest=check.newest.isoformat() if check.newest else None,
                passed=check.passed,
                problems=check.problems,
            )
            results.append(check)
    return results


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "scripts/source_candidates.yaml"
    results = run(path)
    print("| id | result | status | final URL | content type | items | newest | problems |")
    print("|---|---|---|---|---|---|---|---|")
    for c in results:
        newest = c.newest.strftime("%Y-%m-%d") if c.newest else "n/a"
        result = "PASS" if c.passed else "FAIL"
        cells = [c.id, result, c.status or "-", c.final_url or "-", c.content_type or "-"]
        cells += [c.items, newest, "; ".join(c.problems) or "-"]
        print("| " + " | ".join(str(x) for x in cells) + " |")
    return 0 if all(c.passed for c in results) else 1


if __name__ == "__main__":
    sys.exit(main())
