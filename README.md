# feed-agent

A personal agent that scouts public AI security sources, filters them to a few topics,
and writes a short daily brief of items worth reading.

**What it does:** collects items from public feeds, scores them against a public rubric,
reads the primary source for the top items, and writes a local markdown brief.

**What it doesn't do:** it doesn't draft, schedule or publish posts, and it can't post
anywhere. It doesn't read email, calendars or any private data.

Status: v1 in progress. See [PLAN.md](PLAN.md) for the design and roadmap.

Disclosure: the author works at Infisical. v4 tests Infisical's Agent Vault alongside a
minimal proxy baseline. See PLAN.md §7 and §8.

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

Sources are in `config/sources.yaml`; check them after any edit with
`uv run python scripts/check_sources.py`. Optional personal topic notes go in
`config/topics.local.md` (gitignored).
