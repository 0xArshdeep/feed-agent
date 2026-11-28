"""Fake Anthropic client for tests. No network calls."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any


def tool_block(name: str, payload: Any, block_id: str = "toolu_1"):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=payload)


def tool_response(name: str, payload: Any, in_tok: int = 100, out_tok: int = 20):
    return blocks_response([tool_block(name, payload)], in_tok, out_tok)


def blocks_response(blocks: list, in_tok: int = 100, out_tok: int = 20):
    return SimpleNamespace(
        content=blocks,
        usage=SimpleNamespace(input_tokens=in_tok, output_tokens=out_tok),
        stop_reason="tool_use",
    )


def json_response(payload: Any, in_tok: int = 100, out_tok: int = 20, stop: str = "end_turn"):
    """A structured-output response: one text block holding JSON."""
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=in_tok, output_tokens=out_tok),
        stop_reason=stop,
    )


def text_response(text: str):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=50, output_tokens=10),
        stop_reason="end_turn",
    )


class FakeClient:
    """Returns queued responses in order, or calls ``responder(kwargs)`` per request."""

    def __init__(self, responses: list | None = None, responder: Callable | None = None):
        self._responses = list(responses or [])
        self._responder = responder
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        # Snapshot: the caller keeps appending to the same messages list.
        self.calls.append(copy.deepcopy(kwargs))
        if self._responder is not None:
            return self._responder(kwargs)
        return self._responses.pop(0)
