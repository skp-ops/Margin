"""Idempotent attempt/activity event recording and operation sync."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from workbench.learner.state_helpers import (
    _EVENT_TYPE_RE,
    LearningStateError,
    _clean_exercise_id,
    _clean_identifier,
    _clean_text,
    _local_date,
    _normalize_term,
    _normalize_timestamp,
    _normalize_timezone,
    _now_utc,
    _valid_local_date,
)


class _EventsMixin:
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
        try:
            elapsed_ms = max(0, min(3_600_000, int(payload.get("elapsed_ms") or 0)))
        except (TypeError, ValueError):
            elapsed_ms = 0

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
        prior_wrong_count = int(prior["wrong"] or 0)
        previously_wrong = prior_wrong_count > 0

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
                    "elapsed_ms": int(existing["elapsed_ms"] or 0),
                },
                "first_attempt": first_attempt,
                "previously_wrong": previously_wrong,
                "prior_wrong_count": prior_wrong_count,
                "duplicate": True,
            }
        connection.execute(
            """
            INSERT INTO attempt_events(
                event_id, article_uid, exercise_id, exercise_type, correct,
                prompt, occurred_at, local_date, timezone, source, elapsed_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                elapsed_ms,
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
                "elapsed_ms": elapsed_ms,
            },
            "first_attempt": first_attempt,
            "previously_wrong": previously_wrong,
            "prior_wrong_count": prior_wrong_count,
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



    def first_attempts(self, article_uid: Any) -> list[dict[str, Any]]:
        """The first attempt on every exercise of one article.

        Hidden quiz achievements need the whole first-pass picture, not just
        aggregate counts: correct/incorrect per item and how long the learner
        took before the first click.
        """
        uid = _clean_identifier(article_uid, "article_uid")
        with self._lock:
            self._ensure_initialized()
            try:
                with self._database() as connection:
                    rows = connection.execute(
                        """
                        SELECT event_id, exercise_id, exercise_type, correct,
                               prompt, occurred_at, local_date, timezone,
                               source, elapsed_ms
                        FROM attempt_events AS attempt_first
                        WHERE attempt_first.article_uid = ?
                          AND attempt_first.rowid = (
                              SELECT later.rowid
                              FROM attempt_events AS later
                              WHERE later.article_uid = attempt_first.article_uid
                                AND later.exercise_id = attempt_first.exercise_id
                              ORDER BY later.occurred_at, later.rowid
                              LIMIT 1
                          )
                        ORDER BY attempt_first.occurred_at, attempt_first.rowid
                        """,
                        (uid,),
                    ).fetchall()
            except sqlite3.Error as exc:
                raise LearningStateError("无法统计文章首次作答。", 500) from exc
        return [
            {
                "op_id": row["event_id"],
                "exercise_id": row["exercise_id"],
                "exercise_type": row["exercise_type"],
                "correct": bool(row["correct"]),
                "prompt": row["prompt"],
                "occurred_at": row["occurred_at"],
                "local_date": row["local_date"],
                "timezone": row["timezone"],
                "source": row["source"],
                "elapsed_ms": int(row["elapsed_ms"] or 0),
            }
            for row in rows
        ]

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



