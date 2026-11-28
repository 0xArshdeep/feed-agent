"""HTML to text and link extraction."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

_WS = re.compile(r"\s+")
_DROP = "script, style, noscript, svg, nav, footer, header, form, iframe"


def clean_ws(text: str) -> str:
    return _WS.sub(" ", text).strip()


def html_to_text(html: str) -> str:
    """Visible text of an HTML fragment or page, whitespace collapsed."""
    if "<" not in html:
        return clean_ws(html)
    tree = LexborHTMLParser(html)
    for node in tree.css(_DROP):
        node.decompose()
    # Pages often have several <article> blocks (ads, related posts); use the one with
    # the most text, falling back to <body>.
    candidates = [clean_ws(n.text(separator=" ")) for n in tree.css("article, main")]
    if candidates:
        return max(candidates, key=len)
    root = tree.body or tree.root
    return clean_ws(root.text(separator=" ") if root else "")


def extract_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """(absolute URL, anchor text) for each http(s) link, in first-seen order. A URL linked
    more than once (e.g. image and title) keeps its longest anchor text."""
    links: dict[str, str] = {}
    for a in LexborHTMLParser(html).css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        try:
            url = urljoin(base_url, href).split("#", 1)[0]
        except ValueError:
            continue
        if not url.startswith(("http://", "https://")):
            continue
        text = clean_ws(a.text(separator=" "))
        if len(text) > len(links.get(url, "")):
            links[url] = text
        else:
            links.setdefault(url, text)
    return list(links.items())
