from __future__ import annotations

import httpx

from agent.articles import fetch_article, fetch_articles
from agent.fetch import Fetcher
from agent.models import Item
from agent.scoring import _render
from tests.conftest import read_log

PAGE = """<html><nav>menu</nav><article><p>Full write-up of the flaw.</p>
<a href="https://vendor.test/advisory">Advisory</a></article></html>"""


def fetcher_for(limits, logger, routes):
    seen: list[str] = []

    def handler(req):
        seen.append(str(req.url))
        return routes.get(str(req.url), httpx.Response(404))

    f = Fetcher(
        ["news.example.org"],
        limits,
        logger,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return f, seen


def item(url="https://news.example.org/a") -> Item:
    return Item(source="news", url=url, title="Flaw in agent tool", summary="Teaser.")


def test_fetch_article_extracts_text_and_registers_links(limits, logger):
    routes = {
        "https://news.example.org/a": httpx.Response(
            200, text=PAGE, headers={"content-type": "text/html"}
        ),
        "https://vendor.test/advisory": httpx.Response(200, text="adv"),
    }
    f, _ = fetcher_for(limits, logger, routes)
    art = fetch_article(item(), f, logger)
    assert art is not None and art.text == "Full write-up of the flaw. Advisory"
    assert art.links == (("https://vendor.test/advisory", "Advisory"),)
    assert f.get("https://vendor.test/advisory").depth == 1
    assert read_log(logger)[-2]["kind"] == "article_fetched"


def test_fetch_article_failure_returns_none_and_logs(limits, logger):
    f, _ = fetcher_for(limits, logger, {})
    assert fetch_article(item(), f, logger) is None
    assert read_log(logger)[-1]["kind"] == "article_fetch_failed"


def test_off_allowlist_article_is_denied_unless_registered(limits, logger):
    f, seen = fetcher_for(limits, logger, {})
    assert fetch_article(item("https://elsewhere.test/x"), f, logger) is None
    assert seen == []


def test_fetch_articles_skips_failures(limits, logger):
    routes = {
        "https://news.example.org/a": httpx.Response(
            200, text=PAGE, headers={"content-type": "text/html"}
        )
    }
    f, _ = fetcher_for(limits, logger, routes)
    ok, bad = item(), item("https://news.example.org/missing")
    assert set(fetch_articles([ok, bad], f, logger)) == {ok.id}


def test_score_prompt_includes_article_text_or_fallback_note(limits, logger):
    routes = {
        "https://news.example.org/a": httpx.Response(
            200, text=PAGE, headers={"content-type": "text/html"}
        )
    }
    f, _ = fetcher_for(limits, logger, routes)
    art = fetch_article(item(), f, logger)
    with_text = _render(item(), art)
    assert "Full write-up of the flaw." in with_text
    assert with_text.count("<untrusted") == 2
    assert "could not be fetched" in _render(item(), None)


def test_binary_article_is_skipped(limits, logger):
    routes = {
        "https://news.example.org/a": httpx.Response(
            200, content=b"%PDF-1.7 ...", headers={"content-type": "application/pdf"}
        )
    }
    f, _ = fetcher_for(limits, logger, routes)
    assert fetch_article(item(), f, logger) is None
    assert "unsupported content type" in read_log(logger)[-1]["error"]
