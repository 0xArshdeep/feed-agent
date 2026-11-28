"""RSS and Atom feeds."""

from __future__ import annotations

from datetime import UTC, datetime

import feedparser

from agent.models import Item
from agent.text import clean_ws, html_to_text

SUMMARY_CHARS = 1500


def _entry_time(entry) -> datetime | None:
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime(*t[:6], tzinfo=UTC) if t else None


def parse_feed(body: bytes, source_id: str, since: datetime) -> list[Item]:
    """Items published at or after ``since``. Undated entries are skipped, since a feed
    that carries no dates cannot be bounded to the lookback window."""
    parsed = feedparser.parse(body)
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"feed parse error: {type(parsed.bozo_exception).__name__}")
    items: list[Item] = []
    for entry in parsed.entries:
        link = entry.get("link")
        title = clean_ws(entry.get("title", ""))
        published = _entry_time(entry)
        if not link or not title or published is None or published < since:
            continue
        summary = html_to_text(entry.get("summary", ""))[:SUMMARY_CHARS]
        items.append(
            Item(source=source_id, url=link, title=title, published=published, summary=summary)
        )
    return items
