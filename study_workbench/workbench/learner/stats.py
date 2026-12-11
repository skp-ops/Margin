"""Learning statistics aggregation with an incremental activity journal.

Article-derived figures come from the library, vocabulary figures from the
notebook, and behavioural signals (reading time, exercises, reviews) from the
local ``data/learning/activity.json`` journal. Everything stays on this
machine.
"""

from __future__ import annotations

import copy
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from workbench.core.common import utc_date as _today, utc_now as _now
from workbench.core.persistence import atomic_write_json, recover_json_file


def _empty_day() -> dict:
    return {
        "articles_read": 0,
        "article_ids": [],
        "paragraphs_read": 0,
        "reading_seconds": 0,
        "exercises_done": 0,
        "exercises_correct": 0,
        "exercises_by_type": {},
        "vocab_reviewed": 0,
        "pattern_reviewed": 0,
        "hints_used": 0,
        "writing_count": 0,
        "writing_score_sum": 0.0,
        "vocab_saved": 0,
        "plan_tasks_completed": 0,
        "plan_minutes": 0,
    }


class StatsAggregator:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "activity.json"
        self._lock = threading.RLock()
        self._days: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            {"version": 1, "days": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("days", {}), dict),
        )
        days = stored.get("days") if isinstance(stored, dict) else {}
        for day, value in days.items():
            if isinstance(value, dict) and re_match_date(str(day)):
                self._days[str(day)] = value

    def _persist(self) -> None:
        atomic_write_json(
            self.path,
            {"version": 1, "updated_at": _now(), "days": self._days},
        )

    def record_activity(self, payload: dict) -> dict:
        day = str(payload.get("date") or _today())
        if not re_match_date(day):
            day = _today()
        with self._lock:
            row = self._days.setdefault(day, _empty_day())
            for key in ("paragraphs_read", "reading_seconds", "exercises_done",
                        "exercises_correct", "vocab_reviewed", "pattern_reviewed",
                        "hints_used", "writing_count", "vocab_saved",
                        "plan_tasks_completed", "plan_minutes"):
                if payload.get(key) is not None:
                    try:
                        row[key] = int(row.get(key) or 0) + max(0, int(payload[key]))
                    except (TypeError, ValueError):
                        pass
            if payload.get("writing_score") is not None:
                try:
                    score = float(payload["writing_score"])
                    row["writing_count"] = int(row.get("writing_count") or 0) + 1
                    row["writing_score_sum"] = round(
                        float(row.get("writing_score_sum") or 0) + score, 4
                    )
                except (TypeError, ValueError):
                    pass
            if payload.get("article_id"):
                article_id = str(payload["article_id"])
                row["article_ids"] = list(dict.fromkeys(row.get("article_ids", []) + [article_id]))
                row["articles_read"] = len(row["article_ids"])
            by_type = payload.get("exercises_by_type")
            if isinstance(by_type, dict):
                target = row.setdefault("exercises_by_type", {})
                for qtype, value in by_type.items():
                    if not isinstance(value, dict):
                        continue
                    bucket = target.setdefault(str(qtype), {"done": 0, "correct": 0})
                    bucket["done"] = int(bucket.get("done") or 0) + max(
                        0, int(value.get("done") or 0)
                    )
                    bucket["correct"] = int(bucket.get("correct") or 0) + max(
                        0, int(value.get("correct") or 0)
                    )
            self._days[day] = row
            self._persist()
            return copy.deepcopy(row)

    def series(self, days: int = 30) -> list[dict]:
        today = datetime.now(timezone.utc).date()
        with self._lock:
            rows = copy.deepcopy(self._days)
        output = []
        for offset in range(max(1, min(365, int(days))) - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            row = rows.get(day, _empty_day())
            by_type = row.get("exercises_by_type") or {}
            total_done = sum(int(item.get("done") or 0) for item in by_type.values())
            total_correct = sum(int(item.get("correct") or 0) for item in by_type.values())
            output.append(
                {
                    "date": day,
                    "articles_read": row.get("articles_read") or 0,
                    "paragraphs_read": row.get("paragraphs_read") or 0,
                    "reading_minutes": round(
                        float(row.get("reading_seconds") or 0) / 60, 1
                    ),
                    "exercises_done": max(
                        int(row.get("exercises_done") or 0), int(total_done)
                    ),
                    "exercises_correct": max(
                        int(row.get("exercises_correct") or 0), int(total_correct)
                    ),
                    "vocab_reviewed": row.get("vocab_reviewed") or 0,
                    "pattern_reviewed": row.get("pattern_reviewed") or 0,
                    "hints_used": row.get("hints_used") or 0,
                    "writing_avg": round(
                        float(row.get("writing_score_sum") or 0)
                        / max(1, int(row.get("writing_count") or 0)),
                        2,
                    ),
                    "plan_tasks_completed": row.get("plan_tasks_completed") or 0,
                    "plan_minutes": row.get("plan_minutes") or 0,
                    "active": bool(
                        (row.get("articles_read") or 0)
                        or (row.get("exercises_done") or 0)
                        or (row.get("vocab_reviewed") or 0)
                        or (row.get("reading_seconds") or 0)
                        or (row.get("pattern_reviewed") or 0)
                        or (row.get("plan_tasks_completed") or 0)
                    ),
                }
            )
        return output

    def streak(self) -> int:
        today = datetime.now(timezone.utc).date()
        with self._lock:
            rows = copy.deepcopy(self._days)
        count = 0
        cursor = today
        if not self._day_active(rows.get(cursor.isoformat())):
            cursor -= timedelta(days=1)
        while self._day_active(rows.get(cursor.isoformat())):
            count += 1
            cursor -= timedelta(days=1)
        return count

    @staticmethod
    def _day_active(row: dict | None) -> bool:
        if not row:
            return False
        return bool(
            (row.get("articles_read") or 0)
            or (row.get("exercises_done") or 0)
            or (row.get("vocab_reviewed") or 0)
            or (row.get("pattern_reviewed") or 0)
            or (row.get("reading_seconds") or 0)
            or (row.get("plan_tasks_completed") or 0)
        )

    def accuracy_by_type(self, days: int = 7) -> dict:
        today = datetime.now(timezone.utc).date()
        with self._lock:
            rows = copy.deepcopy(self._days)
        merged: dict[str, dict] = {}
        for offset in range(max(1, min(365, int(days))) - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            by_type = (rows.get(day) or {}).get("exercises_by_type") or {}
            for qtype, value in by_type.items():
                bucket = merged.setdefault(str(qtype), {"done": 0, "correct": 0})
                bucket["done"] += int(value.get("done") or 0)
                bucket["correct"] += int(value.get("correct") or 0)
        return {
            qtype: {
                "done": value["done"],
                "correct": value["correct"],
                "accuracy": round(
                    value["correct"] / value["done"], 4
                )
                if value["done"]
                else 0.0,
            }
            for qtype, value in merged.items()
        }


def re_match_date(value: str) -> bool:
    try:
        datetime.fromisoformat(value)
        return len(value) == 10
    except (TypeError, ValueError):
        return False
