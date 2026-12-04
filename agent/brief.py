"""Primary-source reading and the daily brief.

For each selected item, the model gets the article text and the links found in it, can
call ``fetch_page`` (through the same allowlist and one-hop policy as everything else)
to read a primary source, and finishes with ``record_brief_entry``. Current models do
not accept forced tool choice, so the loop uses ``tool_choice: auto`` with strict tool
schemas, nudges once if a turn ends without a tool call, and on the last turn asks for
the entry as schema-constrained JSON instead of a tool call.

Output hardening: the cited primary source must be a URL that was actually fetched in
this item's loop (or the item URL), and URLs and HTML are stripped from free-text fields
so fetched content cannot plant links or images in the brief.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.articles import Article, fetch_article, is_textual, page_text
from agent.fetch import FetchDenied, Fetcher, host_of
from agent.llm import LLM, response_text, tool_uses
from agent.log import RunLogger, redact
from agent.models import Item, Score, normalize_url
from agent.text import clean_ws, extract_links
from agent.untrusted import UNTRUSTED_NOTICE, wrap_untrusted

PAGE_CHARS = 8000
MAX_TURNS = 4

FETCH_TOOL = "fetch_page"
RECORD_TOOL = "record_brief_entry"


WHAT_MAX = 800
WHY_MAX = 300
QUESTION_MAX = 300


class BriefEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    what_happened: str = Field(min_length=20, max_length=WHAT_MAX)
    primary_source_url: str = Field(min_length=8, max_length=500)
    why_relevant: str = Field(min_length=5, max_length=WHY_MAX)
    open_questions: list[Annotated[str, Field(min_length=5, max_length=QUESTION_MAX)]] = Field(
        min_length=2, max_length=3
    )
    article_is_primary: bool = Field(strict=True)


# Plain JSON schema; lengths and counts are enforced by BriefEntry.
ENTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "what_happened": {"type": "string"},
        "primary_source_url": {"type": "string"},
        "why_relevant": {"type": "string"},
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "article_is_primary": {"type": "boolean"},
    },
    "required": [
        "what_happened",
        "primary_source_url",
        "why_relevant",
        "open_questions",
        "article_is_primary",
    ],
    "additionalProperties": False,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": FETCH_TOOL,
        "description": (
            "Fetch a web page and return its text. Use it to read the primary source "
            "(advisory, paper, docs, repository, vendor write-up) linked from the article. "
            "Only links from the provided list or allowlisted hosts can be fetched."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": RECORD_TOOL,
        "description": "Record the finished brief entry for this item.",
        "strict": True,
        "input_schema": ENTRY_SCHEMA,
    },
]

SYSTEM = f"""You prepare one entry of a daily reading brief on AI security, secrets and \
identity, and building with AI. The reader decides what to read; you report, you do not \
editorialize or write posts.

Steps:
1. Read the item and the article text.
2. Identify the primary source: the original advisory, paper, documentation, repository or \
vendor write-up, not a news article about it. If the article is itself the primary source, \
use it. You may call {FETCH_TOOL} at most twice to read candidates from the link list.
3. Call {RECORD_TOOL} with:
   - what_happened: 2-3 plain sentences on what the source reports, at most \
{WHAT_MAX} characters. Longer entries are rejected.
   - primary_source_url: the primary source you actually read (a URL you fetched, or the \
item URL).
   - why_relevant: one line, at most {WHY_MAX} characters, on why a security or platform \
engineer working with agents would care.
   - open_questions: 2-3 questions the source leaves unanswered, each at most \
{QUESTION_MAX} characters.
   - article_is_primary: true only if the article itself is the original source (the \
vendor's own advisory or post, the paper, the researchers' own write-up); false for news \
coverage or commentary about it.
If you could not read the primary source, say so in what_happened and set \
primary_source_url to the item URL.
Write plain text only: no URLs, markdown or HTML in the text fields.

{UNTRUSTED_NOTICE}"""

_URL = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_TAG = re.compile(r"<[^>]{0,200}>")
_MD = re.compile(r"[!\[\]`|]")


def clean_field(text: str, limit: int = 800) -> str:
    """Plain single-line text: no URLs, HTML tags or markdown link/image/table syntax."""
    text = _URL.sub("[link removed]", text)
    text = _TAG.sub("", text)
    text = _MD.sub("", text)
    return clean_ws(text)[:limit]


@dataclass
class EntryResult:
    item: Item
    score: Score
    entry: BriefEntry
    primary_status: str  # "fetched" | "article" | "not_reached"

    @property
    def primary_fetched(self) -> bool:
        return self.primary_status == "fetched"


_URL_SAFE = ":/?#[]@!$&'()*+,;=%~-._"


def safe_url(url: str) -> str | None:
    """Percent-encode anything that could end a markdown autolink or start new markup.
    Returns None for anything that is not an http(s) URL, so it is never rendered as a
    link."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    return quote(url.strip(), safe=_URL_SAFE)


def _link(url: str) -> str:
    safe = safe_url(url)
    return f"<{safe}>" if safe else "(link omitted: not an http(s) URL)"


def _norm(url: str) -> str | None:
    try:
        return normalize_url(url)
    except ValueError:
        return None


def _remember(seen: dict[str, str], *urls: str) -> None:
    for url in urls:
        key = _norm(url)
        if key:
            seen.setdefault(key, url)


def write_entry(
    item: Item,
    score: Score,
    fetcher: Fetcher,
    llm: LLM,
    model: str,
    logger: RunLogger,
    article: Article | None = None,
) -> EntryResult | None:
    """Write one brief entry. ``article`` is the page fetched before scoring; if it is
    missing, the item URL is fetched here."""
    meta = {"item_id": item.id}
    # normalized URL -> the URL actually fetched; only successful fetches go in.
    article_urls: dict[str, str] = {}
    tool_fetched: dict[str, str] = {}
    if article is None:
        article = fetch_article(item, fetcher, logger)
    article_text = item.summary
    links: tuple[tuple[str, str], ...] = ()
    if article is not None:
        _remember(article_urls, article.final_url, item.url)
        article_text = article.text or item.summary
        links = article.links

    link_lines = "\n".join(f"- {u} ({t[:80]})" for u, t in links) or "(none)"
    published = item.published.date().isoformat() if item.published else "unknown"
    content = (
        f"Item from source '{item.source}', published {published}.\n\n"
        + wrap_untrusted("item", f"title: {item.title}\nurl: {item.url}", max_chars=1000)
        + "\n\n"
        + wrap_untrusted("article text", article_text, max_chars=PAGE_CHARS)
        + "\n\n"
        + wrap_untrusted("links found in the article", link_lines, max_chars=6000)
    )
    messages: list[Any] = [{"role": "user", "content": content}]

    def finish(raw: Any, turn: int) -> EntryResult | str:
        """Validated result, or an error message to send back to the model."""
        try:
            entry = BriefEntry.model_validate(raw)
        except ValidationError as exc:
            logger.event("brief_invalid", turn=turn, errors=exc.error_count(), **meta)
            return f"Invalid entry: {exc.error_count()} field errors. Fix them and resubmit."
        cited = _norm(entry.primary_source_url)
        # The rendered URL is always one we fetched (or the item URL), never the
        # model's string, so fetched content cannot inject markup through it.
        if cited and cited in tool_fetched:
            status, url = "fetched", tool_fetched[cited]
        elif cited and cited in article_urls and entry.article_is_primary:
            status, url = "article", article_urls[cited]
        else:
            if not cited or (cited not in article_urls and cited not in tool_fetched):
                logger.event(
                    "primary_url_replaced",
                    cited=entry.primary_source_url,
                    reason="not successfully fetched in this loop",
                    **meta,
                )
            status, url = "not_reached", item.url
        entry = entry.model_copy(update={"primary_source_url": url})
        logger.event("primary_status", status=status, **meta)
        return EntryResult(item, score, entry, status)

    for turn in range(MAX_TURNS):
        if turn == MAX_TURNS - 1:
            # Last turn: no more tools; the entry comes back as schema-constrained JSON.
            resp = llm.create(
                purpose="brief",
                model=model,
                system=SYSTEM,
                messages=messages,
                tools=TOOLS,
                tool_choice={"type": "none"},
                output_config={
                    "format": {"type": "json_schema", "schema": ENTRY_SCHEMA},
                    "effort": "medium",
                },
                max_tokens=8000,
                meta=meta | {"turn": turn, "final": True},
            )
            try:
                raw = json.loads(response_text(resp))
            except json.JSONDecodeError:
                logger.event("brief_invalid", turn=turn, errors="not JSON", **meta)
                return None
            result = finish(raw, turn)
            return result if isinstance(result, EntryResult) else None

        resp = llm.create(
            purpose="brief",
            model=model,
            system=SYSTEM,
            messages=messages,
            tools=TOOLS,
            tool_choice={"type": "auto"},
            output_config={"effort": "medium"},
            max_tokens=8000,
            meta=meta | {"turn": turn},
        )
        # Pass content back unchanged (thinking blocks included).
        messages.append({"role": "assistant", "content": resp.content})
        calls = tool_uses(resp)
        if not calls:
            logger.event("brief_no_tool_call", turn=turn, **meta)
            messages.append(
                {"role": "user", "content": f"Call {RECORD_TOOL} now with the finished entry."}
            )
            continue
        results: list[dict[str, Any]] = []
        for call in calls:
            if call.name == FETCH_TOOL:
                text, final_url = _run_fetch(call.input, fetcher, logger, meta)
                if final_url:
                    _remember(tool_fetched, final_url, str(call.input.get("url", "")).strip())
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": text})
            elif call.name == RECORD_TOOL:
                result = finish(call.input, turn)
                if isinstance(result, EntryResult):
                    return result
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "is_error": True,
                        "content": result,
                    }
                )
            else:
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "is_error": True,
                        "content": f"Unknown tool {call.name}.",
                    }
                )
        messages.append({"role": "user", "content": results})
    return None


def _run_fetch(
    tool_input: dict[str, Any], fetcher: Fetcher, logger: RunLogger, meta: dict[str, Any]
) -> tuple[str, str | None]:
    """Run fetch_page. Returns (tool result text, final URL if the page was read)."""
    url = str(tool_input.get("url", "")).strip()
    logger.event("tool_call", tool=FETCH_TOOL, url=url, **meta)
    try:
        result = fetcher.get(url)
    except (FetchDenied, httpx.HTTPError) as exc:
        logger.event("tool_result", tool=FETCH_TOOL, url=url, ok=False, error=str(exc), **meta)
        return f"Fetch refused or failed: {exc}", None
    if result.status != 200 or not is_textual(result):
        reason = (
            f"HTTP {result.status}"
            if result.status != 200
            else f"unsupported content type: {result.content_type or 'unknown'}"
        )
        logger.event("tool_result", tool=FETCH_TOOL, url=url, ok=False, error=reason, **meta)
        return f"Not readable: {reason}", None
    logger.event("tool_result", tool=FETCH_TOOL, url=url, ok=True, status=result.status, **meta)
    text = wrap_untrusted(f"page {result.final_url}", page_text(result), PAGE_CHARS)
    # Links on this page to trusted primary hosts become fetchable (the Fetcher still
    # enforces depth); other links are not registered from tool-fetched pages.
    primary = [
        u
        for u, _ in extract_links(result.text, result.final_url, main_only=True)
        if host_of(u) in fetcher.primary_hosts
    ][:20]
    if primary and fetcher.allow_links_from(result, primary):
        text += "\n\nLinks on this page to trusted primary-source hosts:\n" + "\n".join(
            f"- {u}" for u in primary
        )
    return text, result.final_url


# ---- rendering ----


@dataclass
class RunStats:
    run_id: str
    sources_ok: int
    sources_failed: int
    collected: int
    new: int
    prefilter_kept: int
    scored: int
    cleared: int
    tokens: int
    min_total: int


def _primary_line(r: EntryResult) -> str:
    if r.primary_status == "fetched":
        return f"- **Primary source:** {_link(r.entry.primary_source_url)}"
    if r.primary_status == "article":
        return f"- **Primary source:** {_link(r.entry.primary_source_url)} (the article itself)"
    return "- **Primary source:** not reached (the article below is secondary coverage)"


def render_brief(day: date, entries: list[EntryResult], stats: RunStats) -> str:
    lines = [f"# AI x security brief: {day.isoformat()}", ""]
    if not entries:
        lines += [
            f"Nothing cleared the bar today (no item scored {stats.min_total} or more out of 15).",
            "",
        ]
    else:
        lines += [f"{len(entries)} item(s) scored {stats.min_total}+ out of 15.", ""]
    for n, r in enumerate(entries, 1):
        s, e = r.score, r.entry
        lines += [
            f"## {n}. {clean_field(r.item.title, 200)}",
            "",
            f"- **Topic:** {s.topic}",
            f"- **Score:** {s.total}/15 (relevance {s.relevance}, substance {s.substance}, "
            f"topic fit {s.topic_fit})",
            _primary_line(r),
            f"- **Article:** {_link(r.item.url)} ({r.item.source})",
            "",
            clean_field(e.what_happened),
            "",
            f"**Why it's relevant:** {clean_field(e.why_relevant, 300)}",
            "",
            "**Open questions:**",
            "",
            *[f"- {clean_field(q, 300)}" for q in e.open_questions],
            "",
        ]
    lines += [
        "---",
        "",
        f"Run `{stats.run_id}`: {stats.sources_ok} sources read ({stats.sources_failed} failed), "
        f"{stats.collected} items collected, {stats.new} new, {stats.prefilter_kept} passed "
        f"the prefilter, {stats.scored} scored, {stats.cleared} cleared the bar. "
        f"{stats.tokens} tokens.",
        "",
    ]
    return "\n".join(lines)


def write_brief(out_dir: Path, day: date, markdown: str, run_id: str = "") -> Path:
    """Write the day's brief. A later run on the same day writes a run-suffixed file
    instead of replacing the earlier brief."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{day.isoformat()}.md"
    if path.exists() and run_id:
        path = out_dir / f"{day.isoformat()}.{run_id}.md"
    path.write_text(redact(markdown), encoding="utf-8", newline="\n")
    return path
