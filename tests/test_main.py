"""End-to-end pipeline run with fake HTTP and a fake model client."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from agent.config import DEFAULT_SETTINGS, load_settings
from agent.main import run
from agent.sources import SourceConfig
from tests.fakes import FakeClient, blocks_response, tool_block, tool_response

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
    tool_names = {t["name"] for t in kwargs["tools"]}
    content = kwargs["messages"][0]["content"]
    if "record_prefilter" in tool_names:
        ids = [line.split("id: ", 1)[1] for line in content.splitlines() if line.startswith("id: ")]
        return tool_response(
            "record_prefilter",
            {"decisions": [{"id": i, "relevant": True} for i in ids]},
        )
    if "record_score" in tool_names:
        high = "MCP" in content
        return tool_response(
            "record_score",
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
