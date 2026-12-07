"""On-time streak evaluation from run logs."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

SPEC = importlib.util.spec_from_file_location(
    "streak_check", Path(__file__).parent.parent / "scripts" / "streak_check.py"
)
streak_check = importlib.util.module_from_spec(SPEC)
sys.modules["streak_check"] = streak_check  # dataclasses need the module registered
SPEC.loader.exec_module(streak_check)

TZ = ZoneInfo("America/Los_Angeles")


def write_log(logs: Path, runs: list[tuple[str, str, dict | None]]) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    lines = []
    for rid, ts, end in runs:
        lines.append(json.dumps({"ts": ts, "run_id": rid, "kind": "run_start"}))
        if end is not None:
            lines.append(json.dumps({"ts": ts, "run_id": rid, "kind": "run_end", **end}))
    (logs / "2026-12-06.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_days_pass_and_fail_for_the_right_reasons(tmp_path):
    ok = {"email": "sent", "api_failed": False, "brief_items": 3}
    write_log(
        tmp_path,
        [
            ("a", "2026-12-02T15:00:30+00:00", ok),  # 07:00:30 PST, pass
            ("b", "2026-12-03T15:25:00+00:00", ok),  # 07:25, late
            ("c", "2026-12-04T15:01:00+00:00", {**ok, "email": "failed"}),
            ("d", "2026-12-05T15:00:05+00:00", None),  # no run_end
            ("e", "2026-12-06T15:02:00+00:00", ok),
            ("f", "2026-12-07T15:00:10+00:00", {**ok, "api_failed": True}),
        ],
    )
    runs = streak_check.load_runs(tmp_path)
    results = streak_check.evaluate(runs, date(2026, 12, 7), 7, TZ)
    assert [r.ok for r in results] == [False, True, False, False, False, True, False]
    assert "no run started on time" in results[0].detail
    assert "email failed" in results[3].detail
    assert "no run_end" in results[4].detail
    assert "model API failed" in results[6].detail
    assert streak_check.streak(results) == 0
    assert streak_check.streak(results[:6]) == 1


def test_five_day_streak_and_dst_aware_schedule(tmp_path):
    ok = {"email": "sent", "brief_items": 1}
    # Nov 1 2026 is the DST change: 07:00 is 14:00 UTC before it, 15:00 UTC after.
    write_log(
        tmp_path,
        [
            ("a", "2026-10-29T14:00:20+00:00", ok),
            ("b", "2026-10-30T14:00:20+00:00", ok),
            ("c", "2026-10-31T14:00:20+00:00", ok),
            ("d", "2026-11-01T15:00:20+00:00", ok),
            ("e", "2026-11-02T15:00:20+00:00", ok),
        ],
    )
    results = streak_check.evaluate(streak_check.load_runs(tmp_path), date(2026, 11, 2), 5, TZ)
    assert all(r.ok for r in results) and streak_check.streak(results) == 5
    assert streak_check.main(["--state-dir", str(tmp_path.parent), "--days", "1"]) == 1


def test_retry_within_window_passes_the_day(tmp_path):
    write_log(
        tmp_path,
        [
            ("a", "2026-12-08T15:00:05+00:00", {"email": "failed"}),
            ("b", "2026-12-08T15:05:00+00:00", {"email": "sent", "brief_items": 2}),
        ],
    )
    (day,) = streak_check.evaluate(streak_check.load_runs(tmp_path), date(2026, 12, 8), 1, TZ)
    assert day.ok and "07:05:00" in day.detail


def test_check_before_run_window_ends_at_yesterday():
    from datetime import datetime

    assert streak_check.last_complete_day(datetime(2026, 12, 8, 6, 0, tzinfo=TZ)) == date(
        2026, 12, 7
    )
    assert streak_check.last_complete_day(datetime(2026, 12, 8, 7, 5, tzinfo=TZ)) == date(
        2026, 12, 7
    )
    assert streak_check.last_complete_day(datetime(2026, 12, 8, 7, 10, tzinfo=TZ)) == date(
        2026, 12, 8
    )
