"""Legacy local-state migration into the durable SQLite store."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from workbench.learner.state_helpers import (
    LearningStateError,
    _clean_identifier,
    _clean_text,
    _local_date,
    _normalize_term,
    _normalize_timestamp,
    _normalize_timezone,
    _now_utc,
    _valid_local_date,
)


class _MigrationMixin:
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





