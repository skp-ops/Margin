"""Article progress reads, patches, mastery terms, and bootstrap views."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from workbench.learner.state_helpers import (
    LearningStateError,
    _clean_identifier,
    _clean_text,
    _normalize_term,
    _normalize_timestamp,
    _number,
    _now_utc,
    _valid_local_date,
)


class _ProgressMixin:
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



