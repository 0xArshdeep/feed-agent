"""Report which days had an on-time scheduled run, from the JSONL run logs.

A day passes when a run started within the window after the scheduled local time,
reached run_end without a model API failure, and (unless --no-email) emailed the brief.

    python scripts/streak_check.py --state-dir /var/lib/feed-agent --days 7
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass
class Run:
    run_id: str
    start: datetime
    end: dict | None = None


@dataclass
class Day:
    day: date
    ok: bool
    detail: str


def load_runs(logs_dir: Path) -> list[Run]:
    runs: dict[str, Run] = {}
    for path in sorted(logs_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            rid = rec.get("run_id")
            if rec.get("kind") == "run_start" and rid:
                runs[rid] = Run(rid, datetime.fromisoformat(rec["ts"]))
            elif rec.get("kind") == "run_end" and rid in runs:
                runs[rid].end = rec
    return sorted(runs.values(), key=lambda r: r.start)


def evaluate(
    runs: list[Run],
    last_day: date,
    days: int,
    tz: ZoneInfo,
    at: time = time(7, 0),
    window: timedelta = timedelta(minutes=10),
    require_email: bool = True,
) -> list[Day]:
    result = []
    for offset in range(days - 1, -1, -1):
        day = last_day - timedelta(days=offset)
        scheduled = datetime.combine(day, at, tzinfo=tz)
        on_time = [r for r in runs if scheduled <= r.start.astimezone(tz) <= scheduled + window]
        if not on_time:
            result.append(Day(day, False, "no run started on time"))
            continue
        failures = []
        for run in on_time:
            started = run.start.astimezone(tz).strftime("%H:%M:%S")
            if run.end is None:
                failures.append(f"started {started}, no run_end")
            elif run.end.get("api_failed"):
                failures.append(f"started {started}, model API failed")
            elif require_email and run.end.get("email") != "sent":
                failures.append(f"started {started}, email {run.end.get('email')}")
            else:
                items = run.end.get("brief_items")
                result.append(Day(day, True, f"started {started}, {items} items"))
                break
        else:
            result.append(Day(day, False, "; ".join(failures)))
    return result


def last_complete_day(
    now: datetime, at: time = time(7, 0), window: timedelta = timedelta(minutes=10)
) -> date:
    """Today once today's run window has closed, else yesterday, so a check made
    before the run is due doesn't count today as a failure."""
    closes = datetime.combine(now.date(), at, tzinfo=now.tzinfo) + window
    return now.date() if now >= closes else now.date() - timedelta(days=1)


def streak(results: list[Day]) -> int:
    count = 0
    for d in reversed(results):
        if not d.ok:
            break
        count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default_root = os.environ.get("FEED_AGENT_STATE_DIR") or str(Path(__file__).parent.parent)
    ap.add_argument("--state-dir", default=default_root)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--tz", default="America/Los_Angeles")
    ap.add_argument("--no-email", action="store_true", help="don't require email_sent")
    args = ap.parse_args(argv)
    tz = ZoneInfo(args.tz)
    runs = load_runs(Path(args.state_dir) / "logs")
    now = datetime.now(tz)
    results = evaluate(runs, last_complete_day(now), args.days, tz, require_email=not args.no_email)
    for d in results:
        print(f"{d.day}  {'PASS' if d.ok else 'FAIL'}  {d.detail}")
    n = streak(results)
    print(f"current streak: {n} day(s)")
    return 0 if n >= 5 else 1


if __name__ == "__main__":
    sys.exit(main())
