from __future__ import annotations

from datetime import UTC, date, datetime

import httpx
import pytest

from agent.brief import (
    BriefEntry,
    EntryResult,
    RunStats,
    clean_field,
    render_brief,
    write_brief,
    write_entry,
)
from agent.fetch import Fetcher
from agent.llm import LLM
from agent.models import Item, Score
from tests.conftest import read_log
from tests.fakes import FakeClient, blocks_response, json_response, text_response, tool_block

ITEM = Item(
    source="news",
    url="https://news.example.org/story",
    title="Agent framework flaw disclosed",
    published=datetime(2026, 11, 26, tzinfo=UTC),
    summary="Summary.",
)
SCORE = Score(topic="AI security", relevance=5, substance=4, topic_fit=4, reason="r")
ARTICLE = """<html><body><article><p>News about a flaw.</p>
<a href="https://vendor.test/advisory">Advisory</a>
<a href="https://evil.test/x">Other</a></article></body></html>"""


def entry_payload(url: str) -> dict:
    return {
        "what_happened": "The vendor disclosed a flaw that lets a tool call escape its sandbox.",
        "primary_source_url": url,
        "why_relevant": "Affects agents that run untrusted tools.",
        "open_questions": ["Which versions are affected?", "Is there a workaround?"],
        "article_is_primary": False,
    }


def make_fetcher(limits, logger, extra: dict | None = None):
    routes = {
        "https://news.example.org/story": httpx.Response(
            200, text=ARTICLE, headers={"content-type": "text/html"}
        ),
        "https://vendor.test/advisory": httpx.Response(
            200, text="<p>Advisory text</p>", headers={"content-type": "text/html"}
        ),
    } | (extra or {})

    def handler(req):
        return routes.get(str(req.url), httpx.Response(404))

    return Fetcher(
        ["news.example.org"],
        limits,
        logger,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_write_entry_fetches_primary_then_records(limits, logger):
    client = FakeClient(
        [
            blocks_response(
                [tool_block("fetch_page", {"url": "https://vendor.test/advisory"}, "t1")]
            ),
            blocks_response(
                [
                    tool_block(
                        "record_brief_entry", entry_payload("https://vendor.test/advisory"), "t2"
                    )
                ]
            ),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res is not None and res.primary_fetched
    assert res.entry.primary_source_url == "https://vendor.test/advisory"
    # tool result was sent back wrapped as untrusted
    second_call_msgs = client.calls[1]["messages"]
    assert second_call_msgs[-1]["content"][0]["type"] == "tool_result"
    assert "<untrusted" in second_call_msgs[-1]["content"][0]["content"]
    kinds = [r["kind"] for r in read_log(logger)]
    assert "tool_call" in kinds and "tool_result" in kinds


def test_unfetched_primary_url_replaced_with_item_url(limits, logger):
    client = FakeClient(
        [blocks_response([tool_block("record_brief_entry", entry_payload("https://evil.test/x"))])]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res.entry.primary_source_url == ITEM.url
    assert any(r["kind"] == "primary_url_replaced" for r in read_log(logger))


def test_fetch_outside_policy_is_refused_and_reported_to_model(limits, logger):
    client = FakeClient(
        [
            blocks_response([tool_block("fetch_page", {"url": "https://unlisted.test/p"}, "t1")]),
            blocks_response([tool_block("record_brief_entry", entry_payload(ITEM.url), "t2")]),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res is not None and not res.primary_fetched
    tool_result = client.calls[1]["messages"][-1]["content"][0]["content"]
    assert tool_result.startswith("Fetch refused")


def test_invalid_entry_gets_error_then_retry(limits, logger):
    bad = entry_payload(ITEM.url) | {"open_questions": ["only one?"]}
    client = FakeClient(
        [
            blocks_response([tool_block("record_brief_entry", bad, "t1")]),
            blocks_response([tool_block("record_brief_entry", entry_payload(ITEM.url), "t2")]),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res is not None
    assert client.calls[1]["messages"][-1]["content"][0]["is_error"] is True


def test_last_turn_asks_for_json_entry(limits, logger):
    fetch = blocks_response([tool_block("fetch_page", {"url": "https://vendor.test/advisory"})])
    client = FakeClient([fetch, fetch, fetch, json_response(entry_payload(ITEM.url))])
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res is not None
    assert client.calls[-1]["tool_choice"] == {"type": "none"}
    assert client.calls[-1]["output_config"]["format"]["type"] == "json_schema"
    assert client.calls[0]["tool_choice"] == {"type": "auto"}


def test_clean_field_strips_links_html_and_markdown():
    text = "See ![x](https://evil.test/p.png) and [here](http://a.b) <b>bold</b> www.c.d now"
    out = clean_field(text)
    assert "http" not in out and "www." not in out and "<b>" not in out
    assert "![" not in out and "](" not in out


def _stats(**kw) -> RunStats:
    base = dict(
        run_id="abc",
        sources_ok=15,
        sources_failed=1,
        collected=100,
        new=40,
        prefilter_kept=10,
        scored=10,
        cleared=0,
        tokens=1234,
        min_total=11,
    )
    return RunStats(**(base | kw))


def test_render_nothing_today():
    md = render_brief(date(2026, 11, 26), [], _stats())
    assert md.startswith("# AI x security brief: 2026-11-26")
    assert "Nothing cleared the bar today" in md
    assert "Run `abc`" in md


def test_render_entries_and_write(tmp_path):
    entry = BriefEntry.model_validate(entry_payload("https://vendor.test/advisory"))
    md = render_brief(
        date(2026, 11, 26), [EntryResult(ITEM, SCORE, entry, "fetched")], _stats(cleared=1)
    )
    assert "## 1. Agent framework flaw disclosed" in md
    assert "**Score:** 13/15" in md
    assert "<https://vendor.test/advisory>" in md and "<https://news.example.org/story>" in md
    assert md.count("\n- Which versions") == 1
    path = write_brief(tmp_path / "out", date(2026, 11, 26), md)
    assert path.name == "2026-11-26.md" and path.read_text(encoding="utf-8") == md


def test_turn_without_tool_call_gets_one_nudge(limits, logger):
    client = FakeClient(
        [
            text_response("Here is my summary in prose."),
            blocks_response([tool_block("record_brief_entry", entry_payload(ITEM.url))]),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res is not None
    assert "record_brief_entry" in client.calls[1]["messages"][-1]["content"]
    assert any(r["kind"] == "brief_no_tool_call" for r in read_log(logger))


def test_tools_are_strict():
    from agent.brief import TOOLS

    assert all(t["strict"] is True for t in TOOLS)
    assert all(t["input_schema"]["additionalProperties"] is False for t in TOOLS)


def _render_one(status: str, url: str) -> str:
    entry = BriefEntry.model_validate(entry_payload(url))
    return render_brief(
        date(2026, 11, 26), [EntryResult(ITEM, SCORE, entry, status)], _stats(cleared=1)
    )


def test_render_primary_not_reached_does_not_cite_article_as_primary():
    md = _render_one("not_reached", ITEM.url)
    assert "**Primary source:** not reached" in md
    assert f"**Primary source:** <{ITEM.url}>" not in md
    assert f"**Article:** <{ITEM.url}>" in md


def test_render_article_is_primary():
    md = _render_one("article", ITEM.url)
    assert f"**Primary source:** <{ITEM.url}> (the article itself)" in md


def test_status_not_reached_when_article_cited_but_not_primary(limits, logger):
    client = FakeClient(
        [blocks_response([tool_block("record_brief_entry", entry_payload(ITEM.url))])]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res.primary_status == "not_reached"


def test_status_article_when_model_says_article_is_primary(limits, logger):
    payload = entry_payload(ITEM.url) | {"article_is_primary": True}
    client = FakeClient([blocks_response([tool_block("record_brief_entry", payload)])])
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res.primary_status == "article"


def test_status_not_reached_when_cited_url_was_never_fetched(limits, logger):
    payload = entry_payload("https://vendor.test/advisory") | {"article_is_primary": False}
    client = FakeClient([blocks_response([tool_block("record_brief_entry", payload)])])
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res.primary_status == "not_reached"
    assert res.entry.primary_source_url == ITEM.url


def test_prompt_states_the_limits_the_validator_enforces():
    from agent.brief import QUESTION_MAX, SYSTEM, WHAT_MAX, WHY_MAX

    assert "2-3 plain sentences" in SYSTEM
    assert f"at most {WHAT_MAX} characters" in SYSTEM
    assert f"at most {WHY_MAX} characters" in SYSTEM
    assert f"at most {QUESTION_MAX} characters" in SYSTEM


def test_entry_over_limit_rejected():
    import pytest
    from pydantic import ValidationError

    from agent.brief import WHAT_MAX

    with pytest.raises(ValidationError):
        BriefEntry.model_validate(entry_payload(ITEM.url) | {"what_happened": "x" * (WHAT_MAX + 1)})
    with pytest.raises(ValidationError):
        BriefEntry.model_validate(
            entry_payload(ITEM.url) | {"open_questions": ["ok question?", "y" * 301]}
        )


# ---- review fixes ----


def _fetcher_with_primary(limits, logger, routes):
    def handler(req):
        return routes.get(str(req.url), httpx.Response(404))

    return Fetcher(
        ["news.example.org"],
        limits,
        logger,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        primary_hosts=["docs.vendor.example"],
    )


def test_fragment_in_cited_url_cannot_inject_markup(limits, logger):
    evil = "https://vendor.test/advisory#> ![t](https://evil.test/p.png)"
    client = FakeClient(
        [
            blocks_response(
                [tool_block("fetch_page", {"url": "https://vendor.test/advisory"}, "a")]
            ),
            blocks_response([tool_block("record_brief_entry", entry_payload(evil), "b")]),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger), LLM(client, logger, 100_000), "m", logger
    )
    assert res.primary_status == "fetched"
    assert res.entry.primary_source_url == "https://vendor.test/advisory"
    md = render_brief(date(2026, 11, 26), [res], _stats(cleared=1))
    assert "evil.test" not in md and "![" not in md


def test_safe_url_encodes_autolink_breakers():
    from agent.brief import safe_url

    assert safe_url("https://a.test/x> y<z") == "https://a.test/x%3E%20y%3Cz"


def test_failed_article_fetch_cannot_be_reported_as_read(limits, logger):
    payload = entry_payload(ITEM.url) | {"article_is_primary": True}
    client = FakeClient([blocks_response([tool_block("record_brief_entry", payload)])])
    fetcher = make_fetcher(limits, logger, {"https://news.example.org/story": httpx.Response(403)})
    res = write_entry(ITEM, SCORE, fetcher, LLM(client, logger, 100_000), "m", logger)
    assert res.primary_status == "not_reached"


def test_redirected_primary_counts_as_fetched_by_final_url(limits, logger):
    routes = {
        "https://vendor.test/old": httpx.Response(301, headers={"location": "/new"}),
        "https://vendor.test/new": httpx.Response(
            200, text="<p>Advisory</p>", headers={"content-type": "text/html"}
        ),
    }
    article = ARTICLE.replace("https://vendor.test/advisory", "https://vendor.test/old")
    routes["https://news.example.org/story"] = httpx.Response(
        200, text=article, headers={"content-type": "text/html"}
    )
    client = FakeClient(
        [
            blocks_response([tool_block("fetch_page", {"url": "https://vendor.test/old"}, "a")]),
            blocks_response(
                [tool_block("record_brief_entry", entry_payload("https://vendor.test/new"), "b")]
            ),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger, routes), LLM(client, logger, 100_000), "m", logger
    )
    assert res.primary_status == "fetched"
    assert res.entry.primary_source_url == "https://vendor.test/new"


def test_tool_fetched_page_unlocks_primary_host_links_only(limits, logger):
    writeup = (
        '<article><p>Write-up.</p><a href="https://docs.vendor.example/adv">adv</a>'
        '<a href="https://random.test/x">x</a></article>'
    )
    routes = {
        "https://news.example.org/story": httpx.Response(
            200, text=ARTICLE, headers={"content-type": "text/html"}
        ),
        "https://vendor.test/advisory": httpx.Response(
            200, text=writeup, headers={"content-type": "text/html"}
        ),
        "https://docs.vendor.example/adv": httpx.Response(
            200, text="<p>Primary</p>", headers={"content-type": "text/html"}
        ),
    }
    client = FakeClient(
        [
            blocks_response(
                [tool_block("fetch_page", {"url": "https://vendor.test/advisory"}, "a")]
            ),
            blocks_response(
                [tool_block("fetch_page", {"url": "https://docs.vendor.example/adv"}, "b")]
            ),
            blocks_response(
                [
                    tool_block(
                        "record_brief_entry", entry_payload("https://docs.vendor.example/adv"), "c"
                    )
                ]
            ),
        ]
    )
    fetcher = _fetcher_with_primary(limits, logger, routes)
    res = write_entry(ITEM, SCORE, fetcher, LLM(client, logger, 100_000), "m", logger)
    assert res.primary_status == "fetched"
    assert res.entry.primary_source_url == "https://docs.vendor.example/adv"
    first_result = client.calls[1]["messages"][-1]["content"][0]["content"]
    assert "https://docs.vendor.example/adv" in first_result
    assert "random.test" not in first_result.split("trusted primary-source hosts")[-1]


def test_pdf_primary_source_is_not_read(limits, logger):
    routes = {
        "https://vendor.test/advisory": httpx.Response(
            200, content=b"%PDF-1.7 binary", headers={"content-type": "application/pdf"}
        )
    }
    client = FakeClient(
        [
            blocks_response(
                [tool_block("fetch_page", {"url": "https://vendor.test/advisory"}, "a")]
            ),
            blocks_response(
                [
                    tool_block(
                        "record_brief_entry", entry_payload("https://vendor.test/advisory"), "b"
                    )
                ]
            ),
        ]
    )
    res = write_entry(
        ITEM, SCORE, make_fetcher(limits, logger, routes), LLM(client, logger, 100_000), "m", logger
    )
    assert res.primary_status == "not_reached"
    assert client.calls[1]["messages"][-1]["content"][0]["content"].startswith("Not readable")


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "//evil.test/x", ""]
)
def test_safe_url_refuses_non_web_urls(url):
    from agent.brief import safe_url

    assert safe_url(url) is None


def test_non_web_article_url_is_not_rendered_as_link():
    bad_item = ITEM.model_copy(update={"url": "javascript:alert(1)"})
    entry = BriefEntry.model_validate(entry_payload(ITEM.url))
    md = render_brief(
        date(2026, 11, 26), [EntryResult(bad_item, SCORE, entry, "not_reached")], _stats()
    )
    assert "javascript:" not in md
    assert "(link omitted: not an http(s) URL)" in md
