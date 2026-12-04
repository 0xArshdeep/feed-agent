"""Source config, keyword filtering and dispatch to one adapter per source kind."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.config import REPO_ROOT
from agent.fetch import Fetcher, FetchResult, host_of
from agent.models import Item
from agent.sources import feed, html_listing, json_api

DEFAULT_SOURCES = REPO_ROOT / "config" / "sources.yaml"

_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

Kind = Literal["feed", "json_kev", "json_ghsa", "json_hn_algolia", "html"]


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    kind: Kind
    url: str
    verified: date
    keywords: tuple[str, ...] = ()
    link_prefix: str | None = None
    # Hosts this source's items live on when they differ from the feed host (e.g. a
    # feed served from a feed proxy). Treated as allowlisted, like the feed host.
    extra_hosts: tuple[str, ...] = ()

    @field_validator("extra_hosts")
    @classmethod
    def _bare_hostnames(cls, hosts: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(h.strip().lower() for h in hosts)
        bad = [h for h in cleaned if not _HOST.match(h)]
        if bad:
            raise ValueError(f"extra_hosts must be bare hostnames: {bad}")
        return cleaned


MAX_PRIMARY_HOSTS = 10


def load_primary_hosts(path: Path = DEFAULT_SOURCES) -> list[str]:
    """Trusted first-party docs/advisory hosts (bare hostnames, no scheme or path)."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    hosts = [str(h).strip().lower() for h in doc.get("primary_hosts") or []]
    bad = [h for h in hosts if not _HOST.match(h)]
    if bad:
        raise ValueError(f"primary_hosts must be bare hostnames: {bad}")
    if len(hosts) > MAX_PRIMARY_HOSTS:
        raise ValueError(f"primary_hosts is capped at {MAX_PRIMARY_HOSTS} entries")
    return hosts


def load_sources(path: Path = DEFAULT_SOURCES) -> list[SourceConfig]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    sources = [SourceConfig.model_validate(s) for s in doc["sources"]]
    ids = [s.id for s in sources]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate source id in sources.yaml")
    return sources


def allowed_hosts(sources: list[SourceConfig]) -> set[str]:
    hosts = {h for s in sources if (h := host_of(s.url))}
    hosts.update(h for s in sources for h in s.extra_hosts)
    return hosts


def is_web_url(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def keyword_match(keywords: tuple[str, ...], *texts: str) -> bool:
    if not keywords:
        return True
    haystack = " ".join(texts)
    pattern = r"\b(?:" + "|".join(re.escape(k) for k in keywords) + r")\b"
    return re.search(pattern, haystack, re.IGNORECASE) is not None


Parser = Callable[[FetchResult, SourceConfig, datetime], list[Item]]

PARSERS: dict[str, Parser] = {
    "feed": lambda r, s, since: feed.parse_feed(r.body, s.id, since),
    "json_kev": lambda r, s, since: json_api.parse_kev(r.body, s.id, since),
    "json_ghsa": lambda r, s, since: json_api.parse_ghsa(r.body, s.id, since),
    "json_hn_algolia": lambda r, s, since: json_api.parse_hn_algolia(r.body, s.id, since),
    "html": lambda r, s, since: html_listing.parse_listing(
        r.text, r.final_url, s.id, s.link_prefix or "/"
    ),
}


def collect_source(source: SourceConfig, fetcher: Fetcher, since: datetime) -> list[Item]:
    """Fetch one source, parse it, apply its keyword filter, and register item links as
    one-hop targets (they were found in an allowlisted response)."""
    result = fetcher.get(source.url)
    if result.status != 200:
        raise RuntimeError(f"HTTP {result.status} from {source.id}")
    items = PARSERS[source.kind](result, source, since)
    # Only http(s) item links: a feed could carry javascript:, data: or file: links.
    items = [i for i in items if is_web_url(i.url)]
    items = [i for i in items if keyword_match(source.keywords, i.title, i.summary)]
    fetcher.allow_links_from(result, [i.url for i in items])
    return items
