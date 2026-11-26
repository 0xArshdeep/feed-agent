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
