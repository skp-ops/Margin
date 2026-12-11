"""SQLite connection lifecycle and schema initialization."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from workbench.learner.state_helpers import LearningStateError


class _DbMixin:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "workbench.db"
        self._lock = threading.RLock()
        self._initialized = False

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._database() as connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.executescript(
                    """
                CREATE TABLE IF NOT EXISTS article_progress (
                    article_uid TEXT PRIMARY KEY,
                    reading_percent REAL NOT NULL DEFAULT 0,
                    active_paragraph INTEGER NOT NULL DEFAULT 0,
                    practice_done INTEGER NOT NULL DEFAULT 0,
                    practice_total INTEGER NOT NULL DEFAULT 0,
                    vocab_mastered INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    last_studied_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS attempt_events (
                    event_id TEXT PRIMARY KEY,
                    article_uid TEXT NOT NULL,
                    exercise_id TEXT NOT NULL,
                    exercise_type TEXT NOT NULL,
                    correct INTEGER NOT NULL,
                    prompt TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    source TEXT NOT NULL,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS attempt_events_article_time
                    ON attempt_events(article_uid, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS attempt_events_local_date
                    ON attempt_events(local_date);

                CREATE TABLE IF NOT EXISTS activity_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    article_uid TEXT,
                    payload_json TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS activity_events_article_time
                    ON activity_events(article_uid, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS activity_events_local_date
                    ON activity_events(local_date);

                CREATE TABLE IF NOT EXISTS state_sync_receipts (
                    op_id TEXT PRIMARY KEY,
                    received_at TEXT NOT NULL,
                    result_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vocabulary_state (
                    term_key TEXT PRIMARY KEY,
                    term TEXT NOT NULL,
                    mastered INTEGER NOT NULL DEFAULT 1,
                    article_uid TEXT,
                    updated_at TEXT NOT NULL
                );
                    """
                )
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(attempt_events)"
                    ).fetchall()
                }
                if "elapsed_ms" not in columns:
                    connection.execute(
                        "ALTER TABLE attempt_events "
                        "ADD COLUMN elapsed_ms INTEGER NOT NULL DEFAULT 0"
                    )
                connection.execute("PRAGMA user_version = 2")
        except sqlite3.Error as exc:
            raise LearningStateError(
                "学习状态数据库无法初始化，请稍后从数据体检中心检查。",
                500,
            ) from exc
        self._initialized = True



    def _connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection



    @contextmanager
    def _database(self):
        connection = self._connection()
        try:
            with connection:
                yield connection
        finally:
            connection.close()



