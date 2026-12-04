"""Score items against config/rubric.md with structured output from the larger model."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from agent.articles import Article
from agent.config import REPO_ROOT
from agent.host import topics_path as host_topics_path
from agent.llm import LLM, ModelOutputError, TokenBudgetExceeded
from agent.log import RunLogger
from agent.models import Item, Score
from agent.untrusted import UNTRUSTED_NOTICE, wrap_untrusted

# Plain JSON schema for structured output; ranges and lengths are checked by Score.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {
            "type": "string",
            "enum": ["AI security", "secrets & identity", "building with AI"],
        },
        "relevance": {"type": "integer"},
        "substance": {"type": "integer"},
        "topic_fit": {"type": "integer"},
        "reason": {"type": "string"},
    },
    "required": ["topic", "relevance", "substance", "topic_fit", "reason"],
    "additionalProperties": False,
}
RUBRIC_PATH = REPO_ROOT / "config" / "rubric.md"
SUMMARY_CHARS = 2000


def load_prompt_inputs(
    rubric_path: Path = RUBRIC_PATH, topics_path: Path | None = None
) -> tuple[str, str]:
    """Return (rubric, topic notes). Topic notes are optional and local-only; their
    path comes from FEED_AGENT_TOPICS when set (see agent.host)."""
    rubric = rubric_path.read_text(encoding="utf-8")
    topics_path = topics_path or host_topics_path()
    topics = topics_path.read_text(encoding="utf-8") if topics_path.exists() else ""
    return rubric, topics


def build_system(rubric: str, topics: str) -> str:
    topic_block = topics.strip() or "(No topic notes provided. Score topic_fit as 3 by default.)"
    return (
        "You score one item for a reader's daily reading brief.\n\n"
        f"<rubric>\n{rubric.strip()}\n</rubric>\n\n"
        f"<topic_notes>\n{topic_block}\n</topic_notes>\n\n"
        f"{UNTRUSTED_NOTICE}\n\n"
        "Return the topic, the three 1-5 scores and a one-line reason."
    )


def parse_score(raw: object) -> Score:
    try:
        return Score.model_validate(raw)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) or "(root)" for e in exc.errors()})
        raise ModelOutputError(f"invalid score output; bad fields: {', '.join(fields)}") from exc


ARTICLE_CHARS = 6000


def _render(item: Item, article: Article | None = None) -> str:
    published = item.published.isoformat() if item.published else "unknown"
    text = "Item to score:\n\n" + wrap_untrusted(
        f"item {item.id}",
        f"source: {item.source}\nurl: {item.url}\npublished: {published}\n"
        f"title: {item.title}\nsummary: {item.summary[:SUMMARY_CHARS]}",
        max_chars=SUMMARY_CHARS + 1000,
    )
    if article is not None:
        text += "\n\nText of the linked page:\n\n" + wrap_untrusted(
            "article text", article.text, max_chars=ARTICLE_CHARS
        )
    else:
        text += "\n\n(The linked page could not be fetched; judge from the summary.)"
    return text


def score_item(
    item: Item,
    llm: LLM,
    model: str,
    system: str,
    logger: RunLogger,
    article: Article | None = None,
) -> Score | None:
    """Score one item. Returns None if the output fails validation twice."""
    for attempt in (1, 2):
        try:
            raw = llm.call_json(
                purpose="score",
                model=model,
                system=system,
                content=_render(item, article),
                schema=OUTPUT_SCHEMA,
                max_tokens=4000,
                effort="medium",
                meta={"item_id": item.id, "attempt": attempt},
            )
            return parse_score(raw)
        except ModelOutputError as exc:
            logger.event("score_invalid", item_id=item.id, attempt=attempt, error=str(exc))
    return None


def score_items(
    items: Sequence[Item],
    llm: LLM,
    model: str,
    logger: RunLogger,
    max_items: int,
    rubric: str,
    topics: str,
    articles: dict[str, Article] | None = None,
) -> list[tuple[Item, Score]]:
    """Score items one per call, so one item's content cannot affect another's score."""
    system = build_system(rubric, topics)
    if len(items) > max_items:
        logger.event("cap_reached", cap="max_items_scored", dropped=len(items) - max_items)
    scored: list[tuple[Item, Score]] = []
    for item in items[:max_items]:
        article = (articles or {}).get(item.id)
        try:
            score = score_item(item, llm, model, system, logger, article)
        except TokenBudgetExceeded:
            logger.event("score_truncated", scored=len(scored))
            break
        if score is not None:
            scored.append((item, score))
    return scored
