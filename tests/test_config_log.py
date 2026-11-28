from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.config import DEFAULT_SETTINGS, Settings, load_settings
from tests.conftest import read_log


def test_default_settings_load():
    s = load_settings(DEFAULT_SETTINGS)
    assert s.brief.max_items == 5
    assert s.brief.min_total_score == 11
    assert s.collect.lookback_hours == 36
    assert s.limits.max_fetches > 0


def test_unknown_settings_key_rejected():
    raw = load_settings(DEFAULT_SETTINGS).model_dump()
    raw["limits"]["max_fetchs"] = 1
    with pytest.raises(ValidationError):
        Settings.model_validate(raw)


def test_logger_writes_jsonl(logger):
    logger.event("model_call", model="m", input_tokens=3)
    logger.event("fetch", url="https://example.org/")
    records = read_log(logger)
    assert [r["kind"] for r in records] == ["model_call", "fetch"]
    assert all(r["run_id"] == "test" and "ts" in r for r in records)
    assert records[0]["input_tokens"] == 3
