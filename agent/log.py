"""Append-only JSONL run log. One file per day, one line per event.

Secret values registered with ``register_secret`` are replaced with ``[redacted]`` in
every log line, and ``redact`` is applied to the brief and to error output as well.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REDACTED = "[redacted]"
MIN_SECRET_LEN = 8
_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """Redact this value from logs and output for the rest of the process. Values
    shorter than MIN_SECRET_LEN are ignored so common short strings are not mangled."""
    if value and len(value) >= MIN_SECRET_LEN:
        _secrets.add(value)
        # the form the value takes inside a JSON string, if escaping changes it
        _secrets.add(json.dumps(value, ensure_ascii=False)[1:-1])


def clear_secrets() -> None:
    _secrets.clear()


def redact(text: str) -> str:
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return text


class RunLogger:
    def __init__(self, logs_dir: Path, run_id: str | None = None) -> None:
        self.run_id = run_id or uuid.uuid4().hex[:12]
        logs_dir.mkdir(parents=True, exist_ok=True)
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        self.path = logs_dir / f"{day}.jsonl"

    def event(self, kind: str, **fields: Any) -> None:
        record = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "kind": kind,
            **fields,
        }
        line = redact(json.dumps(record, ensure_ascii=False, default=str))
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
