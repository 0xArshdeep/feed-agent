"""Host paths, secret loading and redaction."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent import host
from agent.config import REPO_ROOT
from agent.log import REDACTED, RunLogger, redact, register_secret

# Built at runtime so no literal that looks like a credential sits in the source.
FAKE = "not-a-real-" + "credential-" + "x" * 12


def test_state_root_defaults_to_repo_and_follows_env(monkeypatch, tmp_path):
    assert host.state_root() == REPO_ROOT
    monkeypatch.setenv("FEED_AGENT_STATE_DIR", str(tmp_path))
    assert host.state_root() == tmp_path


def test_topics_path_defaults_to_config_and_follows_env(monkeypatch, tmp_path):
    assert host.topics_path() == REPO_ROOT / "config" / "topics.local.md"
    target = tmp_path / "topics.local.md"
    monkeypatch.setenv("FEED_AGENT_TOPICS", str(target))
    assert host.topics_path() == target


def test_load_prompt_inputs_reads_topics_from_env_path(monkeypatch, tmp_path):
    from agent.scoring import load_prompt_inputs

    notes = tmp_path / "notes.local.md"
    notes.write_text("notes", encoding="utf-8")
    monkeypatch.setenv("FEED_AGENT_TOPICS", str(notes))
    assert load_prompt_inputs()[1] == "notes"


def test_secret_from_credentials_directory_wins_over_env(monkeypatch, tmp_path):
    (tmp_path / "anthropic_api_key").write_text(FAKE + "\n", encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env-value")
    assert host.load_secret("anthropic_api_key", "ANTHROPIC_API_KEY") == FAKE


def test_secret_falls_back_to_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))  # no file in it
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env-value")
    assert host.load_secret("anthropic_api_key", "ANTHROPIC_API_KEY") == "from-env-value"
    (tmp_path / "anthropic_api_key").write_text("  \n", encoding="utf-8")  # empty file
    assert host.load_secret("anthropic_api_key", "ANTHROPIC_API_KEY") == "from-env-value"


def test_secret_missing_returns_none(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert host.load_secret("anthropic_api_key", "ANTHROPIC_API_KEY") is None


def test_oversized_credential_file_is_rejected(monkeypatch, tmp_path):
    (tmp_path / "anthropic_api_key").write_text("x" * 5000, encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    with pytest.raises(ValueError):
        host.load_secret("anthropic_api_key", "ANTHROPIC_API_KEY")


def test_redact_replaces_registered_values_only():
    register_secret(FAKE)
    register_secret("short")  # below the minimum length, ignored
    assert redact(f"a {FAKE} b short") == f"a {REDACTED} b short"


def test_logger_redacts_secret_in_any_field(tmp_path: Path):
    register_secret(FAKE)
    logger = RunLogger(tmp_path, run_id="t")
    logger.event("x", error=f"header x-api-key: {FAKE}", nested={"v": [FAKE]})
    text = logger.path.read_text(encoding="utf-8")
    assert FAKE not in text
    record = json.loads(text)
    assert record["error"] == f"header x-api-key: {REDACTED}"
    assert record["nested"] == {"v": [REDACTED]}


def test_main_uses_credential_file_and_state_dir(monkeypatch, tmp_path):
    import agent.main as main_mod

    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "anthropic_api_key").write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(creds))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("FEED_AGENT_STATE_DIR", str(tmp_path / "state"))
    seen = {}

    def fake_run(settings, sources, client, *, root, primary_hosts, deliver=None):
        seen["key"] = client.api_key
        seen["root"] = root
        return root / "out" / "brief.md"

    monkeypatch.setattr(main_mod, "run", fake_run)
    assert main_mod.main() == 0
    assert seen == {"key": FAKE, "root": tmp_path / "state"}
    assert redact(FAKE) == REDACTED  # registered for redaction


def test_main_redacts_secret_from_crash_output(monkeypatch, capsys):
    import agent.main as main_mod

    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE)

    def crashing_run(*_args, **_kwargs):
        raise RuntimeError(f"boom {FAKE}")

    monkeypatch.setattr(main_mod, "run", crashing_run)
    assert main_mod.main() == 1
    out = capsys.readouterr()
    assert FAKE not in out.out + out.err
    assert f"boom {REDACTED}" in out.err
