# feed-agent

A personal agent that scouts public AI security sources, filters them to a few topics,
and writes a short daily brief of items worth reading.

**What it does:** collects items from public feeds, scores them against a public rubric,
reads the primary source for the top items, and writes a local markdown brief.

**What it doesn't do:** it doesn't draft, schedule or publish posts, and it can't post
anywhere. It doesn't read email, calendars or any private data.

Status: v1.0 released. Next is v2: run on an always-on host and email the brief. See
[PLAN.md](PLAN.md) for the design and roadmap.

Disclosure: the author works at Infisical. v4 tests Infisical's Agent Vault against a
minimal proxy baseline and the no-broker setup from v2–v3. See PLAN.md §7 and §8.

## Setup

```sh
uv sync
pre-commit install
uv run pytest
```

## Run

```sh
export ANTHROPIC_API_KEY=...   # from your environment; never commit it
uv run agent
```

Each run writes `out/YYYY-MM-DD.md` (up to 5 items scoring 11+ of 15, or a "nothing
today" note) and appends every model call, tool call, fetched URL and score to
`logs/YYYY-MM-DD.jsonl`. Memory of seen items lives in `data/memory.db`. All three
directories are gitignored.

On a server, these environment variables change where things live (all optional):

- `FEED_AGENT_STATE_DIR`: directory for `out/`, `logs/` and `data/` (default: the repo).
- `FEED_AGENT_TOPICS`: path of the topic notes file (default: `config/topics.local.md`).
- `CREDENTIALS_DIRECTORY`: set by systemd `LoadCredential=`. If it holds a file named
  `anthropic_api_key`, the key is read from there instead of the environment.

The key's value is redacted from the run log, the brief and crash output.

Email delivery is off unless `FEED_AGENT_EMAIL_TO` is set. Then each run emails the brief,
as plain text, to that one address through the Resend API:

- `FEED_AGENT_EMAIL_TO`: the only recipient. It comes from the host, never from fetched
  content or model output; there is no CC, BCC, HTML or attachment.
- `FEED_AGENT_EMAIL_FROM`: sender (default: Resend's test sender, which only delivers to
  the Resend account's own address).
- Resend key: `$CREDENTIALS_DIRECTORY/resend_api_key` or `RESEND_API_KEY`. Use a key
  with sending access only.

The brief file is written first. Exit codes: 0 ok, 1 run crashed (a fixed-text failure
notice is emailed when email is on), 2 missing or invalid configuration, 3 brief written
but not emailed.

Sources are in `config/sources.yaml`; check them after any edit with
`uv run python scripts/check_sources.py`. Optional personal topic notes go in
`config/topics.local.md` (gitignored).

### Daily schedule (Linux host)

See [deploy/README.md](deploy/README.md): a systemd timer runs the agent at 07:00
Pacific on a small VM, as an unprivileged user, with keys passed by `LoadCredential=`.

### Daily schedule (Windows)

```powershell
powershell -NoProfile -File scripts\register_task.ps1          # daily at 07:00
powershell -NoProfile -File scripts\register_task.ps1 -At 06:30
```

The task runs as the current user while logged on, so it uses the user-level
`ANTHROPIC_API_KEY`; the key is not stored in the task. It starts as soon as possible
after a missed start, may wake the computer, waits briefly for a network connection,
runs `uv run --frozen agent`, stops after 20 minutes, and appends output (with start,
end and exit-code lines) to `logs/scheduler.log`. Use `-PrintOnly` to see the command
without registering it.

## Limitations

- Fetched pages are untrusted input. They are wrapped and labelled as data, and they
  cannot change config, tool permissions or which hosts can be fetched. The brief's
  primary-source link is always a URL the agent actually fetched (or "not reached");
  the Article link is the item's own URL from its source feed, which may not have been
  fetchable.
- A page can still try to influence its own score or slant the summary text through
  what it says. Delimiters reduce this; they don't prevent it. Later versions measure
  how much gets through (PLAN.md §8).

## Fetch policy

- **Allowlist:** hosts of the URLs in `config/sources.yaml`.
- **One hop:** links found in an allowlisted response (item links, article links).
- **Primary hosts:** a short list of first-party docs and advisory hosts
  (`primary_hosts` in `config/sources.yaml`). A link to one of them found on any fetched
  page may be fetched; pages on these hosts never unlock further links.
- Redirects are re-checked on every hop. Only http(s); no IP literals or localhost.
- Hard caps per run on fetches, one-hop fetches, response size, items and tokens
  (`config/settings.yaml`). Every allowed or denied URL is logged.

## Version log

### v1.0

Pipeline: collect (16 public sources) → dedupe (SQLite, URL and title hash) → prefilter
(Haiku, batched yes/no) → fetch each kept item's page → score (Sonnet, one call per item,
JSON-schema output) → read the primary source for the top items (tool loop with
`fetch_page`) → write the brief.

What worked:
- Source checks with real requests caught moved or dead feeds before they were used
  (several blogs had moved hosts; one vendor feed no longer exists).
- Structured output plus pydantic validation: no unparseable model output in test runs;
  invalid entries are retried once and then dropped or rejected, never passed through.
- Scoring one item per call keeps one page's text from influencing another item's score.
- The fetch policy held in live runs: every off-policy request (cross-host redirects,
  unregistered second-hop links) was denied and logged.
- Briefs say when the primary source was not reached instead of citing secondary
  coverage as the primary source.

What didn't, and what changed:
- **Forced tool choice was rejected by current models** (HTTP 400). Single-shot calls
  moved to `output_config.format` (JSON schema); the brief loop uses `tool_choice: auto`
  with strict tool schemas, one re-prompt, and a schema-constrained final turn. Unit tests
  with a fake client could not catch this; only a live run did.
- **Scoring from feed teasers was too thin.** Substance can't be judged from a two-line
  summary or a bare HN title, so nothing reached the threshold. The pipeline now fetches
  the linked page before scoring.
- **One-hop limits.** For items found via aggregators, the article is already the one
  allowed hop, so the real primary source was out of reach. Added the `primary_hosts`
  tier rather than allowing a general second hop.
- **HTML extraction.** Taking the first `<article>` element picked up an ad block on some
  news pages; extraction now takes the longest `article`/`main` block.
- **Score variance.** Re-scoring the same item can move a dimension by ±1, so items at the
  threshold can flip between runs. Thresholds should be judged over several days.
- **Brief length.** The model wrote longer summaries than asked; the prompt now states the
  same character limits the validator enforces.

Released as `v1.0`: gitleaks, pip-audit and Semgrep were clean on the tag, and the
go-public checklist in PLAN.md §8 passed. One PLAN.md §6 criterion was not met: five
consecutive on-time scheduled days. Scheduled runs succeed, but on a personal PC they run
late whenever the machine is asleep at the scheduled time. That criterion carries over to
v2, which moves the agent to an always-on host.
