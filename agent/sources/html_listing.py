"""Blog listing pages for sources without a feed.

Post links are anchors on the same host whose path starts with the source's
``link_prefix``. Listing pages carry no reliable dates, so these items are undated;
the pipeline marks every link as seen on a source's first run, and from then on only
links that were not on the page before are new.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from agent.models import Item
from agent.text import extract_links


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def parse_listing(html: str, base_url: str, source_id: str, link_prefix: str) -> list[Item]:
    prefix = link_prefix.rstrip("/")
    items: list[Item] = []
    for url, text in extract_links(html, base_url):
        path = urlsplit(url).path.rstrip("/")
        if _host(url) != _host(base_url) or not path.startswith(prefix + "/"):
            continue
        title = text or path.rsplit("/", 1)[-1]
        items.append(Item(source=source_id, url=url, title=title))
    return items
