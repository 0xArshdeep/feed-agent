"""Host integration: where run state lives, where the local topic notes are, and how
secrets are read.

The defaults keep a plain checkout working (state under the repo, key from the
environment). A server sets these instead:

- ``FEED_AGENT_STATE_DIR``: directory that holds ``out/``, ``logs/`` and ``data/``.
- ``FEED_AGENT_TOPICS``: path of the local topic notes file.
- ``CREDENTIALS_DIRECTORY``: set by systemd ``LoadCredential=``. A secret is read from
  the file of the same name there before falling back to the environment, so the key
  is not in the process environment on the server.
"""

from __future__ import annotations

import os
from pathlib import Path

from agent.config import REPO_ROOT

STATE_DIR_ENV = "FEED_AGENT_STATE_DIR"
TOPICS_ENV = "FEED_AGENT_TOPICS"
CREDENTIALS_DIR_ENV = "CREDENTIALS_DIRECTORY"
DEFAULT_TOPICS = REPO_ROOT / "config" / "topics.local.md"
MAX_SECRET_FILE_BYTES = 4096


def state_root() -> Path:
    """Root for the relative ``paths`` in settings.yaml."""
    value = os.environ.get(STATE_DIR_ENV, "").strip()
    return Path(value) if value else REPO_ROOT


def topics_path() -> Path:
    value = os.environ.get(TOPICS_ENV, "").strip()
    return Path(value) if value else DEFAULT_TOPICS


def load_secret(name: str, env_var: str) -> str | None:
    """Return a secret from ``$CREDENTIALS_DIRECTORY/<name>`` if that file exists and is
    non-empty, else from ``env_var``. Returns None when neither is set."""
    cred_dir = os.environ.get(CREDENTIALS_DIR_ENV, "").strip()
    if cred_dir:
        path = Path(cred_dir) / name
        if path.is_file():
            if path.stat().st_size > MAX_SECRET_FILE_BYTES:
                raise ValueError(f"credential file {name} is larger than expected")
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
    value = os.environ.get(env_var, "").strip()
    return value or None
