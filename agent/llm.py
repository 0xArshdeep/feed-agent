"""Thin wrapper over the Anthropic SDK: structured-output calls, tool-use turns, a
per-run token cap, and a JSONL log line for every call.

Current models reject forced ``tool_choice``, so single-shot structured answers use
``output_config.format`` (JSON schema), and tool loops use ``tool_choice: auto`` with
``strict`` tool schemas.
"""

from __future__ import annotations

import json
import time
from typing import Any

from agent.log import RunLogger


class TokenBudgetExceeded(Exception):
    """The per-run token cap was reached."""


class ModelOutputError(Exception):
    """The model response did not contain valid structured output."""


def tool_uses(resp: Any) -> list[Any]:
    return [b for b in getattr(resp, "content", []) or [] if getattr(b, "type", None) == "tool_use"]


def response_text(resp: Any) -> str:
    return "".join(
        b.text for b in getattr(resp, "content", []) or [] if getattr(b, "type", None) == "text"
    )


class LLM:
    def __init__(self, client: Any, logger: RunLogger, max_tokens_per_run: int) -> None:
        self.client = client
        self.logger = logger
        self.max_tokens_per_run = max_tokens_per_run
        self.tokens_used = 0
        self.calls = 0

    @property
    def exhausted(self) -> bool:
        return self.tokens_used >= self.max_tokens_per_run

    def create(
        self,
        *,
        purpose: str,
        model: str,
        system: str,
        messages: list[Any],
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | None = None,
        output_config: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Any:
        """One logged model call. Raises TokenBudgetExceeded once the run cap is spent."""
        meta = meta or {}
        if self.tokens_used >= self.max_tokens_per_run:
            self.logger.event(
                "model_call_skipped", purpose=purpose, reason="max_tokens reached", **meta
            )
            raise TokenBudgetExceeded(f"token cap {self.max_tokens_per_run} reached")

        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
        }
        if tools is not None:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        if output_config is not None:
            kwargs["output_config"] = output_config

        started = time.monotonic()
        try:
            resp = self.client.messages.create(**kwargs)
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

    def call_json(
        self,
        *,
        purpose: str,
        model: str,
        system: str,
        content: str,
        schema: dict[str, Any],
        max_tokens: int,
        effort: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Any:
        """One call constrained to a JSON schema; returns the parsed JSON value."""
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if effort:
            output_config["effort"] = effort
        resp = self.create(
            purpose=purpose,
            model=model,
            system=system,
            messages=[{"role": "user", "content": content}],
            max_tokens=max_tokens,
            output_config=output_config,
            meta=meta,
        )
        stop = getattr(resp, "stop_reason", None)
        if stop in ("refusal", "max_tokens"):
            raise ModelOutputError(f"no usable output (stop_reason={stop})")
        text = response_text(resp)
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelOutputError("response was not valid JSON") from exc
        self.logger.event("model_output", purpose=purpose, output=value, **(meta or {}))
        return value
