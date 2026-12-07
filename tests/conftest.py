from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.config import DEFAULT_SETTINGS, Limits, load_settings
from agent.log import RunLogger, clear_secrets


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """Tests never touch real DNS: every host resolves to a public documentation address."""
    monkeypatch.setattr("agent.fetch.resolve_host", lambda host: ["93.184.216.34"])


@pytest.fixture(autouse=True)
def isolated_host(monkeypatch):
    """Host settings and registered secrets from the real environment never reach tests."""
    for var in (
        "FEED_AGENT_STATE_DIR",
        "FEED_AGENT_TOPICS",
        "CREDENTIALS_DIRECTORY",
        "FEED_AGENT_EMAIL_TO",
        "FEED_AGENT_EMAIL_FROM",
        "RESEND_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    clear_secrets()
    yield
    clear_secrets()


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
