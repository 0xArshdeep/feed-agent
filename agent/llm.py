"""Thin wrapper over the Anthropic SDK: forced tool-use calls, a per-run token cap,
and a JSONL log line for every call."""

from __future__ import annotations

import time
from typing import Any

from agent.log import RunLogger


class TokenBudgetExceeded(Exception):
    """The per-run token cap was reached."""


class ModelOutputError(Exception):
    """The model response did not contain valid structured output."""


class LLM:
    def __init__(self, client: Any, logger: RunLogger, max_tokens_per_run: int) -> None:
        self.client = client
        self.logger = logger
        self.max_tokens_per_run = max_tokens_per_run
        self.tokens_used = 0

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
                messages=[{"role": "user", "content": content}],
                tools=[
                    {
                        "name": tool_name,
                        "description": tool_description,
                        "input_schema": input_schema,
                    }
                ],
                tool_choice={"type": "tool", "name": tool_name},
            )
        except Exception as exc:
            self.logger.event("model_error", purpose=purpose, model=model, error=repr(exc), **meta)
            raise

        usage = getattr(resp, "usage", None)
        in_tok = getattr(usage, "input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0
        self.tokens_used += in_tok + out_tok

        block = next(
            (
                b
                for b in getattr(resp, "content", [])
                if getattr(b, "type", None) == "tool_use" and getattr(b, "name", None) == tool_name
            ),
            None,
        )
        output = getattr(block, "input", None) if block is not None else None
        self.logger.event(
            "model_call",
            purpose=purpose,
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            tokens_used_run=self.tokens_used,
            stop_reason=getattr(resp, "stop_reason", None),
            duration_ms=round((time.monotonic() - started) * 1000),
            output=output,
            **meta,
        )
        if not isinstance(output, dict):
            raise ModelOutputError(f"no {tool_name} tool call in response")
        return output
