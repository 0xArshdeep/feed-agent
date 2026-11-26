from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.config import DEFAULT_SETTINGS, Limits, load_settings
from agent.log import RunLogger


@pytest.fixture
def limits() -> Limits:
    return load_settings(DEFAULT_SETTINGS).limits.model_copy(
        update={"max_fetches": 10, "max_primary_fetches": 2, "max_redirects": 3}
    )


@pytest.fixture
def logger(tmp_path: Path) -> RunLogger:
    return RunLogger(tmp_path / "logs", run_id="test")


def read_log(logger: RunLogger) -> list[dict]:
    return [json.loads(line) for line in logger.path.read_text(encoding="utf-8").splitlines()]
