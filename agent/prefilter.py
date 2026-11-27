"""Cheap yes/no topic gate, run in batches on the small model."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.llm import LLM, ModelOutputError, TokenBudgetExceeded
from agent.log import RunLogger
from agent.models import Item
from agent.untrusted import UNTRUSTED_NOTICE, wrap_untrusted

SUMMARY_CHARS = 600

# Plain JSON schema for structured output; value checks happen in pydantic below.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "relevant": {"type": "boolean"}},
                "required": ["id", "relevant"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["decisions"],
    "additionalProperties": False,
}

SYSTEM = f"""You screen news and research items for a reader who works on security for \
AI agents and platforms.

For each item, answer one question: is it about AI security, secrets and identity \
(credentials, keys, tokens, auth for services or agents), or building with AI \
(agents, tool use, model APIs, evals)? Answer relevant=true or relevant=false. When an item \
is a general security story with no AI, agent, secrets or identity angle, answer false.

{UNTRUSTED_NOTICE}

Return exactly one decision per item id."""


class PrefilterDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    relevant: bool = Field(strict=True)


class PrefilterOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[PrefilterDecision]


def parse_prefilter(raw: object, expected_ids: Sequence[str]) -> dict[str, bool]:
    """Validate model output. Unknown ids are ignored; ids the model left out count as
    not relevant; for a repeated id the first answer wins."""
    try:
        parsed = PrefilterOutput.model_validate(raw)
    except ValidationError as exc:
        raise ModelOutputError(f"invalid prefilter output: {exc.error_count()} errors") from exc
    expected = set(expected_ids)
    result: dict[str, bool] = {}
    for d in parsed.decisions:
        if d.id in expected and d.id not in result:
            result[d.id] = d.relevant
    return {i: result.get(i, False) for i in expected_ids}


def _render(items: Sequence[Item]) -> str:
    blocks = [
        wrap_untrusted(
            f"item {it.id}",
            f"id: {it.id}\nsource: {it.source}\ntitle: {it.title}\n"
            f"summary: {it.summary[:SUMMARY_CHARS]}",
        )
        for it in items
    ]
    return "Items to screen:\n\n" + "\n\n".join(blocks)


def prefilter(
    items: Sequence[Item],
    llm: LLM,
    model: str,
    logger: RunLogger,
    batch_size: int = 25,
) -> dict[str, bool]:
    """Return {item_id: relevant} for every batch that finished. A batch whose output
    fails validation twice is marked not relevant and logged, so a bad response cannot
    push items through. If the token cap is hit, the finished batches are returned and
    the rest are left without a decision."""
    decisions: dict[str, bool] = {}
    for start in range(0, len(items), batch_size):
        batch = items[start : start + batch_size]
        ids = [it.id for it in batch]
        for attempt in (1, 2):
            try:
                raw = llm.call_json(
                    purpose="prefilter",
                    model=model,
                    system=SYSTEM,
                    content=_render(batch),
                    schema=OUTPUT_SCHEMA,
                    max_tokens=4000 + 40 * len(batch),
                    effort="low",
                    meta={"item_ids": ids, "attempt": attempt},
                )
                decisions.update(parse_prefilter(raw, ids))
                break
            except TokenBudgetExceeded:
                logger.event("prefilter_truncated", remaining=len(items) - start)
                return decisions
            except ModelOutputError as exc:
                logger.event("prefilter_invalid", item_ids=ids, attempt=attempt, error=str(exc))
        else:
            decisions.update(dict.fromkeys(ids, False))
    return decisions
