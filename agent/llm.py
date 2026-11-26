"""Thin wrapper over the Anthropic SDK: tool-use calls, a per-run token cap, and a JSONL
log line for every call."""

from __future__ import annotations

import time
from typing import Any

from agent.log import RunLogger


class TokenBudgetExceeded(Exception):
    """The per-run token cap was reached."""


class ModelOutputError(Exception):
    """The model response did not contain valid structured output."""


def tool_uses(resp: Any) -> list[Any]:
    return [b for b in getattr(resp, "content", []) or [] if getattr(b, "type", None) == "tool_use"]


def content_to_params(resp: Any) -> list[dict[str, Any]]:
    """Convert response content blocks into message params for the next turn."""
    out: list[dict[str, Any]] = []
    for b in getattr(resp, "content", []) or []:
        kind = getattr(b, "type", None)
        if kind == "text":
            out.append({"type": "text", "text": b.text})
        elif kind == "tool_use":
            out.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return out


class LLM:
    def __init__(self, client: Any, logger: RunLogger, max_tokens_per_run: int) -> None:
        self.client = client
        self.logger = logger
        self.max_tokens_per_run = max_tokens_per_run
        self.tokens_used = 0
        self.calls = 0

    def create(
        self,
        *,
        purpose: str,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: dict[str, Any],
        max_tokens: int,
        meta: dict[str, Any] | None = None,
    ) -> Any:
        """One logged model call. Raises TokenBudgetExceeded once the run cap is spent."""
        meta = meta or {}
        if self.tokens_used >= self.max_tokens_per_run:
            self.logger.event(
                "model_call_skipped", purpose=purpose, reason="max_tokens reached", **meta
            )
            raise TokenBudgetExceeded(f"token cap {self.max_tokens_per_run} reached")

        started = time.monotonic()
        try:
            resp = self.client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
            )
        except Exception as exc:
            self.logger.event("model_error", purpose=purpose, model=model, error=repr(exc), **meta)
            raise

        self.calls += 1
        usage = getattr(resp, "usage", None)
        in_tok = getattr(usage, "input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0
        self.tokens_used += in_tok + out_tok
        self.logger.event(
            "model_call",
            purpose=purpose,
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            tokens_used_run=self.tokens_used,
            stop_reason=getattr(resp, "stop_reason", None),
            duration_ms=round((time.monotonic() - started) * 1000),
            tool_calls=[{"name": b.name, "input": b.input} for b in tool_uses(resp)],
            **meta,
        )
        return resp

    def call_tool(
        self,
        *,
        purpose: str,
        model: str,
        system: str,
        content: str,
        tool_name: str,
        tool_description: str,
        input_schema: dict[str, Any],
        max_tokens: int,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run one call that must answer through ``tool_name``; return the tool input."""
        resp = self.create(
            purpose=purpose,
            model=model,
            system=system,
            messages=[{"role": "user", "content": content}],
            tools=[
                {"name": tool_name, "description": tool_description, "input_schema": input_schema}
            ],
            tool_choice={"type": "tool", "name": tool_name},
            max_tokens=max_tokens,
            meta=meta,
        )
        block = next((b for b in tool_uses(resp) if b.name == tool_name), None)
        output = getattr(block, "input", None)
        if not isinstance(output, dict):
            raise ModelOutputError(f"no {tool_name} tool call in response")
        return output
