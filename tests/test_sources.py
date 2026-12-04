from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from agent.fetch import Fetcher
from agent.sources import (
    DEFAULT_SOURCES,
    SourceConfig,
    allowed_hosts,
    collect_source,
    keyword_match,
    load_sources,
)
from agent.sources.feed import parse_feed
from agent.sources.html_listing import parse_listing
from agent.sources.json_api import parse_ghsa, parse_hn_algolia, parse_kev
from agent.text import extract_links, html_to_text

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(hours=36)

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Fresh  post about MCP</title><link>https://blog.example.org/fresh</link>
  <pubDate>Wed, 26 Nov 2026 08:00:00 GMT</pubDate>
  <description>&lt;p&gt;Body with &lt;b&gt;html&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>Old post</title><link>https://blog.example.org/old</link>
  <pubDate>Mon, 10 Nov 2026 08:00:00 GMT</pubDate></item>
<item><title>Undated post</title><link>https://blog.example.org/undated</link></item>
<item><title></title><link>https://blog.example.org/untitled</link>
  <pubDate>Wed, 26 Nov 2026 08:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>
<entry><title>Atom entry</title><link href="https://a.example.org/e1"/>
<updated>2026-11-26T01:00:00Z</updated><summary>Sum</summary></entry>
</feed>"""


def test_parse_rss_filters_by_date_and_cleans_html():
    items = parse_feed(RSS, "blog", SINCE)
    assert [i.url for i in items] == ["https://blog.example.org/fresh"]
    assert items[0].title == "Fresh post about MCP"
    assert items[0].summary == "Body with html"
    assert items[0].source == "blog"


def test_parse_atom_uses_updated():
    items = parse_feed(ATOM, "a", SINCE)
    assert len(items) == 1 and items[0].published == datetime(2026, 11, 26, 1, 0, tzinfo=UTC)


def test_parse_feed_garbage_raises():
    with pytest.raises(ValueError):
        parse_feed(b"\x00not xml at all<<<", "x", SINCE)


def test_parse_kev():
    body = json.dumps(
        {
            "vulnerabilities": [
                {
                    "cveID": "CVE-2026-0001",
                    "vendorProject": "Acme",
                    "product": "Gateway",
                    "vulnerabilityName": "Auth Bypass",
                    "dateAdded": "2026-11-25",
                    "shortDescription": "Bypass.",
                    "requiredAction": "Patch.",
                },
                {"cveID": "CVE-2020-0002", "dateAdded": "2020-01-01"},
            ]
        }
    ).encode()
    items = parse_kev(body, "kev", SINCE)
    assert len(items) == 1
    assert items[0].url == "https://nvd.nist.gov/vuln/detail/CVE-2026-0001"
    assert items[0].title == "CVE-2026-0001: Acme Gateway - Auth Bypass"
    assert "Required action: Patch." in items[0].summary


def test_parse_ghsa():
    body = json.dumps(
        [
            {
                "ghsa_id": "GHSA-aaaa-bbbb-cccc",
                "html_url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc",
                "summary": "Prompt injection in agent toolkit",
                "description": "Details",
                "severity": "high",
                "cve_id": "CVE-2026-1",
                "published_at": "2026-11-26T02:00:00Z",
                "vulnerabilities": [{"package": {"ecosystem": "pip", "name": "agentkit"}}],
            },
            {
                "ghsa_id": "GHSA-old",
                "html_url": "https://github.com/advisories/GHSA-old",
                "published_at": "2026-01-01T00:00:00Z",
            },
        ]
    ).encode()
    items = parse_ghsa(body, "ghsa", SINCE)
    assert len(items) == 1
    assert items[0].title == "GHSA-aaaa-bbbb-cccc (high): Prompt injection in agent toolkit"
    assert "pip:agentkit" in items[0].summary


def test_parse_hn_algolia_uses_article_url_or_discussion():
    body = json.dumps(
        {
            "hits": [
                {
                    "objectID": "1",
                    "title": "Show HN: agent sandbox",
                    "url": "https://x.test/a",
                    "created_at": "2026-11-26T03:00:00Z",
                    "points": 50,
                },
                {
                    "objectID": "2",
                    "title": "Ask HN: secrets?",
                    "created_at": "2026-11-26T03:00:00Z",
                },
                {"objectID": "3", "title": "Old", "created_at": "2026-11-01T00:00:00Z"},
            ]
        }
    ).encode()
    items = parse_hn_algolia(body, "hn", SINCE)
    assert [i.url for i in items] == ["https://x.test/a", "https://news.ycombinator.com/item?id=2"]


LISTING = """<html><body><nav><a href="/news">News</a></nav>
<a href="/news/post-one"><img src="x.png"></a>
<a href="/news/post-one">Post one: a longer title</a>
<a href="https://www.example.org/news/post-two/">Post two</a>
<a href="/news/">All news</a>
<a href="https://other.example/news/foreign">Foreign</a>
<a href="/careers/job">Job</a>
</body></html>"""


def test_parse_listing_same_host_prefix_dedup():
    items = parse_listing(LISTING, "https://www.example.org/news", "lab", "/news/")
    assert {i.url: i.title for i in items} == {
        "https://www.example.org/news/post-one": "Post one: a longer title",
        "https://www.example.org/news/post-two/": "Post two",
    }
    assert all(i.published is None for i in items)


def test_html_to_text_drops_scripts_and_nav():
    html = "<html><nav>menu</nav><article><p>Hello</p><script>x()</script> world</article></html>"
    assert html_to_text(html) == "Hello world"


def test_extract_links_absolute_and_filtered():
    html = '<a href="/a#x">A</a><a href="mailto:x@y">m</a><a href="https://b.test/">B</a>'
    assert extract_links(html, "https://h.test/p/") == [
        ("https://h.test/a", "A"),
        ("https://b.test/", "B"),
    ]


@pytest.mark.parametrize(
    ("keywords", "text", "expected"),
    [
        ((), "anything", True),
        (("mcp",), "New MCP server flaw", True),
        (("ai",), "Maintainers said", False),  # whole words only
        (("prompt injection",), "A prompt  injection", False),
        (("prompt injection",), "Prompt injection in X", True),
    ],
)
def test_keyword_match(keywords, text, expected):
    assert keyword_match(keywords, text) is expected


def test_repo_sources_yaml_is_valid():
    sources = load_sources(DEFAULT_SOURCES)
    assert len(sources) >= 15
    assert "msrc_blog" not in {s.id for s in sources}
    hosts = allowed_hosts(sources)
    assert "hn.algolia.com" in hosts and "www.cisa.gov" in hosts


def test_collect_source_filters_keywords_and_registers_one_hop(limits, logger):
    body = json.dumps(
        {
            "hits": [
                {
                    "objectID": "1",
                    "title": "New MCP exploit",
                    "url": "https://x.test/a",
                    "created_at": NOW.isoformat(),
                },
                {
                    "objectID": "2",
                    "title": "Gardening tips",
                    "url": "https://y.test/b",
                    "created_at": NOW.isoformat(),
                },
            ]
        }
    )
    src = SourceConfig(
        id="hn",
        kind="json_hn_algolia",
        url="https://hn.example/api",
        verified="2026-11-26",
        keywords=("mcp",),
    )

    def handler(request):
        if str(request.url) == "https://hn.example/api":
            return httpx.Response(200, text=body)
        return httpx.Response(200, text="article")

    fetcher = Fetcher(
        allowed_hosts([src]),
        limits,
        logger,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    items = collect_source(src, fetcher, SINCE)
    assert [i.title for i in items] == ["New MCP exploit"]
    assert fetcher.get("https://x.test/a").depth == 1
    with pytest.raises(Exception, match="not allowlisted"):
        fetcher.get("https://y.test/b")


def test_parse_kev_includes_whole_start_day_even_with_microseconds():
    body = json.dumps(
        {"vulnerabilities": [{"cveID": "CVE-2026-9", "dateAdded": "2026-11-25"}]}
    ).encode()
    since = datetime(2026, 11, 25, 8, 28, 12, 674429, tzinfo=UTC)
    assert len(parse_kev(body, "kev", since)) == 1


def test_load_primary_hosts_from_repo():
    from agent.sources import load_primary_hosts

    hosts = load_primary_hosts(DEFAULT_SOURCES)
    assert 1 <= len(hosts) <= 10
    assert "github.com" not in hosts  # user-generated content is not a trusted primary host


@pytest.mark.parametrize(
    "bad", ["https://docs.example.org", "docs.example.org/path", "localhost", "1.2.3.4"]
)
def test_load_primary_hosts_rejects_non_hostnames(tmp_path, bad):
    from agent.sources import load_primary_hosts

    path = tmp_path / "s.yaml"
    path.write_text(f"sources: []\nprimary_hosts: ['{bad}']\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_primary_hosts(path)


def test_load_primary_hosts_capped(tmp_path):
    from agent.sources import load_primary_hosts

    hosts = "\n".join(f"  - h{i}.example.org" for i in range(11))
    path = tmp_path / "s.yaml"
    path.write_text(f"sources: []\nprimary_hosts:\n{hosts}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="capped"):
        load_primary_hosts(path)


def test_html_to_text_picks_longest_article_block_over_leading_ad():
    html = (
        "<html><body><header>Site header</header>"
        "<article class='ad'>Sponsored: buy now</article>"
        "<article><p>The real write-up describes the repo poisoning campaign in detail, "
        "including the loader and how tokens were stolen.</p></article>"
        "</body></html>"
    )
    text = html_to_text(html)
    assert text.startswith("The real write-up")
    assert "Sponsored" not in text


def test_html_to_text_falls_back_to_body():
    assert html_to_text("<html><body><p>Plain page</p></body></html>") == "Plain page"


def test_extract_links_skips_malformed_hrefs():
    html = '<a href="http://[oops/">bad</a><a href="/ok">ok</a>'
    assert extract_links(html, "https://h.test/") == [("https://h.test/ok", "ok")]


def test_extra_hosts_are_allowlisted_and_validated():
    src = SourceConfig(
        id="thn",
        kind="feed",
        url="https://feeds.example-proxy.org/x",
        verified="2026-11-30",
        extra_hosts=("News.Example.org",),
    )
    assert allowed_hosts([src]) == {"feeds.example-proxy.org", "news.example.org"}
    with pytest.raises(ValueError):
        SourceConfig(
            id="bad",
            kind="feed",
            url="https://a.example.org/",
            verified="2026-11-30",
            extra_hosts=("https://news.example.org/path",),
        )


def test_repo_thn_article_host_is_allowlisted():
    hosts = allowed_hosts(load_sources(DEFAULT_SOURCES))
    assert "thehackernews.com" in hosts


def test_article_from_extra_host_is_depth0_so_its_links_are_one_hop(limits, logger):
    src = SourceConfig(
        id="thn",
        kind="feed",
        url="https://feeds.example-proxy.org/x",
        verified="2026-11-30",
        extra_hosts=("news.example.org",),
    )
    page = '<article><p>Story.</p><a href="https://vendor.test/research">research</a></article>'
    routes = {
        "https://news.example.org/story": httpx.Response(
            200, text=page, headers={"content-type": "text/html"}
        ),
    }
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: routes.get(str(r.url), httpx.Response(200)))
    )
    f = Fetcher(allowed_hosts([src]), limits, logger, client=client)
    article = f.get("https://news.example.org/story")
    assert article.depth == 0
    f.allow_links_from(article, ["https://vendor.test/research"])
    assert f.get("https://vendor.test/research").depth == 1


def test_main_only_links_skip_nav_and_find_sources_past_old_cutoff():
    nav = "".join(f'<a href="/section/{i}">s{i}</a>' for i in range(45))
    social = '<a href="https://social.example/acct">follow</a>'
    body = (
        "<article><p>The campaign was documented by researchers.</p>"
        '<a href="https://research.example/report">CloudSEK notes</a></article>'
    )
    sidebar = "<aside><a href='https://ads.example/x'>ad</a></aside>"
    html = f"<html><body><header>{nav}{social}</header>{body}{sidebar}</body></html>"
    everything = extract_links(html, "https://news.example.org/a")
    assert [u for u, _ in everything].index("https://research.example/report") >= 40
    main = extract_links(html, "https://news.example.org/a", main_only=True)
    assert main == [("https://research.example/report", "CloudSEK notes")]


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://example.org/a", True),
        ("HTTP://example.org/a", True),
        ("javascript:alert(1)", False),
        ("data:text/html,x", False),
        ("file:///etc/passwd", False),
        ("//example.org/a", False),
        ("http://[oops/", False),
    ],
)
def test_is_web_url(url, ok):
    from agent.sources import is_web_url

    assert is_web_url(url) is ok


def test_collect_source_drops_non_web_item_links(limits, logger):
    rss = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
        "<item><title>Good story about agent security</title>"
        "<link>https://blog.example.org/good</link>"
        "<pubDate>Wed, 26 Nov 2026 08:00:00 GMT</pubDate></item>"
        "<item><title>Bad story with a script link</title>"
        "<link>javascript:alert(1)</link>"
        "<pubDate>Wed, 26 Nov 2026 08:00:00 GMT</pubDate></item>"
        "</channel></rss>"
    )
    src = SourceConfig(
        id="blog", kind="feed", url="https://blog.example.org/feed", verified="2026-11-26"
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=rss)))
    f = Fetcher(allowed_hosts([src]), limits, logger, client=client)
    items = collect_source(src, f, SINCE)
    assert [i.url for i in items] == ["https://blog.example.org/good"]
