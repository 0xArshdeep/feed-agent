"""HTML to text and link extraction."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

_WS = re.compile(r"\s+")
_DROP = "script, style, noscript, svg, nav, footer, header, form, iframe"


def clean_ws(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _main_node(tree: LexborHTMLParser):
    """The page's main content block: the <article>/<main> element with the most text
    (pages often have several, e.g. ads or related posts), else <body>. Navigation,
    scripts and similar chrome are removed first."""
    for node in tree.css(_DROP):
        node.decompose()
    candidates = tree.css("article, main")
    if candidates:
        return max(candidates, key=lambda n: len(clean_ws(n.text(separator=" "))))
    return tree.body or tree.root


def html_to_text(html: str) -> str:
    """Visible text of the main content of an HTML fragment or page."""
    if "<" not in html:
        return clean_ws(html)
    node = _main_node(LexborHTMLParser(html))
    return clean_ws(node.text(separator=" ") if node else "")


def extract_links(html: str, base_url: str, main_only: bool = False) -> list[tuple[str, str]]:
    """(absolute URL, anchor text) for each http(s) link, in first-seen order. A URL linked
    more than once (e.g. image and title) keeps its longest anchor text. With
    ``main_only``, only links inside the main content block (see ``html_to_text``) are
    returned, so navigation, social and ad links don't crowd out the article's sources."""
    tree = LexborHTMLParser(html)
    scope = _main_node(tree) if main_only else tree
    links: dict[str, str] = {}
    for a in scope.css("a[href]") if scope else []:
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
