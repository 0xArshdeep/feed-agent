from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agent.memory import Memory
from agent.models import Item, Score, normalize_title, normalize_url, title_hash


def item(url: str, title: str = "A distinctive security headline", source: str = "s") -> Item:
    return Item(source=source, url=url, title=title, published=datetime(2026, 1, 1, tzinfo=UTC))


@pytest.fixture
def mem():
    m = Memory(":memory:")
    yield m
    m.close()


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("https://Example.org/post/", "https://example.org/post"),
        ("https://www.example.org/post", "https://example.org/post"),
        ("https://example.org/post#frag", "https://example.org/post"),
        ("https://example.org/post?utm_source=x&id=2", "https://example.org/post?id=2"),
        ("https://example.org:443/post", "https://example.org/post"),
        ("https://example.org/p?b=2&a=1", "https://example.org/p?a=1&b=2"),
    ],
)
def test_normalize_url_equivalents(a, b):
    assert normalize_url(a) == normalize_url(b)


def test_normalize_url_keeps_meaningful_differences():
    assert normalize_url("https://example.org/a?id=1") != normalize_url(
        "https://example.org/a?id=2"
    )
    assert normalize_url("https://example.org:8443/a") != normalize_url("https://example.org/a")


def test_normalize_title_ignores_case_punctuation_whitespace():
    assert normalize_title("  New  MCP Flaw: Tool-Poisoning! ") == normalize_title(
        "new mcp flaw tool poisoning"
    )


def test_short_titles_not_hashed():
    assert title_hash("Update") is None
    assert title_hash("A distinctive security headline") is not None


def test_item_id_stable_across_url_variants():
    assert item("https://example.org/x/").id == item("https://www.example.org/x#a").id


def test_filter_new_drops_seen_by_url(mem):
    mem.mark_seen([item("https://example.org/a", "First headline about agents")], "r1")
    fresh = mem.filter_new([item("https://example.org/a/?utm_medium=rss", "Different title here")])
    assert fresh == []


def test_filter_new_drops_seen_by_title_across_sources(mem):
    mem.mark_seen([item("https://news.example/a", "Critical flaw in agent framework")], "r1")
    fresh = mem.filter_new(
        [item("https://other.example/b", "Critical flaw in AGENT framework!", source="other")]
    )
    assert fresh == []


def test_filter_new_dedupes_within_batch_keeps_first(mem):
    a = item("https://a.example/1", "Same story told twice today", source="a")
    b = item("https://b.example/2", "Same story, told twice today", source="b")
    c = item("https://a.example/1?utm_source=feed", "Another unique headline", source="a")
    assert mem.filter_new([a, b, c]) == [a]


def test_short_titles_do_not_collide(mem):
    mem.mark_seen([item("https://a.example/1", "Update")], "r1")
    assert len(mem.filter_new([item("https://b.example/2", "Update")])) == 1


def test_mark_seen_is_idempotent(mem):
    i = item("https://example.org/a")
    mem.mark_seen([i], "r1")
    mem.mark_seen([i], "r2")
    assert mem.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_decisions_and_scores_recorded(mem):
    i = item("https://example.org/a")
    mem.record_decision(i, "r1", "prefilter", "keep", "about agent security")
    score = Score(topic="AI security", relevance=5, substance=4, topic_fit=3, reason="x")
    mem.record_score(i, "r1", "model-x", score)
    assert mem.conn.execute("SELECT stage, decision FROM decisions").fetchall() == [
        ("prefilter", "keep")
    ]
    assert mem.conn.execute("SELECT total, model FROM scores").fetchone() == (12, "model-x")


def test_memory_persists_on_disk(tmp_path):
    path = tmp_path / "data" / "memory.db"
    m = Memory(path)
    m.mark_seen([item("https://example.org/a")], "r1")
    m.close()
    m2 = Memory(path)
    assert m2.is_seen(item("https://example.org/a"))
    m2.close()
