"""SQLite memory: items already seen, per-stage decisions and scores, across runs."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from agent.models import Item, Score

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id          TEXT PRIMARY KEY,
    url_norm    TEXT NOT NULL UNIQUE,
    title_hash  TEXT,
    source      TEXT NOT NULL,
    url         TEXT NOT NULL,
    title       TEXT NOT NULL,
    published   TEXT,
    first_seen  TEXT NOT NULL,
    run_id      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS items_title_hash ON items(title_hash);

CREATE TABLE IF NOT EXISTS decisions (
    item_id   TEXT NOT NULL,
    run_id    TEXT NOT NULL,
    stage     TEXT NOT NULL,
    decision  TEXT NOT NULL,
    reason    TEXT,
    ts        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS decisions_item ON decisions(item_id);

CREATE TABLE IF NOT EXISTS scores (
    item_id    TEXT NOT NULL,
    run_id     TEXT NOT NULL,
    model      TEXT NOT NULL,
    topic      TEXT NOT NULL,
    relevance  INTEGER NOT NULL,
    substance  INTEGER NOT NULL,
    topic_fit  INTEGER NOT NULL,
    total      INTEGER NOT NULL,
    reason     TEXT NOT NULL,
    ts         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scores_item ON scores(item_id);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Memory:
    def __init__(self, path: Path | str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def is_seen(self, item: Item) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM items WHERE url_norm = ? OR (? IS NOT NULL AND title_hash = ?) LIMIT 1",
            (item.url_norm, item.title_hash, item.title_hash),
        ).fetchone()
        return row is not None

    def has_source(self, source_id: str) -> bool:
        """True once any item from this source has been recorded."""
        row = self.conn.execute(
            "SELECT 1 FROM items WHERE source = ? LIMIT 1", (source_id,)
        ).fetchone()
        return row is not None

    def filter_new(self, items: Iterable[Item]) -> list[Item]:
        """Drop items seen in earlier runs and duplicates within this batch,
        matching by normalized URL or normalized-title hash. Keeps first occurrence."""
        new: list[Item] = []
        batch_urls: set[str] = set()
        batch_titles: set[str] = set()
        for item in items:
            if item.url_norm in batch_urls or (item.title_hash and item.title_hash in batch_titles):
                continue
            if self.is_seen(item):
                continue
            batch_urls.add(item.url_norm)
            if item.title_hash:
                batch_titles.add(item.title_hash)
            new.append(item)
        return new

    def mark_seen(self, items: Iterable[Item], run_id: str) -> None:
        now = _now()
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO items "
                "(id, url_norm, title_hash, source, url, title, published, first_seen, run_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        i.id,
                        i.url_norm,
                        i.title_hash,
                        i.source,
                        i.url,
                        i.title,
                        i.published.isoformat() if i.published else None,
                        now,
                        run_id,
                    )
                    for i in items
                ],
            )

    def record_decision(
        self, item: Item, run_id: str, stage: str, decision: str, reason: str | None = None
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO decisions (item_id, run_id, stage, decision, reason, ts) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (item.id, run_id, stage, decision, reason, _now()),
            )

    def record_score(self, item: Item, run_id: str, model: str, score: Score) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO scores (item_id, run_id, model, topic, relevance, substance, "
                "topic_fit, total, reason, ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item.id,
                    run_id,
                    model,
                    score.topic,
                    score.relevance,
                    score.substance,
                    score.topic_fit,
                    score.total,
                    score.reason,
                    _now(),
                ),
            )
