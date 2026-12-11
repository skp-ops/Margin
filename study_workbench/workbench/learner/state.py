"""SQLite-backed learning state for the local study workbench.

The browser may keep a cache for offline use, but this store is the durable
source of truth for article progress, practice attempts, activity events, and
vocabulary mastery. Every append-only operation has an idempotency key so
retrying a failed request cannot inflate learning statistics.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_:-]{0,63}$")
_TERM_WHITESPACE_RE = re.compile(r"\s+")


class LearningStateError(Exception):
    """A user-facing validation or persistence error with an HTTP status."""

    def __init__(
        self,
        message: str,
        status: int = 400,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.details = details or {}


def _now_utc() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _clean_identifier(value: Any, label: str, *, max_length: int = 160) -> str:
    text = str(value or "").strip()
    if not text:
        raise LearningStateError(f"缺少{label}。", 400)
    if len(text) > max_length or not _IDENTIFIER_RE.fullmatch(text):
        raise LearningStateError(
            f"{label}只能包含字母、数字、点、冒号、下划线和连字符，最多 {max_length} 个字符。",
            400,
        )
    return text


def _clean_text(value: Any, *, limit: int = 2000) -> str:
    return _TERM_WHITESPACE_RE.sub(" ", str(value or "")).strip()[:limit]


def _clean_exercise_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise LearningStateError("缺少 exercise_id。", 400)
    if len(text) > 256 or any(ord(char) < 32 for char in text):
        raise LearningStateError(
            "exercise_id 最多 256 个字符，且不能包含控制字符。",
            400,
        )
    return text


def _normalize_term(value: Any) -> str:
    return _clean_text(value, limit=240).casefold()


def _normalize_timestamp(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return _now_utc()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LearningStateError("时间必须是有效的 ISO 8601 时间。", 400) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (
        parsed.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _normalize_timezone(value: Any) -> str:
    name = str(value or "UTC").strip()[:80]
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise LearningStateError("timezone 必须是有效的 IANA 时区名称。", 400) from exc
    return name


def _local_date(occurred_at: str, timezone_name: Any) -> str:
    name = _normalize_timezone(timezone_name)
    moment = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
    return moment.astimezone(ZoneInfo(name)).date().isoformat()


def _valid_local_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise LearningStateError("local_date 必须是 YYYY-MM-DD。", 400) from exc
    return text if len(text) == 10 else ""


def _number(
    value: Any,
    *,
    minimum: float = 0,
    maximum: float | None = None,
    integer: bool = False,
) -> int | float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise LearningStateError("学习进度字段必须是数字。", 400) from exc
    parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return int(parsed) if integer else round(parsed, 2)


class LearningStateStore:
    """Thread-safe access to ``data/learning/workbench.db``."""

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
                    source TEXT NOT NULL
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
                connection.execute("PRAGMA user_version = 1")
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

    @staticmethod
    def _progress_payload(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "article_uid": row["article_uid"],
            "reading_percent": round(float(row["reading_percent"]), 2),
            "active_paragraph": int(row["active_paragraph"]),
            "practice_done": int(row["practice_done"]),
            "practice_total": int(row["practice_total"]),
            "vocab_mastered": int(row["vocab_mastered"]),
            "revision": int(row["revision"]),
            "updated_at": row["updated_at"],
            "last_studied_at": row["last_studied_at"],
        }

    @staticmethod
    def _receipt(connection: sqlite3.Connection, op_id: str) -> dict[str, Any] | None:
        row = connection.execute(
            "SELECT result_json FROM state_sync_receipts WHERE op_id = ?",
            (op_id,),
        ).fetchone()
        if not row:
            return None
        try:
            stored = json.loads(row["result_json"])
        except (TypeError, json.JSONDecodeError):
            return None
        return stored if isinstance(stored, dict) else None

    @staticmethod
    def _save_receipt(
        connection: sqlite3.Connection,
        op_id: str,
        event_type: str,
        result: dict[str, Any],
    ) -> None:
        connection.execute(
            """
            INSERT INTO state_sync_receipts(op_id, received_at, result_json)
            VALUES (?, ?, ?)
            """,
            (
                op_id,
                _now_utc(),
                json.dumps(
                    {"type": event_type, "result": result},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            ),
        )

    def _patch_article_conn(
        self,
        connection: sqlite3.Connection,
        article_uid: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        uid = _clean_identifier(article_uid, "article_uid")
        current = connection.execute(
            "SELECT * FROM article_progress WHERE article_uid = ?",
            (uid,),
        ).fetchone()
        current_revision = int(current["revision"]) if current else 0
        if payload.get("client_revision") is not None:
            try:
                client_revision = int(payload["client_revision"])
            except (TypeError, ValueError) as exc:
                raise LearningStateError("client_revision 必须是整数。", 400) from exc
            if client_revision != current_revision:
                raise LearningStateError(
                    "学习进度已在其他窗口更新，请先合并最新进度。",
                    409,
                    {
                        "reason": "revision_conflict",
                        "current": self._progress_payload(current),
                    },
                )

        reading = (
            _number(payload["reading_percent"], maximum=100)
            if "reading_percent" in payload
            else float(current["reading_percent"]) if current else 0.0
        )
        active_paragraph = (
            _number(payload["active_paragraph"], maximum=100000, integer=True)
            if "active_paragraph" in payload
            else int(current["active_paragraph"]) if current else 0
        )
        practice_done = (
            _number(payload["practice_done"], maximum=100000, integer=True)
            if "practice_done" in payload
            else int(current["practice_done"]) if current else 0
        )
        practice_total = (
            _number(payload["practice_total"], maximum=100000, integer=True)
            if "practice_total" in payload
            else int(current["practice_total"]) if current else 0
        )
        vocab_mastered = (
            _number(payload["vocab_mastered"], maximum=100000, integer=True)
            if "vocab_mastered" in payload
            else int(current["vocab_mastered"]) if current else 0
        )
        occurred_at = _normalize_timestamp(payload.get("occurred_at"))
        last_studied_at = (
            _normalize_timestamp(payload.get("last_studied_at"))
            if payload.get("last_studied_at")
            else str(current["last_studied_at"]) if current else occurred_at
        )
        revision = current_revision + 1
        if current:
            connection.execute(
                """
                UPDATE article_progress
                SET reading_percent = ?, active_paragraph = ?,
                    practice_done = ?, practice_total = ?, vocab_mastered = ?,
                    revision = ?, updated_at = ?, last_studied_at = ?
                WHERE article_uid = ?
                """,
                (
                    reading,
                    active_paragraph,
                    practice_done,
                    practice_total,
                    vocab_mastered,
                    revision,
                    occurred_at,
                    last_studied_at,
                    uid,
                ),
            )
        else:
            connection.execute(
                """
                INSERT INTO article_progress(
                    article_uid, reading_percent, active_paragraph,
                    practice_done, practice_total, vocab_mastered,
                    revision, updated_at, last_studied_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    reading,
                    active_paragraph,
                    practice_done,
                    practice_total,
                    vocab_mastered,
                    revision,
                    occurred_at,
                    last_studied_at,
                ),
            )
        row = connection.execute(
            "SELECT * FROM article_progress WHERE article_uid = ?",
            (uid,),
        ).fetchone()
        return {"progress": self._progress_payload(row)}

    def patch_article(self, article_uid: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise LearningStateError("学习进度必须是 JSON 对象。", 400)
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    return self._patch_article_conn(connection, article_uid, payload)
            except sqlite3.Error as exc:
                raise LearningStateError("无法写入学习状态数据库。", 500) from exc

    def _touch_existing_article(
        self,
        connection: sqlite3.Connection,
        article_uid: str,
        occurred_at: str,
    ) -> None:
        connection.execute(
            """
            UPDATE article_progress
            SET last_studied_at = CASE
                    WHEN last_studied_at = '' OR last_studied_at < ? THEN ?
                    ELSE last_studied_at
                END
            WHERE article_uid = ?
            """,
            (occurred_at, occurred_at, article_uid),
        )

    def _record_attempt_conn(
        self,
        connection: sqlite3.Connection,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        event_id = _clean_identifier(
            payload.get("op_id") or payload.get("event_id") or uuid.uuid4().hex,
            "op_id",
        )
        article_uid = _clean_identifier(payload.get("article_uid"), "article_uid")
        exercise_id = _clean_exercise_id(payload.get("exercise_id"))
        exercise_type = _clean_text(payload.get("exercise_type") or "unknown", limit=64)
        if not exercise_type:
            exercise_type = "unknown"
        correct = payload.get("correct") is True
        prompt = _clean_text(payload.get("prompt"), limit=2000)
        occurred_at = _normalize_timestamp(payload.get("occurred_at"))
        timezone_name = _normalize_timezone(payload.get("timezone"))
        local_date = _valid_local_date(payload.get("local_date")) or _local_date(
            occurred_at, timezone_name
        )
        source = _clean_text(payload.get("source") or "workbench", limit=64) or "workbench"

        prior = connection.execute(
            """
            SELECT COUNT(*) AS attempts,
                   COALESCE(SUM(CASE WHEN correct = 0 THEN 1 ELSE 0 END), 0) AS wrong
            FROM attempt_events
            WHERE article_uid = ? AND exercise_id = ?
            """,
            (article_uid, exercise_id),
        ).fetchone()
        first_attempt = int(prior["attempts"] or 0) == 0
        previously_wrong = int(prior["wrong"] or 0) > 0

        existing = connection.execute(
            "SELECT * FROM attempt_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if existing:
            return {
                "event": {
                    "op_id": existing["event_id"],
                    "article_uid": existing["article_uid"],
                    "exercise_id": existing["exercise_id"],
                    "exercise_type": existing["exercise_type"],
                    "correct": bool(existing["correct"]),
                    "prompt": existing["prompt"],
                    "occurred_at": existing["occurred_at"],
                    "local_date": existing["local_date"],
                    "timezone": existing["timezone"],
                    "source": existing["source"],
                },
                "first_attempt": first_attempt,
                "previously_wrong": previously_wrong,
                "duplicate": True,
            }
        connection.execute(
            """
            INSERT INTO attempt_events(
                event_id, article_uid, exercise_id, exercise_type, correct,
                prompt, occurred_at, local_date, timezone, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                article_uid,
                exercise_id,
                exercise_type,
                1 if correct else 0,
                prompt,
                occurred_at,
                local_date,
                timezone_name,
                source,
            ),
        )
        self._touch_existing_article(connection, article_uid, occurred_at)
        return {
            "event": {
                "op_id": event_id,
                "article_uid": article_uid,
                "exercise_id": exercise_id,
                "exercise_type": exercise_type,
                "correct": correct,
                "prompt": prompt,
                "occurred_at": occurred_at,
                "local_date": local_date,
                "timezone": timezone_name,
                "source": source,
            },
            "first_attempt": first_attempt,
            "previously_wrong": previously_wrong,
            "duplicate": False,
        }

    def record_attempt(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise LearningStateError("答题事件必须是 JSON 对象。", 400)
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    return self._record_attempt_conn(connection, payload)
            except sqlite3.Error as exc:
                raise LearningStateError("无法写入答题事件。", 500) from exc

    def article_progress(self, article_uid: Any) -> dict[str, Any] | None:
        """Current progress row for one article, or ``None`` when untouched."""
        uid = _clean_identifier(article_uid, "article_uid")
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    row = connection.execute(
                        "SELECT * FROM article_progress WHERE article_uid = ?",
                        (uid,),
                    ).fetchone()
            except sqlite3.Error as exc:
                raise LearningStateError("无法读取文章学习进度。", 500) from exc
        return self._progress_payload(row)

    def attempt_summary(self, article_uid: Any) -> dict[str, int]:
        """Per-article attempt counts used for completion and ability updates.

        ``attempted`` counts distinct exercises with at least one attempt.
        First-attempt accuracy is measured on auto-graded choice exercises
        only, because other exercise types are self-reported.
        """
        uid = _clean_identifier(article_uid, "article_uid")
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    row = connection.execute(
                        """
                        SELECT COUNT(*) AS attempted,
                               COALESCE(SUM(first_type = 'choice'), 0) AS choice_attempted,
                               COALESCE(SUM(first_type = 'choice' AND first_correct = 1), 0)
                                   AS choice_first_correct
                        FROM (
                            SELECT (
                                SELECT a2.exercise_type FROM attempt_events AS a2
                                WHERE a2.article_uid = a.article_uid
                                  AND a2.exercise_id = a.exercise_id
                                ORDER BY a2.occurred_at, a2.rowid
                                LIMIT 1
                            ) AS first_type,
                            (
                                SELECT a2.correct FROM attempt_events AS a2
                                WHERE a2.article_uid = a.article_uid
                                  AND a2.exercise_id = a.exercise_id
                                ORDER BY a2.occurred_at, a2.rowid
                                LIMIT 1
                            ) AS first_correct
                            FROM attempt_events AS a
                            WHERE a.article_uid = ?
                            GROUP BY a.exercise_id
                        )
                        """,
                        (uid,),
                    ).fetchone()
            except sqlite3.Error as exc:
                raise LearningStateError("无法统计文章作答情况。", 500) from exc
        return {
            "attempted": int(row["attempted"] or 0),
            "choice_attempted": int(row["choice_attempted"] or 0),
            "choice_first_correct": int(row["choice_first_correct"] or 0),
        }

    def wrong_attempts(self, limit: int = 5_000) -> list[dict[str, Any]]:
        """Return current wrong exercises: the latest attempt for an item must be wrong."""
        bounded = max(1, min(20_000, int(limit or 5_000)))
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    rows = connection.execute(
                        """
                        SELECT older.*
                        FROM attempt_events AS older
                        WHERE older.correct = 0
                          AND NOT EXISTS (
                              SELECT 1
                              FROM attempt_events AS newer
                              WHERE newer.article_uid = older.article_uid
                                AND newer.exercise_id = older.exercise_id
                                AND (
                                    newer.occurred_at > older.occurred_at
                                    OR (
                                        newer.occurred_at = older.occurred_at
                                        AND newer.rowid > older.rowid
                                    )
                                )
                          )
                        ORDER BY older.occurred_at DESC, older.rowid DESC
                        LIMIT ?
                        """,
                        (bounded,),
                    ).fetchall()
            except sqlite3.Error as exc:
                raise LearningStateError("无法读取当前错题。", 500) from exc
        return [
            {
                "op_id": row["event_id"],
                "article_uid": row["article_uid"],
                "exercise_id": row["exercise_id"],
                "exercise_type": row["exercise_type"],
                "prompt": row["prompt"],
                "occurred_at": row["occurred_at"],
                "local_date": row["local_date"],
                "timezone": row["timezone"],
                "source": row["source"],
            }
            for row in rows
        ]

    def _record_activity_conn(
        self,
        connection: sqlite3.Connection,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        event_id = _clean_identifier(
            payload.get("op_id") or payload.get("event_id") or uuid.uuid4().hex,
            "op_id",
        )
        event_type = _clean_text(
            payload.get("event_type") or payload.get("type") or "study_activity",
            limit=64,
        )
        if not _EVENT_TYPE_RE.fullmatch(event_type):
            raise LearningStateError(
                "event_type 只能包含小写字母、数字、冒号、下划线和连字符。",
                400,
            )
        article_uid = (
            _clean_identifier(payload.get("article_uid"), "article_uid")
            if payload.get("article_uid")
            else ""
        )
        event_payload = payload.get("payload")
        if event_payload is None:
            event_payload = {
                key: value
                for key, value in payload.items()
                if key
                not in {
                    "op_id",
                    "event_id",
                    "event_type",
                    "type",
                    "article_uid",
                    "occurred_at",
                    "local_date",
                    "timezone",
                }
            }
        if not isinstance(event_payload, dict):
            raise LearningStateError("活动 payload 必须是 JSON 对象。", 400)
        encoded_payload = json.dumps(
            event_payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(encoded_payload.encode("utf-8")) > 64 * 1024:
            raise LearningStateError("单条活动数据不能超过 64 KB。", 413)
        occurred_at = _normalize_timestamp(payload.get("occurred_at"))
        timezone_name = _normalize_timezone(payload.get("timezone"))
        local_date = _valid_local_date(payload.get("local_date")) or _local_date(
            occurred_at, timezone_name
        )
        existing = connection.execute(
            "SELECT * FROM activity_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if existing:
            return {
                "event": {
                    "op_id": existing["event_id"],
                    "event_type": existing["event_type"],
                    "article_uid": existing["article_uid"] or "",
                    "payload": json.loads(existing["payload_json"]),
                    "occurred_at": existing["occurred_at"],
                    "local_date": existing["local_date"],
                    "timezone": existing["timezone"],
                    "schema_version": int(existing["schema_version"]),
                },
                "duplicate": True,
            }
        connection.execute(
            """
            INSERT INTO activity_events(
                event_id, event_type, article_uid, payload_json,
                occurred_at, local_date, timezone, schema_version
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                event_id,
                event_type,
                article_uid or None,
                encoded_payload,
                occurred_at,
                local_date,
                timezone_name,
            ),
        )
        if article_uid:
            self._touch_existing_article(connection, article_uid, occurred_at)
        return {
            "event": {
                "op_id": event_id,
                "event_type": event_type,
                "article_uid": article_uid,
                "payload": event_payload,
                "occurred_at": occurred_at,
                "local_date": local_date,
                "timezone": timezone_name,
                "schema_version": 1,
            },
            "duplicate": False,
        }

    def record_activity(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise LearningStateError("学习活动必须是 JSON 对象。", 400)
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    return self._record_activity_conn(connection, payload)
            except sqlite3.Error as exc:
                raise LearningStateError("无法写入学习活动。", 500) from exc

    def apply_operation(self, operation: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(operation, dict):
            raise LearningStateError("同步操作必须是 JSON 对象。", 400)
        op_id = _clean_identifier(operation.get("op_id"), "op_id")
        event_type = _clean_text(operation.get("type"), limit=64)
        payload = operation.get("payload")
        if not isinstance(payload, dict):
            raise LearningStateError("同步操作的 payload 必须是 JSON 对象。", 400)
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    receipt = self._receipt(connection, op_id)
                    if receipt:
                        return {
                            "op_id": op_id,
                            "type": receipt.get("type") or event_type,
                            "result": receipt.get("result") or {},
                            "duplicate": True,
                        }
                    if event_type == "article_progress":
                        result = self._patch_article_conn(
                            connection,
                            str(payload.get("article_uid") or ""),
                            payload,
                        )
                    elif event_type == "attempt":
                        result = self._record_attempt_conn(
                            connection,
                            {**payload, "op_id": op_id},
                        )
                    elif event_type == "activity":
                        result = self._record_activity_conn(
                            connection,
                            {**payload, "op_id": op_id},
                        )
                    else:
                        raise LearningStateError(
                            "同步操作类型必须是 article_progress、attempt 或 activity。",
                            400,
                        )
                    self._save_receipt(connection, op_id, event_type, result)
                    return {
                        "op_id": op_id,
                        "type": event_type,
                        "result": result,
                        "duplicate": False,
                    }
            except sqlite3.Error as exc:
                raise LearningStateError("无法提交学习状态同步。", 500) from exc

    def sync(self, operations: Any) -> dict[str, Any]:
        if not isinstance(operations, list) or not operations:
            raise LearningStateError("operations 必须是非空数组。", 400)
        if len(operations) > 100:
            raise LearningStateError("单次最多同步 100 个操作。", 413)
        results = []
        accepted = 0
        failed = 0
        for operation in operations:
            try:
                result = self.apply_operation(operation)
                results.append({"ok": True, **result})
                accepted += 1
            except LearningStateError as exc:
                failed += 1
                result = {
                    "ok": False,
                    "op_id": str(operation.get("op_id") or "") if isinstance(operation, dict) else "",
                    "type": str(operation.get("type") or "") if isinstance(operation, dict) else "",
                    "status": exc.status,
                    "error": str(exc),
                }
                if exc.details:
                    result["details"] = exc.details
                results.append(result)
        return {
            "ok": failed == 0,
            "accepted": accepted,
            "failed": failed,
            "results": results,
            "synced_at": _now_utc(),
        }

    def _merge_article_summary(
        self,
        article_uid: str,
        payload: dict[str, Any],
        *,
        occurred_at: str,
        last_studied_at: str,
    ) -> None:
        uid = _clean_identifier(article_uid, "article_uid")
        reading = _number(payload.get("reading", payload.get("reading_percent", 0)), maximum=100)
        practice = _number(
            payload.get("practice", payload.get("practice_done", 0)),
            maximum=100000,
            integer=True,
        )
        practice_total = _number(
            payload.get("practiceTotal", payload.get("practice_total", 0)),
            maximum=100000,
            integer=True,
        )
        vocab = _number(
            payload.get("vocab", payload.get("vocab_mastered", 0)),
            maximum=100000,
            integer=True,
        )
        active_paragraph = _number(
            payload.get("activeParagraph", payload.get("active_paragraph", 0)),
            maximum=100000,
            integer=True,
        )
        with self._lock:
            self._ensure_initialized()
            with self._database() as connection:
                current = connection.execute(
                    "SELECT * FROM article_progress WHERE article_uid = ?",
                    (uid,),
                ).fetchone()
                current_revision = int(current["revision"]) if current else 0
                revision = current_revision + 1
                connection.execute(
                    """
                    INSERT INTO article_progress(
                        article_uid, reading_percent, active_paragraph,
                        practice_done, practice_total, vocab_mastered,
                        revision, updated_at, last_studied_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(article_uid) DO UPDATE SET
                        reading_percent = max(article_progress.reading_percent, excluded.reading_percent),
                        active_paragraph = CASE
                            WHEN excluded.updated_at >= article_progress.updated_at
                            THEN excluded.active_paragraph
                            ELSE article_progress.active_paragraph
                        END,
                        practice_done = max(article_progress.practice_done, excluded.practice_done),
                        practice_total = max(article_progress.practice_total, excluded.practice_total),
                        vocab_mastered = max(article_progress.vocab_mastered, excluded.vocab_mastered),
                        revision = article_progress.revision + 1,
                        updated_at = CASE
                            WHEN excluded.updated_at > article_progress.updated_at
                            THEN excluded.updated_at
                            ELSE article_progress.updated_at
                        END,
                        last_studied_at = CASE
                            WHEN excluded.last_studied_at > article_progress.last_studied_at
                            THEN excluded.last_studied_at
                            ELSE article_progress.last_studied_at
                        END
                    """,
                    (
                        uid,
                        reading,
                        active_paragraph,
                        practice,
                        practice_total,
                        vocab,
                        revision,
                        occurred_at,
                        last_studied_at,
                    ),
                )

    def _upsert_mastered_terms(
        self,
        terms: Any,
        *,
        article_uid: str = "",
        occurred_at: str,
    ) -> int:
        if not isinstance(terms, list):
            return 0
        changed = 0
        with self._lock:
            self._ensure_initialized()
            with self._database() as connection:
                for raw_term in terms[:5000]:
                    term = _clean_text(raw_term, limit=240)
                    term_key = _normalize_term(term)
                    if not term_key:
                        continue
                    connection.execute(
                        """
                        INSERT INTO vocabulary_state(
                            term_key, term, mastered, article_uid, updated_at
                        )
                        VALUES (?, ?, 1, ?, ?)
                        ON CONFLICT(term_key) DO UPDATE SET
                            term = excluded.term,
                            mastered = 1,
                            article_uid = COALESCE(excluded.article_uid, vocabulary_state.article_uid),
                            updated_at = CASE
                                WHEN excluded.updated_at > vocabulary_state.updated_at
                                THEN excluded.updated_at
                                ELSE vocabulary_state.updated_at
                            END
                        """,
                        (
                            term_key,
                            term,
                            article_uid or None,
                            occurred_at,
                        ),
                    )
                    changed += 1
        return changed

    def migrate_local(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise LearningStateError("迁移数据必须是 JSON 对象。", 400)
        progress = payload.get("progress")
        if not isinstance(progress, dict):
            progress = {}
        articles = progress.get("articles")
        if not isinstance(articles, dict):
            articles = payload.get("articles") if isinstance(payload.get("articles"), dict) else {}
        mastered_terms = progress.get("mastered_terms")
        if not isinstance(mastered_terms, list):
            mastered_terms = payload.get("mastered_terms")
        timezone_name = _normalize_timezone(payload.get("timezone"))
        migrated_at = _now_utc()
        summary = {
            "articles": 0,
            "attempts_added": 0,
            "attempts_already_present": 0,
            "activity_days": 0,
            "mastered_terms": 0,
        }

        for article_uid, record in list(articles.items())[:2000]:
            if not isinstance(record, dict):
                continue
            last_studied_at = _normalize_timestamp(
                record.get("lastStudiedAt") or migrated_at
            )
            self._merge_article_summary(
                str(article_uid),
                record,
                occurred_at=_normalize_timestamp(
                    record.get("updatedAt") or last_studied_at
                ),
                last_studied_at=last_studied_at,
            )
            summary["articles"] += 1

            attempted_ids = set()
            attempts = record.get("practiceAttempts")
            for index, attempt in enumerate(
                attempts[:2000] if isinstance(attempts, list) else []
            ):
                if not isinstance(attempt, dict) or not attempt.get("id"):
                    continue
                attempted_ids.add(str(attempt["id"]))
                occurred_at = _normalize_timestamp(
                    attempt.get("at") or last_studied_at
                )
                fingerprint = hashlib.sha256(
                    json.dumps(
                        [
                            str(article_uid),
                            index,
                            str(attempt.get("id")),
                            occurred_at,
                            bool(attempt.get("correct")),
                        ],
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()[:40]
                result = self.record_attempt(
                    {
                        "op_id": f"migration-attempt-{fingerprint}",
                        "article_uid": str(article_uid),
                        "exercise_id": str(attempt.get("id")),
                        "exercise_type": attempt.get("type") or "unknown",
                        "correct": attempt.get("correct") is True,
                        "prompt": attempt.get("prompt") or "",
                        "occurred_at": occurred_at,
                        "local_date": _valid_local_date(attempt.get("localDate"))
                        or _local_date(occurred_at, timezone_name),
                        "timezone": timezone_name,
                        "source": "localStorage-migration",
                    }
                )
                key = (
                    "attempts_already_present"
                    if result.get("duplicate")
                    else "attempts_added"
                )
                summary[key] += 1

            wrong_ids = record.get("wrongExerciseIds")
            for index, exercise_id in enumerate(
                wrong_ids[:500] if isinstance(wrong_ids, list) else []
            ):
                if not exercise_id or str(exercise_id) in attempted_ids:
                    continue
                fingerprint = hashlib.sha256(
                    f"{article_uid}|wrong|{index}|{exercise_id}".encode("utf-8")
                ).hexdigest()[:40]
                result = self.record_attempt(
                    {
                        "op_id": f"migration-wrong-{fingerprint}",
                        "article_uid": str(article_uid),
                        "exercise_id": str(exercise_id),
                        "exercise_type": "legacy",
                        "correct": False,
                        "prompt": "",
                        "occurred_at": last_studied_at,
                        "local_date": _local_date(last_studied_at, timezone_name),
                        "timezone": timezone_name,
                        "source": "localStorage-migration",
                    }
                )
                key = (
                    "attempts_already_present"
                    if result.get("duplicate")
                    else "attempts_added"
                )
                summary[key] += 1

            activity_dates = record.get("activityDates")
            for date_value in (
                activity_dates[:180] if isinstance(activity_dates, list) else []
            ):
                normalized_date = _valid_local_date(date_value)
                if not normalized_date:
                    continue
                fingerprint = hashlib.sha256(
                    f"{article_uid}|day|{normalized_date}".encode("utf-8")
                ).hexdigest()[:40]
                occurred_at = f"{normalized_date}T12:00:00Z"
                result = self.record_activity(
                    {
                        "op_id": f"migration-day-{fingerprint}",
                        "event_type": "legacy_activity_day",
                        "article_uid": str(article_uid),
                        "payload": {"date": normalized_date},
                        "occurred_at": occurred_at,
                        "local_date": normalized_date,
                        "timezone": timezone_name,
                    }
                )
                if not result.get("duplicate"):
                    summary["activity_days"] += 1

        summary["mastered_terms"] = self._upsert_mastered_terms(
            mastered_terms,
            occurred_at=migrated_at,
        )
        return {
            **summary,
            "migrated_at": migrated_at,
            "source_preserved": True,
        }

    def _article_view(
        self,
        row: sqlite3.Row,
        *,
        attempts: list[dict[str, Any]],
        wrong_ids: list[str],
        activity_dates: set[str],
    ) -> dict[str, Any]:
        studied_dates = {
            attempt["local_date"]
            for attempt in attempts
            if attempt.get("local_date")
        }
        last_studied_at = str(row["last_studied_at"] or row["updated_at"])
        return {
            "reading": round(float(row["reading_percent"]), 2),
            "practice": int(row["practice_done"]),
            "practiceTotal": int(row["practice_total"]),
            "vocab": int(row["vocab_mastered"]),
            "activeParagraph": int(row["active_paragraph"]),
            "revision": int(row["revision"]),
            "updatedAt": row["updated_at"],
            "lastStudiedAt": last_studied_at,
            "activityDates": sorted(activity_dates | studied_dates)[-180:],
            "wrongExerciseIds": wrong_ids[-100:],
            "practiceAttempts": [
                {
                    "id": attempt["exercise_id"],
                    "type": attempt["exercise_type"],
                    "correct": attempt["correct"],
                    "prompt": attempt["prompt"],
                    "at": attempt["occurred_at"],
                }
                for attempt in attempts[-300:]
            ],
        }

    def bootstrap(
        self,
        article_uid: str = "",
        *,
        recent_limit: int = 30,
    ) -> dict[str, Any]:
        selected_uid = (
            _clean_identifier(article_uid, "article_uid") if article_uid else ""
        )
        limit = max(1, min(200, int(recent_limit)))
        with self._lock:
            self._ensure_initialized()
            with self._database() as connection:
                progress_rows = connection.execute(
                    "SELECT * FROM article_progress ORDER BY updated_at DESC"
                ).fetchall()
                progress_by_uid = {row["article_uid"]: row for row in progress_rows}
                attempt_rows = connection.execute(
                    """
                    SELECT * FROM attempt_events
                    ORDER BY occurred_at DESC, rowid DESC
                    LIMIT 5000
                    """
                ).fetchall()
                latest_rows = connection.execute(
                    """
                    SELECT newer.*
                    FROM attempt_events AS newer
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM attempt_events AS newer_still
                        WHERE newer_still.article_uid = newer.article_uid
                          AND newer_still.exercise_id = newer.exercise_id
                          AND (
                            newer_still.occurred_at > newer.occurred_at
                            OR (
                                newer_still.occurred_at = newer.occurred_at
                                AND newer_still.rowid > newer.rowid
                            )
                          )
                    )
                    ORDER BY newer.occurred_at DESC
                    """
                ).fetchall()
                activity_rows = connection.execute(
                    """
                    SELECT * FROM activity_events
                    ORDER BY occurred_at DESC, rowid DESC
                    LIMIT 1000
                    """
                ).fetchall()
                term_rows = connection.execute(
                    """
                    SELECT term FROM vocabulary_state
                    WHERE mastered = 1
                    ORDER BY updated_at DESC, term_key
                    """
                ).fetchall()

        attempts_by_uid: dict[str, list[dict[str, Any]]] = {}
        for row in attempt_rows:
            attempts_by_uid.setdefault(row["article_uid"], []).append(
                {
                    "exercise_id": row["exercise_id"],
                    "exercise_type": row["exercise_type"],
                    "correct": bool(row["correct"]),
                    "prompt": row["prompt"],
                    "occurred_at": row["occurred_at"],
                    "local_date": row["local_date"],
                }
            )
        wrong_by_uid: dict[str, list[str]] = {}
        for row in reversed(latest_rows):
            if not row["correct"]:
                wrong_by_uid.setdefault(row["article_uid"], []).append(
                    row["exercise_id"]
                )
        dates_by_uid: dict[str, set[str]] = {}
        for row in attempt_rows:
            dates_by_uid.setdefault(row["article_uid"], set()).add(row["local_date"])
        for row in activity_rows:
            if row["article_uid"]:
                dates_by_uid.setdefault(row["article_uid"], set()).add(row["local_date"])
        known_uids = set(progress_by_uid) | set(attempts_by_uid) | set(dates_by_uid)

        progress: dict[str, dict[str, Any]] = {}
        server_progress: list[dict[str, Any]] = []
        for uid in known_uids:
            row = progress_by_uid.get(uid)
            if row is None:
                timestamps = [
                    item["occurred_at"] for item in attempts_by_uid.get(uid, [])
                ]
                last_studied_at = max(timestamps, default="")
                timestamps_dates = sorted(dates_by_uid.get(uid, set()))
                progress[uid] = {
                    "reading": 0,
                    "practice": 0,
                    "practiceTotal": 0,
                    "vocab": 0,
                    "activeParagraph": 0,
                    "revision": 0,
                    "updatedAt": last_studied_at,
                    "lastStudiedAt": last_studied_at,
                    "activityDates": timestamps_dates[-180:],
                    "wrongExerciseIds": wrong_by_uid.get(uid, [])[-100:],
                    "practiceAttempts": [
                        {
                            "id": attempt["exercise_id"],
                            "type": attempt["exercise_type"],
                            "correct": attempt["correct"],
                            "prompt": attempt["prompt"],
                            "at": attempt["occurred_at"],
                        }
                        for attempt in attempts_by_uid.get(uid, [])[-300:]
                    ],
                }
                server_progress.append(
                    {
                        "article_uid": uid,
                        "reading_percent": 0,
                        "active_paragraph": 0,
                        "practice_done": 0,
                        "practice_total": 0,
                        "vocab_mastered": 0,
                        "revision": 0,
                        "updated_at": last_studied_at,
                        "last_studied_at": last_studied_at,
                    }
                )
            else:
                progress[uid] = self._article_view(
                    row,
                    attempts=attempts_by_uid.get(uid, []),
                    wrong_ids=wrong_by_uid.get(uid, []),
                    activity_dates=dates_by_uid.get(uid, set()),
                )
                server_progress.append(self._progress_payload(row) or {})

        recent_attempts = [
            {
                "op_id": row["event_id"],
                "article_uid": row["article_uid"],
                "exercise_id": row["exercise_id"],
                "exercise_type": row["exercise_type"],
                "correct": bool(row["correct"]),
                "prompt": row["prompt"],
                "occurred_at": row["occurred_at"],
                "local_date": row["local_date"],
                "timezone": row["timezone"],
                "source": row["source"],
            }
            for row in (
                [item for item in attempt_rows if not selected_uid or item["article_uid"] == selected_uid][
                    :limit
                ]
            )
        ]
        recent_activity = [
            {
                "op_id": row["event_id"],
                "event_type": row["event_type"],
                "article_uid": row["article_uid"] or "",
                "payload": json.loads(row["payload_json"]),
                "occurred_at": row["occurred_at"],
                "local_date": row["local_date"],
                "timezone": row["timezone"],
                "schema_version": int(row["schema_version"]),
            }
            for row in (
                [item for item in activity_rows if not selected_uid or item["article_uid"] == selected_uid][
                    :limit
                ]
            )
        ]
        return {
            "version": 1,
            "server_time": _now_utc(),
            "selected_article_uid": selected_uid,
            "progress": progress,
            "server_progress": server_progress,
            "mastered_terms": [row["term"] for row in term_rows],
            "recent_attempts": recent_attempts,
            "recent_activity": recent_activity,
        }

    def learning_payload(
        self,
        fallback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        bootstrap = self.bootstrap(recent_limit=1)
        server_progress = bootstrap["progress"]
        fallback_payload = fallback if isinstance(fallback, dict) else {}
        client_progress = (
            fallback_payload.get("articles")
            if isinstance(fallback_payload.get("articles"), dict)
            else {}
        )
        merged = {uid: dict(record) for uid, record in server_progress.items()}
        for uid, client_record in client_progress.items():
            if not isinstance(client_record, dict):
                continue
            server_record = merged.get(str(uid))
            if not server_record:
                merged[str(uid)] = dict(client_record)
                continue
            combined = dict(server_record)
            for key in ("reading", "practice", "practiceTotal", "vocab", "attempts"):
                try:
                    combined[key] = max(
                        float(combined.get(key) or 0),
                        float(client_record.get(key) or 0),
                    )
                except (TypeError, ValueError):
                    continue
            if str(client_record.get("lastStudiedAt") or "") > str(
                combined.get("lastStudiedAt") or ""
            ):
                combined["lastStudiedAt"] = client_record.get("lastStudiedAt")
                combined["activeParagraph"] = client_record.get(
                    "activeParagraph",
                    combined.get("activeParagraph", 0),
                )
            combined["activityDates"] = sorted(
                set(combined.get("activityDates") or [])
                | set(client_record.get("activityDates") or [])
            )[-180:]
            attempts: dict[tuple[str, str], dict[str, Any]] = {}
            for attempt in [
                *(
                    combined.get("practiceAttempts")
                    if isinstance(combined.get("practiceAttempts"), list)
                    else []
                ),
                *(
                    client_record.get("practiceAttempts")
                    if isinstance(client_record.get("practiceAttempts"), list)
                    else []
                ),
            ]:
                if not isinstance(attempt, dict) or not attempt.get("id"):
                    continue
                key = (str(attempt.get("id")), str(attempt.get("at") or ""))
                attempts[key] = dict(attempt)
            ordered_attempts = sorted(
                attempts.values(),
                key=lambda item: str(item.get("at") or ""),
            )
            combined["practiceAttempts"] = ordered_attempts[-300:]
            latest: dict[str, dict[str, Any]] = {}
            for attempt in ordered_attempts:
                latest[str(attempt.get("id"))] = attempt
            combined["wrongExerciseIds"] = [
                exercise_id
                for exercise_id, attempt in latest.items()
                if attempt.get("correct") is not True
            ][-100:]
            merged[str(uid)] = combined
        mastered_terms = list(bootstrap["mastered_terms"])
        for term in fallback_payload.get("mastered_terms") or []:
            text = _clean_text(term, limit=240)
            if text and text.casefold() not in {item.casefold() for item in mastered_terms}:
                mastered_terms.append(text)
        return {"articles": merged, "mastered_terms": mastered_terms}
