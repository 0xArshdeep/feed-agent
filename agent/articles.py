"""Fetch the article behind an item so scoring and the brief see its text, not just the
feed teaser. Fetches go through the same Fetcher policy as everything else."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from agent.fetch import FetchDenied, Fetcher, FetchResult
from agent.log import RunLogger
from agent.models import Item
from agent.text import clean_ws, extract_links, html_to_text

PAGE_CHARS = 8000
MAX_LINKS = 40


@dataclass(frozen=True)
class Article:
    url: str
    final_url: str
    text: str
    links: tuple[tuple[str, str], ...]


_TEXTUAL = ("html", "xml", "json")


def is_textual(result: FetchResult) -> bool:
    """True for HTML, XML, JSON and text/*; False for PDFs and other binary bodies."""
    ct = result.content_type.split(";", 1)[0].strip().lower()
    if ct:
        return ct.startswith("text/") or any(t in ct for t in _TEXTUAL)
    head = result.body[:1024]
    return not head.startswith(b"%PDF") and b"\x00" not in head


def page_text(result: FetchResult, limit: int = PAGE_CHARS) -> str:
    """Readable text of a response, or "" for unsupported (binary) content."""
    if not is_textual(result):
        return ""
    if "html" in result.content_type or result.text.lstrip().startswith("<"):
        return html_to_text(result.text)[:limit]
    return clean_ws(result.text)[:limit]


def fetch_article(item: Item, fetcher: Fetcher, logger: RunLogger) -> Article | None:
    """Fetch the item URL. Links found on an allowlisted page become one-hop targets
    (a later primary-source fetch may use them)."""
    try:
        result = fetcher.get(item.url, purpose="article")
    except (FetchDenied, httpx.HTTPError) as exc:
        logger.event("article_fetch_failed", item_id=item.id, url=item.url, error=str(exc))
        return None
    if result.status != 200:
        logger.event("article_fetch_failed", item_id=item.id, url=item.url, status=result.status)
        return None
    if not is_textual(result):
        logger.event(
            "article_fetch_failed",
            item_id=item.id,
            url=item.url,
            error=f"unsupported content type: {result.content_type or 'unknown'}",
        )
        return None
    text = page_text(result)
    links: list[tuple[str, str]] = []
    if "html" in result.content_type or result.text.lstrip().startswith("<"):
        links = extract_links(result.text, result.final_url, main_only=True)[:MAX_LINKS]
        fetcher.allow_links_from(result, [u for u, _ in links])
    logger.event(
        "article_fetched", item_id=item.id, url=item.url, chars=len(text), links=len(links)
    )
    return Article(item.url, result.final_url, text, tuple(links))


def fetch_articles(
    items: Sequence[Item], fetcher: Fetcher, logger: RunLogger
) -> dict[str, Article]:
    out: dict[str, Article] = {}
    for item in items:
        article = fetch_article(item, fetcher, logger)
        if article is not None and article.text:
            out[item.id] = article
    return out
