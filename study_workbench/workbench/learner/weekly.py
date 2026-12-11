"""Local weekly goals, review points, and deterministic study suggestions."""

from __future__ import annotations

import copy
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from workbench.core.common import utc_now as _now
from workbench.core.persistence import atomic_write_json, recover_json_file


class WeeklyGuidanceError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _safe_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return datetime.now(timezone.utc).date().isoformat()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise WeeklyGuidanceError("日期必须是 YYYY-MM-DD。", 400) from exc
    return parsed.isoformat()


def _timezone_name(value: Any) -> str:
    name = str(value or "UTC").strip()[:80] or "UTC"
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise WeeklyGuidanceError("timezone 必须是有效的 IANA 时区。", 400) from exc
    return name


def _bounded_count(value: Any, default: int = 0, maximum: int = 999) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(0, min(maximum, parsed))


class WeeklyGuidance:
    """Goals and a rule-based weekly report; AI is not required."""

    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "weekly_goals.json"
        self._lock = threading.RLock()
        self._goals = {"version": 1, "sessions": 3, "minutes": 120, "vocab_reviews": 40, "timezone": "UTC"}
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            self._goals,
            lambda value: isinstance(value, dict),
        )
        if isinstance(stored, dict):
            self._goals = {
                "version": int(stored.get("version") or 1),
                "sessions": _bounded_count(stored.get("sessions"), 3),
                "minutes": _bounded_count(stored.get("minutes"), 120),
                "vocab_reviews": _bounded_count(stored.get("vocab_reviews"), 40),
                "timezone": _timezone_name(stored.get("timezone")),
            }

    def goals(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._goals)

    def update_goals(self, payload: dict) -> dict:
        with self._lock:
            updated = {
                "version": int(self._goals.get("version") or 1),
                "sessions": _bounded_count(payload.get("sessions"), self._goals["sessions"]),
                "minutes": _bounded_count(payload.get("minutes"), self._goals["minutes"]),
                "vocab_reviews": _bounded_count(
                    payload.get("vocab_reviews"), self._goals["vocab_reviews"]
                ),
                "timezone": _timezone_name(
                    payload.get("timezone", self._goals["timezone"])
                ),
            }
            self._goals = updated
            atomic_write_json(self.path, updated)
            return copy.deepcopy(updated)

    def report(
        self,
        *,
        library: Any,
        stats: Any,
        notebook: Any,
        learning_state: Any,
        report_date: str,
        timezone_name: str,
    ) -> dict:
        zone = ZoneInfo(timezone_name)
        anchor = date.fromisoformat(_safe_date(report_date))
        anchor_dt = datetime.combine(anchor, datetime.min.time(), tzinfo=zone)
        week_dates = [
            (anchor_dt - timedelta(days=offset)).date().isoformat()
            for offset in range(6, -1, -1)
        ]
        series = {row["date"]: row for row in stats.series(14)}
        week_rows = [series.get(day) or {} for day in week_dates]

        goals = self.goals()
        completion = {
            "sessions": min(
                goals["sessions"],
                sum(int(row.get("articles_read") or 0) for row in week_rows),
            ),
            "minutes": min(
                goals["minutes"],
                round(sum(float(row.get("reading_minutes") or 0) for row in week_rows)),
            ),
            "vocab_reviews": min(
                goals["vocab_reviews"],
                sum(int(row.get("vocab_reviewed") or 0) for row in week_rows),
            ),
        }
        active_days = sum(1 for row in week_rows if (row.get("active") or sum(int(v or 0) for v in row.values() if isinstance(v, int)) > 0))

        type_accuracy = stats.accuracy_by_type(7)
        declining_question_types = [
            {
                "type": qtype,
                "recent_accuracy": round(float(value.get("accuracy") or 0), 3),
                "recent_done": int(value.get("done") or 0),
                "trend": "declining",
            }
            for qtype, value in type_accuracy.items()
            if value.get("done") and float(value.get("accuracy") or 0) < 0.6
        ][:5]

        repeatedly_forgotten_words = [
            {
                "term": item.get("term") or "",
                "meaning": item.get("meaning") or "",
                "lapses": int((item.get("srs") or {}).get("lapses") or 0),
            }
            for item in notebook.items()
            if int((item.get("srs") or {}).get("lapses") or 0) >= 2
        ][:10]

        progress = learning_state.bootstrap(recent_limit=1).get("progress", {})
        entries = {
            str(row.get("article_uid") or row.get("id") or ""): row
            for row in library.list_entries()
        }
        reread_candidates = []
        for article_uid, record in progress.items():
            if not isinstance(record, dict):
                continue
            wrong = [
                item
                for item in (record.get("wrongExerciseIds") or [])
                if item
            ] if isinstance(record.get("wrongExerciseIds"), list) else []
            if not wrong:
                continue
            entry = entries.get(str(article_uid))
            reread_candidates.append(
                {
                    "article_uid": str(article_uid),
                    "title": str(entry.get("title") or "未命名文章") if entry else "已移除的文章",
                    "wrong_exercise_count": len(wrong),
                    "reason": "最近仍有答错的练习，值得带着问题重读。",
                }
            )
        reread_candidates.sort(
            key=lambda row: -int(row.get("wrong_exercise_count") or 0)
        )

        suggestions = []

        def add(rule_id: str, text: str, route: str) -> None:
            if len(suggestions) >= 3:
                return
            suggestions.append(
                {
                    "rule_id": rule_id,
                    "text": text,
                    "action": {"label": "打开", "route": route},
                }
            )

        if declining_question_types:
            add(
                "declining_type",
                f"{declining_question_types[0]['type']} 最近正确率低于 60%，重做 5 道该题型，不计入隐藏分。",
                "#/notebook",
            )
        vocab_reviewed = completion["vocab_reviews"]
        saved_week = sum(
            int(row.get("vocab_saved") or 0) for row in week_rows
        )
        if saved_week >= 8 and vocab_reviewed < goals["vocab_reviews"] // 2:
            add(
                "review_before_saving",
                "本周先清空到期词汇队列，再继续收藏新词。",
                "#/notebook",
            )
        reading_only = 0
        for offset in range(3):
            index = -1 - offset
            if abs(index) <= len(series):
                row = week_rows[index] if len(week_rows) > offset else {}
                if (
                    int(row.get("articles_read") or 0)
                    and not int(row.get("exercises_done") or 0)
                    and not int(row.get("pattern_reviewed") or 0)
                ):
                    reading_only += 1
        if reading_only >= 3:
            add(
                "reading_without_output",
                "连续 3 天只有阅读没有产出，用已收藏句型完成一次仿写。",
                "#/patterns",
            )
        if reread_candidates:
            add(
                "reread_wrong_article",
                f"重读《{reread_candidates[0]['title']}》，重点回看 {reread_candidates[0]['wrong_exercise_count']} 道错题对应段落。",
                f"#/study/{reread_candidates[0]['article_uid']}",
            )

        insufficient = not active_days and not suggestions
        return {
            "period": {"week_start": week_dates[0], "week_end": week_dates[-1]},
            "goals": goals,
            "completion": completion,
            "declining_question_types": declining_question_types,
            "repeatedly_forgotten_words": repeatedly_forgotten_words,
            "reread_candidates": reread_candidates,
            "suggestions": suggestions,
            "insufficient_data_reason": "not_enough_data" if insufficient else "",
            "message": (
                "本周数据尚不足以形成建议；完成几篇精读和几次复习后再看。"
                if insufficient
                else f"本周完成 {completion['sessions']}/{goals['sessions']} 次精读，"
                f"{completion['minutes']}/{goals['minutes']} 分钟学习，"
                f"复习 {completion['vocab_reviews']}/{goals['vocab_reviews']} 个词。"
            ),
            "generated_at": _now(),
        }
