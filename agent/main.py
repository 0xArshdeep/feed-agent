"""Entry point: one run of the pipeline.

collect -> dedupe -> prefilter -> fetch articles -> score -> read primary sources -> brief -> write
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import anthropic
import httpx

from agent.articles import fetch_articles
from agent.brief import EntryResult, RunStats, render_brief, write_brief, write_entry
from agent.config import REPO_ROOT, Settings, load_settings
from agent.deliver import (
    DeliveryError,
    deliver_brief,
    email_config_from_env,
    send_failure_notice,
)
from agent.fetch import USER_AGENT, FetchDenied, Fetcher
from agent.host import load_secret, state_root
from agent.llm import LLM, TokenBudgetExceeded
from agent.log import RunLogger, redact, register_secret
from agent.memory import Memory
from agent.models import Item
from agent.prefilter import prefilter
from agent.scoring import load_prompt_inputs, score_items
from agent.sources import (
    SourceConfig,
    allowed_hosts,
    collect_source,
    load_primary_hosts,
    load_sources,
)


def run(
    settings: Settings,
    sources: list[SourceConfig],
    client: Any,
    *,
    root: Path = REPO_ROOT,
    http_client: httpx.Client | None = None,
    now: datetime | None = None,
    rubric: str | None = None,
    topics: str | None = None,
    primary_hosts: list[str] | None = None,
    deliver: Callable[[date, str, RunLogger], None] | None = None,
) -> Path:
    """Run the pipeline once and write the brief. If ``deliver`` is given it is called
    with the brief after it is written; a DeliveryError from it is logged and re-raised
    after the run is recorded."""
    now = now or datetime.now(UTC)
    limits = settings.limits
    logger = RunLogger(root / settings.paths.logs_dir)
    logger.event(
        "run_start",
        sources=len(sources),
        models=settings.models.model_dump(),
        limits=limits.model_dump(),
    )
    http = http_client or httpx.Client(
        timeout=limits.request_timeout_seconds, headers={"User-Agent": USER_AGENT}
    )
    fetcher = Fetcher(
        allowed_hosts(sources), limits, logger, client=http, primary_hosts=primary_hosts or ()
    )
    memory = Memory(root / settings.paths.data_dir / "memory.db")
    llm = LLM(client, logger, limits.max_tokens)
    if rubric is None or topics is None:
        rubric, topics = load_prompt_inputs()
    since = now - timedelta(hours=settings.collect.lookback_hours)

    try:
        # 1. Collect
        collected: list[Item] = []
        sources_ok = sources_failed = 0
        for src in sources:
            try:
                items = collect_source(src, fetcher, since)
            except (FetchDenied, httpx.HTTPError, ValueError, RuntimeError) as exc:
                sources_failed += 1
                logger.event("source_failed", source=src.id, error=str(exc))
                continue
            sources_ok += 1
            if src.kind == "html" and not memory.has_source(src.id):
                memory.mark_seen(items, logger.run_id)
                logger.event("source_seeded", source=src.id, items=len(items))
                items = []
            logger.event("source_collected", source=src.id, items=len(items))
            collected.extend(items)
        if len(collected) > limits.max_items_collected:
            logger.event(
                "cap_reached",
                cap="max_items_collected",
                dropped=len(collected) - limits.max_items_collected,
            )
            collected = collected[: limits.max_items_collected]

        # 2. Dedupe
        new = memory.filter_new(collected)
        logger.event("dedupe", collected=len(collected), new=len(new))

        # 3. Prefilter
        to_prefilter = new[: limits.max_items_prefiltered]
        if len(new) > len(to_prefilter):
            logger.event(
                "cap_reached",
                cap="max_items_prefiltered",
                dropped=len(new) - len(to_prefilter),
            )
        api_failed = False
        # Items with a final decision this run; only these are marked seen. Items left
        # out by a cap, the token budget or an API error stay new for the next run.
        processed: list[Item] = []
        kept: list[Item] = []
        articles: dict = {}
        scored: list = []
        entries: list[EntryResult] = []
        cleared: list = []
        try:
            decisions = prefilter(to_prefilter, llm, settings.models.prefilter, logger)
            for it in to_prefilter:
                if it.id not in decisions:
                    continue
                keep = decisions[it.id]
                memory.record_decision(it, logger.run_id, "prefilter", "keep" if keep else "drop")
                if keep:
                    kept.append(it)
                else:
                    processed.append(it)

            # 4. Fetch the linked page for each kept item, then score with its text
            if len(kept) > limits.max_items_scored:
                logger.event(
                    "cap_reached",
                    cap="max_items_scored",
                    dropped=len(kept) - limits.max_items_scored,
                )
            to_score = kept[: limits.max_items_scored]
            articles = fetch_articles(to_score, fetcher, logger)
            logger.event("articles", requested=len(to_score), fetched=len(articles))
            scored = score_items(
                to_score,
                llm,
                settings.models.scoring,
                logger,
                limits.max_items_scored,
                rubric,
                topics,
                articles,
            )
            if llm.exhausted:
                processed.extend(it for it, _ in scored)
            else:
                # every item sent to scoring got a score or two invalid outputs
                processed.extend(to_score)
            for it, sc in scored:
                memory.record_score(it, logger.run_id, settings.models.scoring, sc)
                logger.event(
                    "score",
                    item_id=it.id,
                    source=it.source,
                    url=it.url,
                    title=it.title,
                    topic=sc.topic,
                    relevance=sc.relevance,
                    substance=sc.substance,
                    topic_fit=sc.topic_fit,
                    total=sc.total,
                    reason=sc.reason,
                )

            # 5-6. Primary sources and brief entries for the top items
            cleared = sorted(
                (p for p in scored if p[1].total >= settings.brief.min_total_score),
                key=lambda p: p[1].total,
                reverse=True,
            )[: settings.brief.max_items]
            for it, sc in cleared:
                result = write_entry(
                    it, sc, fetcher, llm, settings.models.brief, logger, articles.get(it.id)
                )
                decision = "brief" if result else "brief_failed"
                memory.record_decision(it, logger.run_id, "brief", decision)
                if result:
                    entries.append(result)
            if llm.exhausted:
                # cleared items without an entry get another chance next run
                briefed = {r.item.id for r in entries}
                unfinished = {it.id for it, _ in cleared if it.id not in briefed}
                processed = [it for it in processed if it.id not in unfinished]
        except TokenBudgetExceeded as exc:
            logger.event("run_truncated", reason=str(exc))
        except anthropic.APIError as exc:
            # Write what we have; items without a final decision stay unmarked.
            api_failed = True
            logger.event("run_error", stage="model", error=repr(exc))

        # 7. Write
        stats = RunStats(
            run_id=logger.run_id,
            sources_ok=sources_ok,
            sources_failed=sources_failed,
            collected=len(collected),
            new=len(new),
            prefilter_kept=len(kept),
            scored=len(scored),
            cleared=len(cleared),
            tokens=llm.tokens_used,
            min_total=settings.brief.min_total_score,
        )
        day = now.date()
        path = write_brief(
            root / settings.paths.out_dir, day, render_brief(day, entries, stats), logger.run_id
        )
        memory.mark_seen(processed, logger.run_id)
        if llm.exhausted:
            logger.event("run_truncated", reason="token cap reached")
        delivery_error: DeliveryError | None = None
        email = "off"
        if deliver is not None:
            try:
                deliver(day, path.read_text(encoding="utf-8"), logger)
                email = "sent"
            except DeliveryError as exc:
                delivery_error = exc
                email = "failed"
        logger.event(
            "run_end",
            out=str(path),
            email=email,
            api_failed=api_failed,
            marked_seen=len(processed),
            left_for_next_run=len(new) - len(processed),
            brief_items=len(entries),
            model_calls=llm.calls,
            tokens=llm.tokens_used,
            fetches=fetcher.fetch_count,
            primary_fetches=fetcher.primary_fetch_count,
            **{k: v for k, v in vars(stats).items() if k not in ("run_id", "tokens")},
        )
        if delivery_error is not None:
            raise delivery_error
        return path
    finally:
        memory.close()
        if http_client is None:
            http.close()


def main() -> int:
    """Exit codes: 0 ok, 1 run crashed, 2 missing or invalid configuration,
    3 brief written but not emailed."""
    # First output of every run, so a stall before the pipeline starts is visible in
    # the scheduler log (anything after this line is the agent, not uv).
    started = datetime.now(UTC).isoformat(timespec="seconds")
    print(f"feed-agent starting {started}", flush=True)
    try:
        api_key = load_secret("anthropic_api_key", "ANTHROPIC_API_KEY")
    except (OSError, ValueError):  # unreadable, oversized or non-UTF-8 file
        print("Could not read the Anthropic API key credential file.", file=sys.stderr)
        return 2
    if not api_key:
        print(
            "ANTHROPIC_API_KEY is not set (no credential file and no environment variable).",
            file=sys.stderr,
        )
        return 2
    register_secret(api_key)
    try:
        email = email_config_from_env()
    except DeliveryError as exc:
        print(f"Email configuration error: {exc}", file=sys.stderr)
        return 2
    deliver = None
    if email is not None:

        def deliver(day: date, text: str, logger: RunLogger) -> None:
            deliver_brief(email, day, text, logger)

    try:
        path = run(
            load_settings(),
            load_sources(),
            anthropic.Anthropic(api_key=api_key),
            root=state_root(),
            primary_hosts=load_primary_hosts(),
            deliver=deliver,
        )
    except DeliveryError as exc:
        print(f"Brief written but not emailed: {exc}", file=sys.stderr)
        return 3
    except Exception:
        print(redact(traceback.format_exc()), file=sys.stderr)
        if email is not None:
            try:
                send_failure_notice(email, started)
            except Exception as exc:  # best effort only
                print(redact(f"Failure notice not sent: {exc!r}"), file=sys.stderr)
        return 1
    print(f"Brief written to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
