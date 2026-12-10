"""Hidden-score learner profile: rank transitions and daily study evidence.

The rank never jumps on a single day of mood or luck. Daily study evidence
only nudges the score slowly, and rank changes are recorded as transitions so
the learning map can explain why a learner moved up or down.
"""

from __future__ import annotations

import copy
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from common import list_value as _as_list, utc_date as _today, utc_now as _now
from persistence import StateStorageError, atomic_write_json, recover_json_file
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
        "daily_apply_date": "",
        "transitions": [],
    }


# Fields written by the retired capability-assessment flow. They are no longer
# part of the profile, so they are backed up once before the first write drops
# them from ``profile.json``.
LEGACY_ASSESSMENT_KEYS = (
    "history",
    "last_exam_at",
    "last_exam_kind",
    "protection_until",
    "promotion_watch",
    "demotion_watch",
)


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
            self._backup_legacy_assessment_fields(stored)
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

    def _backup_legacy_assessment_fields(self, stored: dict) -> None:
        """Keep the retired assessment fields once before they are dropped.

        ``_load`` only carries known keys into the profile, so the next
        ``_persist`` would silently erase the exam history, protection window
        and promotion/demotion watches of an existing learner.
        """
        legacy = sorted(key for key in LEGACY_ASSESSMENT_KEYS if key in stored)
        if not legacy:
            return
        backup_path = self.path.with_name(f"{self.path.stem}.pre-assessment-removal.json")
        if backup_path.exists():
            return
        try:
            atomic_write_json(backup_path, dict(stored))
        except (OSError, StateStorageError) as exc:
            print(f"无法备份旧版能力测试档案字段：{exc}", file=sys.stderr)
            return
        print(
            "检测到旧版能力测试档案字段（"
            + "、".join(legacy)
            + f"），已备份到 {backup_path.name}；后续写入不再保留这些字段。",
            file=sys.stderr,
        )

    def _persist(self) -> None:
        atomic_write_json(self.path, self._profile)
        atomic_write_json(
            self.evidence_path,
            {"version": 1, "days": self._evidence},
        )

    def _sync_rank(self) -> None:
        score = float(self._profile.get("hidden_score") or 0.0)
        self._profile["hidden_score"] = round(clamp_score(score), 1)
        # The rank is always derived from the score. The retired exam flow
        # could leave a stored rank that no longer matched the hidden score
        # (a demotion watch lowered the score but kept the rank).
        self._profile["rank"] = score_to_rank(self._profile["hidden_score"])["full_name"]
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
            # Derive both ends from the score so a stale stored rank can never
            # turn a small gain into a recorded demotion.
            before_rank = score_to_rank(before)["full_name"]
            self._profile["hidden_score"] = round(clamp_score(current + delta), 1)
            self._profile["theta"] = round(score_to_theta(self._profile["hidden_score"]), 4)
            self._profile["updated_at"] = _now()
            self._profile["daily_apply_date"] = _today()
            after_rank = score_to_rank(self.score())["full_name"]
            events: list[str] = []
            if after_rank != before_rank:
                self._profile["rank"] = after_rank
                before_position = (
                    rank_block(before)["index"],
                    score_to_rank(before)["division"],
                )
                after_position = (
                    rank_block(self.score())["index"],
                    score_to_rank(self.score())["division"],
                )
                promoted = after_position > before_position
                self._record_transition(
                    from_rank=before_rank,
                    to_rank=after_rank,
                    from_score=before,
                    to_score=self.score(),
                    reason="evidence_gain" if promoted else "evidence_loss",
                    evidence={"delta": round(delta, 1)},
                )
                events.append("promoted" if promoted else "demoted")
            self._sync_rank()
            self._persist()
            return {
                "updated": abs(delta) >= 0.05,
                "delta": round(delta, 1),
                "before_score": round(before, 1),
                "after_score": round(self.score(), 1),
                "before_rank": before_rank,
                "after_rank": after_rank,
                "events": events,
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

    def view(self) -> dict:
        with self._lock:
            score = self.score()
            stored_rank = self._profile.get("rank") or score_to_rank(score)["full_name"]
            rank_key = _rank_key_from_name(stored_rank) or score_to_rank(score)["key"]
            progress = progress_to_next(score)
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
                    "recommended_depth": default_depth_for_rank(score),
                },
                "theta": round(float(self._profile.get("theta") or 0.0), 4),
                "uncertainty": round(float(self._profile.get("uncertainty") or 1.0), 4),
                "updated_at": self._profile.get("updated_at"),
                "last_activity_at": self._profile.get("last_activity_at"),
                "transitions": copy.deepcopy(self._profile["transitions"])[:10],
                "evidence_7d": self.evidence_summary(7),
            }

    def score_history(self, days: int = 30) -> list[dict]:
        """Points for the rank curve from recorded transitions plus today."""
        today = datetime.now(timezone.utc).date()
        with self._lock:
            transitions = copy.deepcopy(self._profile["transitions"])
        points: dict[str, float] = {}
        # Transitions are stored newest first; walk them oldest first so the
        # last value written for a day is that day's latest score.
        for record in reversed(transitions):
            parsed = _parse_time(record.get("changed_at"))
            if parsed is None:
                continue
            day = parsed.date().isoformat()
            points[day] = float(record.get("to_score") or points.get(day) or 0.0)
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
