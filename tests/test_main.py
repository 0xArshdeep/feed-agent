"""End-to-end pipeline run with fake HTTP and a fake model client."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from agent.config import DEFAULT_SETTINGS, load_settings
from agent.main import run
from agent.sources import SourceConfig
from tests.fakes import FakeClient, blocks_response, json_response, tool_block

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Prompt injection in an MCP server allows token theft</title>
<link>https://blog.example.org/mcp-flaw</link><pubDate>Wed, 26 Nov 2026 08:00:00 GMT</pubDate>
<description>Details of the flaw.</description></item>
<item><title>Quarterly earnings call recap for a retailer</title>
<link>https://blog.example.org/earnings</link><pubDate>Wed, 26 Nov 2026 07:00:00 GMT</pubDate>
</item></channel></rss>"""

LISTING = '<html><a href="/news/old-post">Old post</a></html>'
ARTICLE = '<html><article>Write-up. <a href="https://vendor.test/adv">advisory</a></article></html>'


def http_client() -> httpx.Client:
    routes = {
        "https://blog.example.org/feed": httpx.Response(200, text=RSS),
        "https://lab.example.org/news": httpx.Response(200, text=LISTING),
        "https://blog.example.org/mcp-flaw": httpx.Response(
            200, text=ARTICLE, headers={"content-type": "text/html"}
        ),
        "https://vendor.test/adv": httpx.Response(200, text="Advisory body"),
    }
    return httpx.Client(
        transport=httpx.MockTransport(lambda r: routes.get(str(r.url), httpx.Response(404)))
    )


SOURCES = [
    SourceConfig(
        id="blog", kind="feed", url="https://blog.example.org/feed", verified="2026-11-26"
    ),
    SourceConfig(
        id="lab",
        kind="html",
        url="https://lab.example.org/news",
        verified="2026-11-26",
        link_prefix="/news/",
    ),
]


def responder(kwargs):
    content = kwargs["messages"][0]["content"]
    is_json = "format" in kwargs.get("output_config", {}) and "tools" not in kwargs
    if is_json and "Items to screen" in content:
        ids = [line.split("id: ", 1)[1] for line in content.splitlines() if line.startswith("id: ")]
        return json_response(
            {"decisions": [{"id": i, "relevant": True} for i in ids]},
        )
    if is_json and "Item to score" in content:
        high = "MCP" in content
        return json_response(
            {
                "topic": "AI security",
                "relevance": 5 if high else 2,
                "substance": 4 if high else 1,
                "topic_fit": 4 if high else 1,
                "reason": "test",
            },
        )
    # brief loop: first fetch the advisory, then record
    if len(kwargs["messages"]) == 1:
        return blocks_response([tool_block("fetch_page", {"url": "https://vendor.test/adv"}, "a")])
    return blocks_response(
        [
            tool_block(
                "record_brief_entry",
                {
                    "what_happened": "An MCP server leaked tokens through a prompt injection path.",
                    "primary_source_url": "https://vendor.test/adv",
                    "why_relevant": "Agents using this server can lose credentials.",
                    "open_questions": ["Which versions?", "Was it exploited?"],
                    "article_is_primary": False,
                },
                "b",
            )
        ]
    )


def test_full_run_writes_brief_and_logs(tmp_path):
    settings = load_settings(DEFAULT_SETTINGS)
    client = FakeClient(responder=responder)
    path = run(
        settings,
        SOURCES,
        client,
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="rubric",
        topics="",
    )
    md = path.read_text(encoding="utf-8")
    assert path == tmp_path / "out" / "2026-11-26.md"
    assert "## 1. Prompt injection in an MCP server allows token theft" in md
    assert "<https://vendor.test/adv>" in md
    assert "earnings" not in md

    log = [
        json.loads(x) for x in next((tmp_path / "logs").glob("*.jsonl")).read_text().splitlines()
    ]
    kinds = [r["kind"] for r in log]
    assert kinds[0] == "run_start" and kinds[-1] == "run_end"
    assert kinds.count("score") == 2
    assert "source_seeded" in kinds  # html source seeded on first run
    # article fetched once before scoring and reused by the brief step
    fetched = [r["url"] for r in log if r["kind"] == "fetch"]
    assert fetched.count("https://blog.example.org/mcp-flaw") == 1
    score_prompts = [
        c["messages"][0]["content"]
        for c in client.calls
        if "Item to score" in str(c["messages"][0])
    ]
    assert any("Write-up." in p for p in score_prompts)
    end = log[-1]
    assert end["brief_items"] == 1 and end["new"] == 2 and end["sources_ok"] == 2
    assert end["model_calls"] == len(client.calls)

    # second run the same day: everything already seen -> nothing today
    path2 = run(
        settings,
        SOURCES,
        FakeClient(responder=responder),
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="rubric",
        topics="",
    )
    assert "Nothing cleared the bar today" in path2.read_text(encoding="utf-8")
    # the morning brief is not replaced by a later run on the same day
    assert path2 != path and path2.name.startswith("2026-11-26.")
    assert "## 1. Prompt injection" in path.read_text(encoding="utf-8")


def test_source_failure_does_not_stop_run(tmp_path):
    settings = load_settings(DEFAULT_SETTINGS)
    broken = [
        SourceConfig(
            id="gone", kind="feed", url="https://blog.example.org/missing", verified="2026-11-26"
        )
    ]
    path = run(
        settings,
        broken,
        FakeClient(responder=responder),
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="r",
        topics="",
    )
    assert "Nothing cleared the bar today" in path.read_text(encoding="utf-8")
    assert "0 sources read (1 failed)" in path.read_text(encoding="utf-8")


def test_api_error_writes_brief_and_leaves_items_unseen(tmp_path):
    import anthropic

    settings = load_settings(DEFAULT_SETTINGS)
    request = httpx.Request("POST", "https://api.example/v1/messages")

    def failing(_kwargs):
        raise anthropic.BadRequestError(
            "bad", response=httpx.Response(400, request=request), body=None
        )

    run(
        settings,
        SOURCES,
        FakeClient(responder=failing),
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="r",
        topics="",
    )
    log = [
        json.loads(x) for x in next((tmp_path / "logs").glob("*.jsonl")).read_text().splitlines()
    ]
    assert any(r["kind"] == "run_error" for r in log)
    assert log[-1]["kind"] == "run_end" and log[-1]["api_failed"] is True
    # retried next run: the feed items are still new
    path = run(
        settings,
        SOURCES,
        FakeClient(responder=responder),
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="r",
        topics="",
    )
    assert "## 1. Prompt injection in an MCP server" in path.read_text(encoding="utf-8")


def _log(tmp_path):
    return [
        json.loads(x) for x in next((tmp_path / "logs").glob("*.jsonl")).read_text().splitlines()
    ]


def _run(tmp_path, client, settings=None):
    return run(
        settings or load_settings(DEFAULT_SETTINGS),
        SOURCES,
        client,
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="r",
        topics="",
    )


def test_items_over_prefilter_cap_stay_new_for_next_run(tmp_path):
    base = load_settings(DEFAULT_SETTINGS)
    capped = base.model_copy(
        update={"limits": base.limits.model_copy(update={"max_items_prefiltered": 1})}
    )
    _run(tmp_path, FakeClient(responder=responder), capped)
    assert _log(tmp_path)[-1]["left_for_next_run"] == 1
    # next run (no cap) sees the remaining item as new
    _run(tmp_path, FakeClient(responder=responder))
    assert _log(tmp_path)[-1]["new"] == 1


def test_token_cap_mid_scoring_keeps_partial_scores_and_leaves_rest(tmp_path):
    base = load_settings(DEFAULT_SETTINGS)
    # prefilter (1 call) + first score call use the whole budget
    tight = base.model_copy(update={"limits": base.limits.model_copy(update={"max_tokens": 240})})
    client = FakeClient(responder=responder)
    path = _run(tmp_path, client, tight)
    log = _log(tmp_path)
    kinds = [r["kind"] for r in log]
    assert "score_truncated" in kinds and kinds.count("score") == 1
    end = log[-1]
    assert end["scored"] == 1 and end["left_for_next_run"] >= 1
    assert path.exists()


def test_main_prints_starting_line_before_anything_else(monkeypatch, capsys):
    from agent.main import main

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main() == 2
    out = capsys.readouterr()
    assert out.out.startswith("feed-agent starting ")
    assert "ANTHROPIC_API_KEY is not set" in out.err


def test_secret_never_reaches_log_or_brief(tmp_path):
    """Even if fetched content and model output carry a registered secret, the run log
    and the brief contain only the redaction marker."""
    from agent.log import REDACTED, register_secret

    fake = "not-a-real-" + "credential-" + "y" * 12
    register_secret(fake)
    client_http = http_client()
    leaky_article = f"<html><article>Write-up {fake}. <a href='https://vendor.test/adv'>adv</a>"
    base = client_http._transport

    def handler(request):
        if str(request.url) == "https://blog.example.org/mcp-flaw":
            return httpx.Response(200, text=leaky_article, headers={"content-type": "text/html"})
        return base.handle_request(request)

    def leaky_responder(kwargs):
        resp = responder(kwargs)
        for block in getattr(resp, "content", []):
            data = getattr(block, "input", None)
            if isinstance(data, dict) and "what_happened" in data:
                data["what_happened"] = f"An MCP server leaked {fake} through injection."
        return resp

    path = run(
        load_settings(DEFAULT_SETTINGS),
        SOURCES,
        FakeClient(responder=leaky_responder),
        root=tmp_path,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        now=NOW,
        rubric="rubric",
        topics="",
    )
    brief = path.read_text(encoding="utf-8")
    log = next((tmp_path / "logs").glob("*.jsonl")).read_text(encoding="utf-8")
    assert fake not in brief and fake not in log
    assert REDACTED in brief


def test_run_delivers_written_brief_and_records_failure(tmp_path):
    from agent.deliver import DeliveryError

    delivered: list[tuple] = []

    def ok(day, text, logger):
        delivered.append((day, text))

    path = run(
        load_settings(DEFAULT_SETTINGS),
        SOURCES,
        FakeClient(responder=responder),
        root=tmp_path,
        http_client=http_client(),
        now=NOW,
        rubric="r",
        topics="",
        deliver=ok,
    )
    assert delivered == [(NOW.date(), path.read_text(encoding="utf-8"))]

    def fail(day, text, logger):
        raise DeliveryError("email not sent: HTTP 500")

    import pytest

    with pytest.raises(DeliveryError):
        run(
            load_settings(DEFAULT_SETTINGS),
            SOURCES,
            FakeClient(responder=responder),
            root=tmp_path,
            http_client=http_client(),
            now=NOW,
            rubric="r",
            topics="",
            deliver=fail,
        )
    log = [
        json.loads(x) for x in next((tmp_path / "logs").glob("*.jsonl")).read_text().splitlines()
    ]
    ends = [r for r in log if r["kind"] == "run_end"]
    assert [r["email"] for r in ends] == ["sent", "failed"]
    assert len(list((tmp_path / "out").glob("*.md"))) == 2  # brief kept despite failure
