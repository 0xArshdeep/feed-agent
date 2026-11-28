from __future__ import annotations

from pathlib import Path

import pytest

from agent.llm import LLM, ModelOutputError
from agent.models import Item
from agent.prefilter import parse_prefilter, prefilter
from agent.scoring import build_system, load_prompt_inputs, parse_score, score_items
from tests.conftest import read_log
from tests.fakes import FakeClient, json_response

GOOD_SCORE = {
    "topic": "AI security",
    "relevance": 5,
    "substance": 4,
    "topic_fit": 3,
    "reason": "Primary advisory with affected versions.",
}


def make_items(n: int) -> list[Item]:
    return [
        Item(source="s", url=f"https://example.org/{i}", title=f"Headline number {i} here")
        for i in range(n)
    ]


# ---- prefilter parsing ----


def test_parse_prefilter_valid():
    out = parse_prefilter(
        {"decisions": [{"id": "a", "relevant": True}, {"id": "b", "relevant": False}]}, ["a", "b"]
    )
    assert out == {"a": True, "b": False}


def test_parse_prefilter_missing_ids_default_false_and_unknown_ignored():
    out = parse_prefilter({"decisions": [{"id": "zzz", "relevant": True}]}, ["a"])
    assert out == {"a": False}


def test_parse_prefilter_first_answer_wins_for_duplicates():
    raw = {"decisions": [{"id": "a", "relevant": False}, {"id": "a", "relevant": True}]}
    assert parse_prefilter(raw, ["a"]) == {"a": False}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "yes",
        {},
        {"decisions": "all"},
        {"decisions": [{"id": "a"}]},
        {"decisions": [{"id": "a", "relevant": "yes"}]},
        {"decisions": [{"id": "a", "relevant": 1}]},
        {"decisions": [{"id": "a", "relevant": True, "extra": 1}]},
    ],
)
def test_parse_prefilter_malformed_raises(raw):
    with pytest.raises(ModelOutputError):
        parse_prefilter(raw, ["a"])


def test_prefilter_batches_and_wraps_content(logger):
    items = make_items(3)

    def responder(kwargs):
        ids = [i.id for i in items if i.id in kwargs["messages"][0]["content"]]
        return json_response(
            {"decisions": [{"id": i, "relevant": n % 2 == 0} for n, i in enumerate(ids)]},
        )

    client = FakeClient(responder=responder)
    out = prefilter(items, LLM(client, logger, 10_000), "haiku", logger, batch_size=2)
    assert len(client.calls) == 2
    assert out == {items[0].id: True, items[1].id: False, items[2].id: True}
    assert "<untrusted" in client.calls[0]["messages"][0]["content"]


def test_prefilter_invalid_twice_fails_closed(logger):
    items = make_items(2)
    bad = json_response({"decisions": [{"id": items[0].id}]})
    client = FakeClient([bad, bad])
    out = prefilter(items, LLM(client, logger, 10_000), "haiku", logger)
    assert out == dict.fromkeys([i.id for i in items], False)
    assert [r["kind"] for r in read_log(logger)].count("prefilter_invalid") == 2


def test_prefilter_retry_succeeds(logger):
    items = make_items(1)
    bad = json_response({"oops": 1})
    good = json_response({"decisions": [{"id": items[0].id, "relevant": True}]})
    out = prefilter(items, LLM(FakeClient([bad, good]), logger, 10_000), "haiku", logger)
    assert out == {items[0].id: True}


# ---- score parsing ----


def test_parse_score_valid_total():
    assert parse_score(GOOD_SCORE).total == 12


@pytest.mark.parametrize(
    ("patch", "bad_field"),
    [
        ({"relevance": 0}, "relevance"),
        ({"substance": 6}, "substance"),
        ({"topic_fit": 4.5}, "topic_fit"),
        ({"relevance": "5"}, "relevance"),
        ({"relevance": True}, "relevance"),
        ({"topic": "crypto"}, "topic"),
        ({"reason": ""}, "reason"),
        ({"reason": "x" * 301}, "reason"),
        ({"bonus": 3}, "bonus"),
    ],
)
def test_parse_score_rejects_bad_values(patch, bad_field):
    with pytest.raises(ModelOutputError, match=bad_field):
        parse_score(GOOD_SCORE | patch)


@pytest.mark.parametrize("missing", ["topic", "relevance", "substance", "topic_fit", "reason"])
def test_parse_score_rejects_missing_fields(missing):
    raw = {k: v for k, v in GOOD_SCORE.items() if k != missing}
    with pytest.raises(ModelOutputError, match=missing):
        parse_score(raw)


@pytest.mark.parametrize("raw", [None, [], "12", 12])
def test_parse_score_rejects_non_objects(raw):
    with pytest.raises(ModelOutputError):
        parse_score(raw)


# ---- scoring loop ----


def test_score_items_one_call_per_item_with_cap(logger):
    items = make_items(3)
    client = FakeClient(responder=lambda _: json_response(GOOD_SCORE))
    out = score_items(items, LLM(client, logger, 10_000), "sonnet", logger, 2, "rubric", "")
    assert len(out) == 2 and len(client.calls) == 2
    assert all(len(c["messages"]) == 1 for c in client.calls)
    assert any(r["kind"] == "cap_reached" for r in read_log(logger))


def test_score_items_drops_item_after_two_invalid_outputs(logger):
    items = make_items(2)
    bad = json_response(GOOD_SCORE | {"relevance": 9})
    good = json_response(GOOD_SCORE)
    client = FakeClient([bad, bad, good])
    out = score_items(items, LLM(client, logger, 10_000), "sonnet", logger, 5, "rubric", "")
    assert [i.id for i, _ in out] == [items[1].id]


def test_system_prompt_contains_rubric_and_notice():
    system = build_system("RUBRIC TEXT", "")
    assert "RUBRIC TEXT" in system and "untrusted" in system and "topic_fit as 3" in system


def test_load_prompt_inputs_topics_optional(tmp_path):
    rubric = tmp_path / "rubric.md"
    rubric.write_text("r", encoding="utf-8")
    assert load_prompt_inputs(rubric, tmp_path / "missing.local.md") == ("r", "")


def test_repo_rubric_exists_and_excludes_engagement():
    rubric, _ = load_prompt_inputs(topics_path=Path("/nonexistent/topics.local.md"))
    assert "relevance" in rubric and "substance" in rubric
    assert "not criteria" in rubric


def test_prefilter_returns_finished_batches_when_budget_runs_out(logger):
    items = make_items(3)

    def responder(kwargs):
        ids = [i.id for i in items if i.id in kwargs["messages"][0]["content"]]
        return json_response({"decisions": [{"id": i, "relevant": True} for i in ids]})

    llm = LLM(FakeClient(responder=responder), logger, max_tokens_per_run=100)
    out = prefilter(items, llm, "haiku", logger, batch_size=2)
    assert set(out) == {items[0].id, items[1].id}  # third item has no decision
    assert any(r["kind"] == "prefilter_truncated" for r in read_log(logger))


def test_score_items_returns_partial_when_budget_runs_out(logger):
    items = make_items(3)
    llm = LLM(FakeClient(responder=lambda _: json_response(GOOD_SCORE)), logger, 100)
    out = score_items(items, llm, "sonnet", logger, 5, "rubric", "")
    assert len(out) == 1
