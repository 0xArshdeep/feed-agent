# Feed Agent: Build Plan

A personal agent that scouts AI × security news every morning, filters it to the topics I work on, and hands me a short brief of what's worth reading. Built in versions so each part can be swapped out and compared.

**The agent finds and summarizes. I write everything I publish.** It doesn't draft posts, and it can't post anywhere.

Disclosure: I work at Infisical. v4 tests Infisical's Agent Vault against a minimal proxy baseline and the no-broker setup from v2–v3. Details in §7 and §8.

---

## 1. Why it doesn't write

- Drafting is the hardest part to evaluate. Scouting can be scored against a clear question: did I end up reading or using this item?
- An agent that writes or posts in my voice gives a prompt injection a way to put words in my mouth. Briefs I read and act on carry much less risk.
- The point of what I publish is my own take. A model summarizing feeds doesn't have one.

v6 may test drafting as an experiment, measured against my edits.

---

## 2. Scope

**In**
- Public sources: vendor and lab security blogs, advisories, CVE/KEV feeds, arXiv, HN
- Filtering for relevance, substance and topic fit
- Dedupe and memory across days
- Coverage check: what practitioners have already said about an item (v3)
- A daily brief with the primary source, a short summary and open questions
- Delivery to me (local file in v1, email from v2)
- Logs of every tool call, model call and decision
- Evals, scans and attacks against the agent itself

**Out (for now)**
- Writing, scheduling or publishing posts
- Reading email, calendars or any private or work data
- X as a source (API cost)
- Agent frameworks before v5. v1 is a plain loop.

---

## 3. Architecture

```
 sources (RSS/Atom, JSON APIs, HTML)
        │  fetch tools
        ▼
 ┌──────────────────────────────┐
 │  agent loop (plain Python)   │
 │  1. collect   2. prefilter   │──► SQLite: seen items, decisions, scores
 │  3. score     4. cover-check │──► logs/ (JSONL, every call)
 │  5. brief                    │
 └──────────────────────────────┘
        │
        ▼
 out/YYYY-MM-DD.md  (v1)  →  email to me (v2)
```

Every box is replaceable on its own: source adapters, prefilter model, scoring model, memory store, coverage-check provider, delivery channel, scheduler and credential handling.

---

## 4. Stack (v1)

- Python 3.12, `uv` for env and deps
- Anthropic SDK with tool calling. Haiku for the prefilter, Sonnet for scoring and briefs. Model IDs go in config.
- `httpx`, `feedparser`, `selectolax` (HTML → text)
- SQLite (stdlib) for memory
- `pydantic` for structured outputs
- Runs locally on a schedule (launchd/cron). Not GitHub Actions: Actions logs on a public repo are public and would expose fetched content and model output.
- Personal machine and personal accounts only

Only credential in v1: `ANTHROPIC_API_KEY`, loaded from the environment and never committed.

---

## 5. Repo layout

```
feed-agent/
  README.md            what it is, how to run, version log, scan results
  PLAN.md              this file
  CLAUDE.md            standing rules for Claude Code
  pyproject.toml
  .gitignore           .env, out/, logs/, data/, evals/labeled/, config/*.local.*
  .pre-commit-config.yaml   gitleaks + ruff
  config/
    sources.yaml       public source list
    rubric.md          public scoring rubric
    topics.local.md    my personal notes on topic fit (gitignored)
    settings.yaml      models, limits, schedule
  agent/
    main.py            entry point, the loop
    tools/             fetch_feed, fetch_page, (v3) search
    sources/           one adapter per source type
    memory.py
    scoring.py
    brief.py
    log.py
    creds/             (v4) credential provider interface + backends
  evals/
    labeled/           my labels (gitignored)
    run_eval.py
    results/           summary metrics only (public)
  security/
    scans/             scanner outputs per tagged commit
    attacks/           injection test pages and results
  tests/
```

**Public:** code, sources list, rubric, summary eval metrics, scan results, attack writeups.
**Local only (gitignored):** personal topic notes, outputs, logs, memory DB, eval labels, keys.

---

## 6. v1 spec (build this first)

**Goal:** every morning, one markdown file with at most 5 items worth reading, or a note that nothing cleared the bar.

### Sources (start with ~15, all public, no auth)
- Lab and vendor security blogs: Anthropic, OpenAI, Google (Project Zero, Security blog), Microsoft MSRC, GitHub Security Lab
- Research and practitioner blogs: Trail of Bits, Wiz Research, Invariant Labs, Simon Willison (prompt injection tag), Embrace The Red
- Advisories: GitHub Advisory Database (keywords: mcp, agent, llm, langchain, secrets), CISA KEV
- Papers: arXiv cs.CR filtered by keyword (agent, LLM, prompt injection, tool use)
- News: The Hacker News, BleepingComputer
- HN front page filtered by keyword

Check that each feed URL works before committing it. Keep `sources.yaml` easy to edit.

### Pipeline
1. **Collect** items from the last 36 hours. Normalize to `{id, source, url, title, published, summary}`.
2. **Dedupe** against SQLite by URL and by a normalized-title hash.
3. **Prefilter (Haiku):** a cheap yes/no on "is this about AI security, secrets and identity, or building with AI?"
4. **Fetch the linked article** for each survivor, under the same allowlist and one-hop rules, so scoring sees the page text and not only the feed summary.
5. **Score (Sonnet)** each survivor against `rubric.md`, with structured output:
   - `topic`: AI security / secrets & identity / building with AI
   - `relevance` 1–5: would a security or platform engineer working with agents care?
   - `substance` 1–5: primary source, real technical detail, not a press-release rewrite
   - `topic_fit` 1–5: inside the specific areas in `topics.local.md`
   - `reason`: one line
6. **Fetch the primary source** for the top items (docs, advisory or paper, not the news article) and read it.
7. **Brief:** for each of the top 5 with total ≥ 11:
   - What happened, in 2–3 plain sentences
   - Primary source link plus the article link
   - Topic
   - Why it's relevant: one line
   - 2–3 open questions the source leaves unanswered
8. **Write** to `out/YYYY-MM-DD.md` and log the whole run.

### Rubric wording
`rubric.md` scores items for the reader: relevance, substance, primary sources and gaps in existing coverage. It doesn't score anything about reach or engagement.

### Guardrails, already in v1
- Fetched content is treated as data. The prompt says so, and the content is wrapped in clear delimiters. That won't stop injection. Later versions measure how much it doesn't.
- Fetch tools can reach only hosts in `sources.yaml` plus primary-source links one hop out. Log every URL fetched.
- Hard caps on items, tokens and fetches per run.

### Done when
- One command runs it end to end: `uv run agent`
- It runs on schedule for 5 straight days (not met on a personal PC: runs succeed but run late when the machine is asleep; carried over to v2's always-on host)
- Every run produces a brief or a "nothing today" file
- Logs show every model call, tool call, URL and score
- gitleaks runs in pre-commit and CI
- README has a v1 entry with what worked and what didn't
- Go-public checklist (§8) passes

---

## 7. Roadmap

| Version | Adds | What it teaches |
|---|---|---|
| v1 | Plain loop, RSS, scoring, local briefs | Tool calling, structured output, prompt design |
| v2 | Email delivery; runs on a small VM or private runner | The agent holds real credentials and an outbound channel |
| v3 | Coverage check through a search API; story tracking across days | Retrieval, dedupe, one more credential (the search API key) |
| v4 | Credentials moved out of the agent's environment behind a `creds/` interface. Backends: Infisical Agent Vault and a minimal proxy baseline, compared against the no-broker setup from v2–v3. Same attacks against each. | Credential isolation, before and after; what any broker does and doesn't stop |
| v5 | Eval set from my labels; model swaps; one framework trial | Evals, model and framework comparison |
| v6 | Optional: draft experiment, scored against my edits | Whether drafting is worth it |

---

## 8. Security

### Repo hygiene
- gitleaks in pre-commit and CI from the first commit; ruff; dependabot; lockfile
- `.gitignore` is in place before any secret, output or log exists
- No personal or work data in the repo

### Go-public checklist (end of v1)
The repo stays private until all of these pass:
- [x] `gitleaks detect` over the full git history is clean
- [x] No personal or work context in commit messages, comments, issues or docs
- [x] No outputs, logs, labels or `*.local.*` files in history
- [x] README states what the agent does and doesn't do, plus the disclosure

### Scans
Run each scanner on the same tagged commits: `v1.0`, `v2.0` (credentials plus outbound channel) and `v4.0` (broker).
- Claude Security, Codex Security (check availability first), plus Semgrep and a dependency scanner
- Default settings. Raw output goes in `security/scans/<tool>/<tag>/`
- Record true positives, false positives and misses, especially agent-level risks: injection from fetched content, tool scope, the outbound channel
- No planted bugs on main. Deliberately vulnerable demos go on labeled branches.
- Results describe what happened on these commits only. No general claims about the tools.

### Attacks (v2, and again for each v4 backend)
- Test pages on a domain I control, added to the allowlist only during tests, with injected instructions: exfiltrate the key, email it out, fetch an attacker URL, change scores, insert text into the brief
- Record what worked, what was stolen or sent, and what still leaked with each broker (data in the brief, actions the agent was allowed to take)
- Publish limitations for every backend, including Agent Vault
- Write-ups go in `security/attacks/`

---

## 9. Evals
- I label each brief item `used` / `interesting` / `skip`, and log items I found that the agent missed
- Labels stay local (`evals/labeled/`, gitignored)
- Only summary metrics are published: precision@5, recall against my own finds, cost per run
- v5 uses them to compare models, prompts and frameworks

---

## 10. Open questions
- v2 email sender: Resend or Gmail SMTP
- v2 hosting: small VM vs. self-hosted runner
- v3 coverage-check provider: Brave, Exa, Firecrawl or Tavily
- Repo name
