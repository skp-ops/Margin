"""Hidden-score learner profile: rank transitions, evidence and exams.

The rank never jumps on a single day of mood or luck. Daily study evidence
only nudges the score slowly; ability exams act as anchors that confirm or
deny promotions and demotions. All rules follow the design document defaults
(7-day protection and 30-day freshness).
"""

from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from common import list_value as _as_list, utc_date as _today, utc_now as _now
from persistence import atomic_write_json, recover_json_file
from ranks import (
    RANK_LADDER,
    clamp_score,
    default_depth_for_rank,
    progress_to_next,
    rank_block,
    rank_description,
    score_to_rank,
    score_to_theta,
)


def _parse_time(value: Any) -> datetime | None:
    try:
        text = str(value or "")
        if not text:
            return None
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _rank_key_from_name(name: str) -> str:
    for key, ladder_name, _low, _high in RANK_LADDER:
        if ladder_name and str(name or "").startswith(ladder_name):
            return key
    return ""


class RankError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _default_profile() -> dict:
    return {
        "profile_id": "local",
        "hidden_score": 1180.0,
        "theta": score_to_theta(1180.0),
        "uncertainty": 1.0,
        "rank": "",
        "updated_at": _now(),
        "last_activity_at": "",
        "last_exam_at": "",
        "last_exam_kind": "",
        "daily_apply_date": "",
        "protection_until": "",
        "promotion_watch": {},
        "demotion_watch": {},
        "history": [],
        "transitions": [],
    }


def calculate_exam_delta(exam: dict, current_score: float) -> dict:
    """Return an experience-like score change for one completed exam.

    Correct answers add points; the harder the item relative to the learner's
    current level, the more it adds. Wrong answers subtract points, with a
    larger penalty for missing an item that is comfortably within reach.
    """
    try:
        declared_count = int(exam.get("questions") or exam.get("counted") or 0)
    except (TypeError, ValueError):
        declared_count = 0
    records = [
        record
        for record in _as_list(exam.get("answers"))
        if isinstance(record, dict) and record.get("counted", True)
    ]
    correct_count = max(0, int(exam.get("correct") or 0))
    if not records and declared_count:
        try:
            inferred_difficulty = score_to_theta(float(exam.get("score") or 0.0))
        except (TypeError, ValueError):
            inferred_difficulty = score_to_theta(current_score)
        records = [
            {
                "difficulty": inferred_difficulty,
                "correct": index < correct_count,
                "counted": True,
            }
            for index in range(declared_count)
        ]
    counted = len(records)
    if not counted:
        return {
            "delta": 0,
            "base_delta": 0,
            "accuracy_bonus": 0,
            "raw_delta": 0,
            "floor": 0,
            "ceiling": 0,
            "accuracy": 0.0,
            "difficulty_avg": round(score_to_theta(current_score), 2),
            "counted": 0,
        }

    current_theta = score_to_theta(current_score)
    base_delta = 0.0
    correct = 0
    difficulties: list[float] = []
    for record in records:
        try:
            raw_difficulty = record.get("difficulty")
            difficulty = max(
                -3.9,
                min(
                    3.9,
                    float(
                        raw_difficulty
                        if raw_difficulty is not None
                        else current_theta
                    ),
                ),
            )
        except (TypeError, ValueError):
            difficulty = current_theta
        difficulties.append(difficulty)
        gap = difficulty - current_theta
        if record.get("correct") is True:
            correct += 1
            base_delta += 5 + max(0, min(6, round(2 + gap * 1.7)))
        else:
            base_delta -= 4 + max(0, min(6, round(2 - gap * 1.5)))

    accuracy = correct / counted
    if accuracy >= 0.9:
        accuracy_bonus = 10
    elif accuracy >= 0.75:
        accuracy_bonus = 6
    elif accuracy >= 0.6:
        accuracy_bonus = 2
    elif accuracy < 0.2:
        accuracy_bonus = -12
    elif accuracy < 0.35:
        accuracy_bonus = -8
    elif accuracy < 0.5:
        accuracy_bonus = -3
    else:
        accuracy_bonus = 0

    raw_delta = base_delta + accuracy_bonus
    ceiling = min(120, 36 + counted * 3)
    floor = -min(100, 26 + round(counted * 2.5))
    delta = max(floor, min(ceiling, int(round(raw_delta))))
    return {
        "delta": delta,
        "base_delta": int(round(base_delta)),
        "accuracy_bonus": int(accuracy_bonus),
        "raw_delta": int(round(raw_delta)),
        "floor": int(floor),
        "ceiling": int(ceiling),
        "accuracy": round(accuracy, 4),
        "difficulty_avg": round(sum(difficulties) / counted, 2),
        "counted": counted,
    }


class LearnerProfile:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "profile.json"
        self.evidence_path = Path(data_root) / "learning" / "evidence.json"
        self._lock = threading.RLock()
        self._profile = _default_profile()
        self._evidence: dict[str, dict] = {}
        self._load()
        self._sync_rank()

    def _load(self) -> None:
        stored, _profile_diagnostic = recover_json_file(
            self.path,
            _default_profile(),
            lambda value: isinstance(value, dict),
        )
        if isinstance(stored, dict):
            profile = _default_profile()
            profile.update(
                {
                    key: value
                    for key, value in stored.items()
                    if key in profile
                }
            )
            self._profile = profile
        stored_evidence, _evidence_diagnostic = recover_json_file(
            self.evidence_path,
            {"version": 1, "days": {}},
            lambda value: isinstance(value, dict)
            or isinstance(value, list),
        )
        days = (
            stored_evidence.get("days")
            if isinstance(stored_evidence, dict)
            else stored_evidence
        )
        if isinstance(days, dict):
            self._evidence = {
                str(day): value
                for day, value in days.items()
                if isinstance(value, dict)
            }

    def _persist(self) -> None:
        atomic_write_json(self.path, self._profile)
        atomic_write_json(
            self.evidence_path,
            {"version": 1, "days": self._evidence},
        )

    def _sync_rank(self) -> None:
        score = float(self._profile.get("hidden_score") or 0.0)
        if not self._profile.get("rank"):
            self._profile["rank"] = score_to_rank(score)["full_name"]
        self._profile["hidden_score"] = round(clamp_score(score), 1)
        self._profile["theta"] = round(score_to_theta(self._profile["hidden_score"]), 4)

    def score(self) -> float:
        return float(self._profile.get("hidden_score") or 0.0)

    def _record_transition(
        self,
        *,
        from_rank: str,
        to_rank: str,
        from_score: float,
        to_score: float,
        reason: str,
        evidence: dict,
    ) -> None:
        self._profile["transitions"] = [
            {
                "id": f"tr_{uuid.uuid4().hex[:10]}",
                "changed_at": _now(),
                "from_rank": from_rank,
                "to_rank": to_rank,
                "from_score": round(float(from_score), 1),
                "to_score": round(float(to_score), 1),
                "reason": reason,
                "evidence": evidence,
            },
            *self._profile["transitions"],
        ][:60]

    @staticmethod
    def _empty_day() -> dict:
        return {
            "articles_read": 0,
            "articles": [],
            "comprehension_done": 0,
            "comprehension_correct": 0,
            "practice_done": 0,
            "practice_correct": 0,
            "vocab_reviewed": 0,
            "vocab_review_success": 0,
            "pattern_reviewed": 0,
            "pattern_review_success": 0,
            "writing_count": 0,
            "writing_score_sum": 0.0,
            "hints_used": 0,
        }

    def record_evidence(self, payload: dict) -> dict:
        """Merge one day of study evidence into the journal."""
        with self._lock:
            day = str(payload.get("date") or _today())
            try:
                datetime.fromisoformat(day)
            except (TypeError, ValueError):
                day = _today()
            row = self._evidence.setdefault(day, self._empty_day())
            for key in (
                "articles_read",
                "comprehension_done",
                "comprehension_correct",
                "practice_done",
                "practice_correct",
                "vocab_reviewed",
                "vocab_review_success",
                "pattern_reviewed",
                "pattern_review_success",
                "hints_used",
            ):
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
            articles = _as_list(payload.get("articles"))
            for article in articles:
                if not isinstance(article, dict):
                    continue
                article_id = str(article.get("article_id") or "")
                if not article_id:
                    continue
                existing = next(
                    (item for item in row["articles"] if item.get("article_id") == article_id),
                    None,
                )
                if existing:
                    for key in ("difficulty_score", "reading_progress", "exercise_accuracy"):
                        if article.get(key) is not None:
                            existing[key] = article.get(key)
                else:
                    row["articles"].append(
                        {
                            "article_id": article_id,
                            "title": str(article.get("title") or ""),
                            "difficulty_score": article.get("difficulty_score"),
                            "reading_progress": article.get("reading_progress"),
                            "exercise_accuracy": article.get("exercise_accuracy"),
                        }
                    )
                row["articles_read"] = len(row["articles"])
            self._evidence[day] = row
            self._prune_evidence_locked()
            self._profile["last_activity_at"] = _now()
            self._persist()
            return copy.deepcopy(row)

    def _prune_evidence_locked(self) -> None:
        keep = 40
        days = sorted(self._evidence.keys())
        for day in days[:-keep]:
            self._evidence.pop(day, None)

    def evidence_summary(self, days: int = 7) -> dict:
        today = datetime.now(timezone.utc).date()
        with self._lock:
            rows = {
                (today - timedelta(days=offset)).isoformat(): copy.deepcopy(row)
                for offset in range(days)
                for row in [self._evidence.get((today - timedelta(days=offset)).isoformat())]
                if row
            }
        aggregated = {
            "days_active": len(rows),
            "articles_read": sum(row.get("articles_read") or 0 for row in rows.values()),
            "comprehension_done": sum(row.get("comprehension_done") or 0 for row in rows.values()),
            "comprehension_correct": sum(
                row.get("comprehension_correct") or 0 for row in rows.values()
            ),
            "practice_done": sum(row.get("practice_done") or 0 for row in rows.values()),
            "practice_correct": sum(row.get("practice_correct") or 0 for row in rows.values()),
            "vocab_reviewed": sum(row.get("vocab_reviewed") or 0 for row in rows.values()),
            "pattern_reviewed": sum(row.get("pattern_reviewed") or 0 for row in rows.values()),
            "hints_used": sum(row.get("hints_used") or 0 for row in rows.values()),
            "writing_count": sum(row.get("writing_count") or 0 for row in rows.values()),
            "writing_avg": round(
                sum(row.get("writing_score_sum") or 0 for row in rows.values())
                / max(1, sum(row.get("writing_count") or 0 for row in rows.values())),
                3,
            ),
        }
        aggregated["comprehension_accuracy"] = round(
            aggregated["comprehension_correct"]
            / max(1, aggregated["comprehension_done"]),
            4,
        )
        aggregated["practice_accuracy"] = round(
            aggregated["practice_correct"] / max(1, aggregated["practice_done"]),
            4,
        )
        return aggregated

    def apply_daily_evidence(self) -> dict:
        """Slow nudge from the last 7 days; never moves more than 45 points."""
        with self._lock:
            if self._profile.get("daily_apply_date") == _today():
                return {
                    "updated": False,
                    "reason": "今日已经应用过学习证据，明天再更新。",
                    "profile": self.view(),
                }
            summary = self.evidence_summary(7)
            current = self.score()
            weights = []
            observed_values = []
            practice_done = summary["practice_done"]
            if practice_done >= 3:
                accuracy = summary["practice_accuracy"]
                observed = current + (accuracy - 0.7) * 1500
                weights.append(0.6)
                observed_values.append(observed)
            comprehension_done = summary["comprehension_done"]
            if comprehension_done >= 2:
                accuracy = summary["comprehension_accuracy"]
                observed = current + (accuracy - 0.75) * 1800
                weights.append(1.0)
                observed_values.append(observed)
            if summary["writing_count"] >= 1:
                observed = 600 + summary["writing_avg"] * 1600
                weights.append(1.0)
                observed_values.append(observed)
            if summary["vocab_reviewed"] >= 3:
                observed = current + 40
                weights.append(0.25)
                observed_values.append(observed)
            if summary["pattern_reviewed"] >= 2:
                observed = current + 40
                weights.append(0.25)
                observed_values.append(observed)
            if summary["hints_used"] >= 4:
                weights.append(0.3)
                observed_values.append(current - 120)
            if not weights or summary["days_active"] == 0:
                return {"updated": False, "reason": "最近 7 天有效学习证据不足，未调整。", "profile": self.view()}
            weighted_observed = sum(
                weight * value for weight, value in zip(weights, observed_values)
            ) / sum(weights)
            k = 0.2
            delta = k * (weighted_observed - current)
            delta = max(-45.0, min(45.0, delta))
            before = self.score()
            self._profile["hidden_score"] = round(clamp_score(current + delta), 1)
            self._profile["theta"] = round(score_to_theta(self._profile["hidden_score"]), 4)
            self._profile["updated_at"] = _now()
            self._profile["daily_apply_date"] = _today()
            self._sync_rank()
            self._persist()
            return {
                "updated": abs(delta) >= 0.05,
                "delta": round(delta, 1),
                "before_score": round(before, 1),
                "after_score": round(self.score(), 1),
                "reason": "最近 7 天学习证据的慢速微调。",
                "profile": self.view(),
            }

    def maybe_apply_daily(self) -> dict:
        """Apply the daily evidence nudge once per day, after recording."""
        with self._lock:
            if self._profile.get("daily_apply_date") == _today():
                return {
                    "updated": False,
                    "reason": "今日已经应用过学习证据。",
                    "profile": self.view(),
                }
        return self.apply_daily_evidence()

    def apply_exam(self, exam: dict) -> dict:
        """Apply difficulty-weighted exam experience to the hidden score."""
        with self._lock:
            kind = str(exam.get("kind") or "standard")
            questions = int(exam.get("questions") or exam.get("counted") or 0)
            exam_score = float(exam.get("score") or 0.0)
            uncertainty = float(exam.get("uncertainty") or 1.0)
            before_score = self.score()
            before_rank = self._profile.get("rank") or score_to_rank(before_score)["full_name"]
            experience = calculate_exam_delta(exam, before_score)
            delta = int(experience["delta"])
            new_score = clamp_score(before_score + delta)
            evidence = self.evidence_summary(7)
            recent_accuracy = max(
                evidence.get("practice_accuracy") or 0.0,
                evidence.get("comprehension_accuracy") or 0.0,
            )
            result = {
                "exam_score": round(exam_score, 1),
                "delta": delta,
                "before_score": round(before_score, 1),
                "after_score": round(new_score, 1),
                "new_score": round(new_score, 1),
                "experience": experience,
                "score_mode": "experience",
            }
            completed_at = _now()
            self._profile["history"] = [
                {
                    "session_id": str(exam.get("session_id") or ""),
                    "kind": kind,
                    "started_at": str(exam.get("started_at") or ""),
                    "completed_at": completed_at,
                    "questions": questions,
                    "correct": int(exam.get("correct") or 0),
                    "before_score": round(before_score, 1),
                    "after_score": round(new_score, 1),
                    "delta": delta,
                    "accuracy": experience["accuracy"],
                    "difficulty_avg": experience["difficulty_avg"],
                    "score_mode": "experience",
                    "exam_score": round(exam_score, 1),
                    "rank": score_to_rank(new_score)["full_name"],
                    "confident": bool(exam.get("confident")),
                },
                *self._profile["history"],
            ][:80]
            self._profile["last_exam_at"] = completed_at
            self._profile["last_exam_kind"] = kind
            self._profile["uncertainty"] = round(uncertainty, 4)
            self._profile["hidden_score"] = round(new_score, 1)
            self._profile["updated_at"] = completed_at

            protection = _parse_time(self._profile.get("protection_until"))
            protected = protection is not None and protection > datetime.now(timezone.utc)
            transition_events = []
            after_rank = score_to_rank(new_score)
            before_position = (
                rank_block(before_score)["index"],
                score_to_rank(before_score)["division"],
            )
            after_position = (after_rank["index"], after_rank["division"])

            if after_position > before_position:
                self._record_transition(
                    from_rank=before_rank,
                    to_rank=after_rank["full_name"],
                    from_score=before_score,
                    to_score=new_score,
                    reason="experience_gain",
                    evidence={
                        "exam_id": str(exam.get("session_id") or ""),
                        "exam_kind": kind,
                        "exam_delta": delta,
                        "exam_accuracy": experience["accuracy"],
                    },
                )
                self._profile["promotion_watch"] = {}
                self._profile["demotion_watch"] = {}
                self._profile["rank"] = after_rank["full_name"]
                self._profile["protection_until"] = (
                    datetime.now(timezone.utc) + timedelta(days=7)
                ).replace(microsecond=0).isoformat()
                transition_events.append("promoted")
            elif after_position < before_position and not protected:
                watch = self._profile.get("demotion_watch") or {}
                if watch:
                    self._record_transition(
                        from_rank=before_rank,
                        to_rank=after_rank["full_name"],
                        from_score=before_score,
                        to_score=new_score,
                        reason="experience_below_rank",
                        evidence={
                            "exam_id": str(exam.get("session_id") or ""),
                            "exam_kind": kind,
                            "exam_delta": delta,
                            "daily_accuracy_7d": round(recent_accuracy, 4),
                        },
                    )
                    self._profile["demotion_watch"] = {}
                    self._profile["rank"] = after_rank["full_name"]
                    transition_events.append("demoted")
                else:
                    self._profile["demotion_watch"] = {"since": _now()}
                    transition_events.append("demotion_watch")
            elif after_position < before_position and protected:
                transition_events.append("demotion_blocked_by_protection")
            else:
                if self._profile.get("demotion_watch"):
                    transition_events.append("demotion_watch_cleared")
                self._profile["demotion_watch"] = {}
            if self._profile.get("promotion_watch"):
                self._profile["promotion_watch"] = {}
                transition_events.append("promotion_watch_cleared")

            self._sync_rank()
            self._persist()
            result.update(
                {
                    "events": transition_events,
                    "protected": bool(protected),
                    "profile": self.view(),
                }
            )
            return result

    def view(self) -> dict:
        with self._lock:
            score = self.score()
            stored_rank = self._profile.get("rank") or score_to_rank(score)["full_name"]
            rank_key = _rank_key_from_name(stored_rank) or score_to_rank(score)["key"]
            progress = progress_to_next(score)
            last_exam = _parse_time(self._profile.get("last_exam_at"))
            last_activity = _parse_time(self._profile.get("last_activity_at"))
            freshness_days = (
                (datetime.now(timezone.utc) - last_exam).days if last_exam else None
            )
            stale_exam = freshness_days is None or freshness_days > 30
            inactive = last_activity is None or (
                datetime.now(timezone.utc) - last_activity
            ).days > 30
            fresh_text = (
                "从未检测"
                if freshness_days is None
                else (
                    f"{freshness_days} 天前"
                    if freshness_days > 0
                    else "今天"
                )
            )
            evidence = self.evidence_summary(7)
            watch = self._profile.get("promotion_watch") or {}
            needs_recheck = bool(
                stale_exam
                or inactive
                or watch
                or self._profile.get("demotion_watch")
            )
            return {
                "profile_id": self._profile.get("profile_id"),
                "rank": {
                    "name": stored_rank,
                    "key": rank_key,
                    "description": rank_description(rank_key),
                    "hidden_score": round(score, 1),
                    "next_rank": progress.get("next_rank"),
                    "progress_to_next": progress.get("progress"),
                    "points_to_next": progress.get("points_to_next"),
                    "freshness": fresh_text,
                    "needs_recheck": needs_recheck,
                    "exam_stale": bool(stale_exam),
                "recommended_depth": default_depth_for_rank(score),
                },
                "theta": round(float(self._profile.get("theta") or 0.0), 4),
                "uncertainty": round(float(self._profile.get("uncertainty") or 1.0), 4),
                "updated_at": self._profile.get("updated_at"),
                "last_exam_at": self._profile.get("last_exam_at"),
                "last_exam_kind": self._profile.get("last_exam_kind"),
                "promotion_watch": watch,
                "demotion_watch": self._profile.get("demotion_watch") or {},
                "transitions": copy.deepcopy(self._profile["transitions"])[:10],
                "history": copy.deepcopy(self._profile["history"])[:10],
                "evidence_7d": evidence,
            }

    def score_history(self, days: int = 30) -> list[dict]:
        """Points for the rank curve from history plus the current value."""
        today = datetime.now(timezone.utc).date()
        with self._lock:
            history = copy.deepcopy(self._profile["history"])
        points: dict[str, float] = {}
        for record in history:
            parsed = _parse_time(record.get("completed_at"))
            if parsed is None:
                continue
            day = parsed.date().isoformat()
            points.setdefault(day, float(record.get("before_score") or 0.0))
            points[day] = float(record.get("after_score") or points[day])
        points[_today()] = self.score()
        output = []
        last_value: float | None = None
        for offset in range(max(1, int(days)) - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            if day in points:
                last_value = points[day]
            if last_value is not None:
                output.append({"date": day, "score": round(last_value, 1)})
        if not output:
            output.append({"date": _today(), "score": round(self.score(), 1)})
        return output
