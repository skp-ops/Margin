"""End-to-end achievability: every tier and every hidden milestone is reachable."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from contract_support import PendingRequirementTestCase  # noqa: E402

import workbench.learner.xp as xp  # noqa: E402
from workbench.learner.achievements import (  # noqa: E402
    ACHIEVEMENTS,
    ACHIEVEMENT_BY_ID,
    SERIES,
)
from workbench.learner.levels import xp_for_level  # noqa: E402
from workbench.learner.profile import LearnerProfile  # noqa: E402


def unlocked_ids(profile: LearnerProfile, context: dict | None = None) -> set[str]:
    return {
        row["id"]
        for row in profile.view(context=context)["achievements"]
        if row["unlocked"]
    }


class _Notebook:
    def __init__(self, mastered: int = 0):
        self.mastered = mastered

    def summary(self) -> dict:
        return {
            "items": 0,
            "mastered": 0,
            "mastered_total": self.mastered,
            "patterns": 0,
        }


class _Stats:
    def __init__(self, streak: int = 0):
        self.value = streak

    def streak(self) -> int:
        return self.value


class _Plan:
    def today(self, day: str):
        return None


class _LearningState:
    def __init__(
        self,
        *,
        reading: float = 0.0,
        attempts: list[dict] | None = None,
        practice_total: int = 1,
    ):
        self.reading = reading
        self.practice_total = practice_total
        self.attempts = attempts or []

    def article_progress(self, article_uid: str) -> dict:
        return {
            "reading_percent": self.reading,
            "practice_total": self.practice_total,
        }

    def attempt_summary(self, article_uid: str) -> dict:
        choice = [row for row in self.attempts if row["exercise_type"] == "choice"]
        return {
            "attempted": len(self.attempts),
            "choice_attempted": len(choice),
            "choice_first_correct": sum(1 for row in choice if row["correct"]),
        }

    def first_attempts(self, article_uid: str) -> list[dict]:
        return list(self.attempts)


def xp_context_for(
    profile: LearnerProfile,
    *,
    attempts: list[dict] | None = None,
    reading: float = 0.0,
    category: str = "English / Science",
    word_count: int = 800,
    score: float = 1000.0,
    mastery: int = 0,
    streak: int = 0,
    choice_count: int = 0,
    plan: _Plan | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        profile=profile,
        notebook=_Notebook(mastery),
        stats=_Stats(streak),
        learning_state=_LearningState(
            reading=reading,
            attempts=attempts,
        ),
        plan=plan or _Plan(),
        article_index={
            "a1": {
                "title": "Achievement Article",
                "category": category,
                "word_count": word_count,
                "exercise_count": choice_count or 1,
                "exercise_types": {"choice": choice_count} if choice_count else {},
            }
        },
        difficulty={"a1": {"score": score}},
    )


def attempt_event(
    index: int,
    *,
    correct: bool = True,
    prior_wrong_count: int = 0,
    elapsed_ms: int = 5000,
) -> dict:
    return {
        "event": {
            "op_id": f"op-{index}",
            "article_uid": "a1",
            "exercise_id": f"exercise-{index}",
            "exercise_type": "choice",
            "correct": correct,
            "prompt": "",
            "occurred_at": "2026-12-11T08:00:00+00:00",
            "local_date": "2026-12-11",
            "timezone": "UTC",
            "source": "workbench",
            "elapsed_ms": elapsed_ms,
        },
        "first_attempt": index == 1,
        "previously_wrong": prior_wrong_count > 0,
        "prior_wrong_count": prior_wrong_count,
    }


class TierReachabilityTests(unittest.TestCase):
    """Every series can reach its final tier through counters or context."""

    def _counter_profile(self, source: str, count: int) -> LearnerProfile:
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        profile.apply_events(
            [
                {"key": f"{source}:{index}", "source": source}
                for index in range(count)
            ]
        )
        return profile

    def test_counter_series_reach_their_last_tier(self):
        cases = [
            ("reading_volume", "article_complete", 500),
            ("hard_reading", "hard_article", 500),
            ("long_sentence", "long_sentence", 500),
            ("precise_answers", "answer_correct", 2000),
            ("redo_mine", "redo_correct", 500),
            ("pattern_output", "pattern_output", 200),
            ("memory_review", "review", 200),
            ("memory_retest", "retest", 500),
            ("reread", "reread", 500),
            ("plan", "plan_complete", 1000),
        ]
        for series_id, source, count in cases:
            with self.subTest(series=series_id):
                profile = self._counter_profile(source, count)
                final = [
                    row
                    for row in ACHIEVEMENTS
                    if row["series_id"] == series_id
                ][-1]
                self.assertIn(final["id"], unlocked_ids(profile))

    def test_context_series_reach_their_last_tier(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        profile.apply_events(
            [{"key": "context:1", "source": "review"}],
            context={"streak_days": 1000, "mastered_vocab": 10000},
        )
        ids = unlocked_ids(
            profile, {"streak_days": 1000, "mastered_vocab": 10000}
        )
        self.assertIn("streak_1000", ids)
        self.assertIn("vocab_mastered_10000", ids)

    def test_topic_and_full_chain_series_reach_their_last_tier(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        topics = [
            "Science",
            "Culture",
            "Politics",
            "Technology",
            "Health",
            "Economy",
            "Education",
            "Environment",
            "Sports",
        ]
        rows = [
            {
                "uid": f"topic-{index}",
                "completed_at": "2026-01-01T08:00:00+00:00",
                "topic": topic,
            }
            for index, topic in enumerate(topics)
        ]
        rows.extend(
            {
                "uid": f"chain-{index}",
                "completed_at": "2026-01-02T08:00:00+00:00",
                "imitation_passed_at": "2026-01-03T08:00:00+00:00",
                "last_retest_at": "2026-01-04T08:00:00+00:00",
            }
            for index in range(500)
        )
        profile.apply_events([], article_updates=rows)
        ids = unlocked_ids(profile)
        self.assertIn("topic_breadth_9", ids)
        self.assertIn("full_chain_500", ids)

    def test_level_series_reaches_999(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        profile.apply_events(
            [
                {
                    "key": "level:boost",
                    "source": "achievement",
                    "amount": xp_for_level(999),
                }
            ]
        )
        self.assertIn("level_999", unlocked_ids(profile))

    def test_catalog_metrics_are_known(self):
        known = {
            "article_complete",
            "hard_article",
            "topics",
            "full_chain",
            "long_sentence",
            "mastered_vocab",
            "answer_correct",
            "redo_correct",
            "pattern_output",
            "review",
            "retest",
            "reread",
            "plan_complete",
            "streak_days",
            "level",
            "perfect_quiz",
            "late_night",
            "morning_plan",
            "weekend_streak",
            "returning_reader",
            "stubborn_correct",
            "hard_first",
            "long_article",
            "max_answer_streak",
            "fast_perfect",
            "festival_reading",
        }
        for row in ACHIEVEMENTS:
            self.assertIn(row["metric"], known, row["id"])


class HiddenAchievementReachabilityTests(unittest.TestCase):
    def test_perfect_and_fast_quiz_are_awarded_on_completion(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(
            profile,
            reading=100.0,
            attempts=[
                {
                    "exercise_type": "choice",
                    "correct": True,
                    "elapsed_ms": 3500,
                }
            ],
        )
        result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_perfect_quiz", ids)
        self.assertIn("hidden_fast_perfect", ids)

    def test_partial_choice_set_does_not_count_as_perfect(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(
            profile,
            reading=100.0,
            choice_count=3,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 3000}
            ],
        )
        result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertNotIn("hidden_perfect_quiz", ids)

    def test_full_choice_set_can_be_perfect(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(
            profile,
            reading=100.0,
            choice_count=3,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 3000},
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 4000},
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 5000},
            ],
        )
        result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_perfect_quiz", ids)
        self.assertIn("hidden_fast_perfect", ids)

    def test_late_night_and_festival_use_the_local_clock(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(
            profile,
            reading=100.0,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 5000}
            ],
        )
        moment = datetime(2026, 2, 17, 2, 30).astimezone()
        with patch.object(xp, "local_moment", return_value=moment):
            result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_late_night", ids)
        self.assertIn("hidden_festival", ids)

    def test_new_year_day_counts_as_festival(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(
            profile,
            reading=100.0,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 5000}
            ],
        )
        moment = datetime(2027, 1, 1, 12, 0).astimezone()
        with patch.object(xp, "local_moment", return_value=moment):
            result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_festival", ids)

    def test_four_consecutive_weekends_unlock_the_hidden_scholar(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        dates = [
            "2026-11-21",
            "2026-11-22",
            "2026-11-28",
            "2026-11-29",
            "2026-12-05",
            "2026-12-06",
            "2026-12-12",
        ]
        profile.apply_events(
            [],
            article_updates=[
                {
                    "uid": f"weekend-{day}",
                    "completed_at": f"{day}T08:00:00+00:00",
                    "completed_local_date": day,
                }
                for day in dates
            ],
        )
        ctx = xp_context_for(
            profile,
            reading=100.0,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 5000}
            ],
        )
        moment = datetime(2026, 12, 13, 9, 0).astimezone()
        with patch.object(xp, "local_moment", return_value=moment):
            result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_weekend_scholar", ids)

    def test_returning_after_thirty_days(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        profile._profile["last_activity_at"] = (
            datetime.now(timezone.utc) - timedelta(days=40)
        ).isoformat()
        ctx = xp_context_for(
            profile,
            reading=100.0,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 5000}
            ],
        )
        result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_returning", ids)

    def test_hard_first_and_long_article(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(
            profile,
            reading=100.0,
            word_count=3200,
            score=2000.0,
            attempts=[
                {"exercise_type": "choice", "correct": True, "elapsed_ms": 5000}
            ],
        )
        result = xp.xp_for_article_progress(ctx, {"article_uid": "a1"})
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_hard_first", ids)
        self.assertIn("hidden_long_article", ids)

    def test_stubborn_attempt_path(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(profile)
        result = xp.xp_for_attempt_result(
            ctx, attempt_event(1, prior_wrong_count=3)
        )
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_stubborn", ids)

    def test_twenty_answer_streak(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        ctx = xp_context_for(profile)
        for index in range(1, 21):
            xp.xp_for_attempt_result(ctx, attempt_event(index))
        self.assertIn("hidden_answer_streak", unlocked_ids(profile))

    def test_morning_plan(self):
        profile = LearnerProfile(Path(tempfile.mkdtemp()))
        for index in range(7):
            profile.apply_events(
                [{"key": f"warmup:{index}", "source": "review"}]
            )
        plan = _Plan()
        plan.today = lambda day: {
            "session_id": "plan-1",
            "status": "completed",
            "local_date": "2026-12-11",
        }
        ctx = xp_context_for(profile, plan=plan, streak=1)
        with patch.object(
            xp, "local_moment", return_value=datetime(2026, 12, 11, 7, 0).astimezone()
        ):
            result = xp.apply_xp_events(
                ctx,
                [{"key": "morning:review", "source": "review"}],
                local_dates=["2026-12-11"],
            )
        ids = {item["id"] for item in result["achievements"]}
        self.assertIn("hidden_morning_plan", ids)


class AchievementHttpTests(PendingRequirementTestCase):
    """The real HTTP flow must unlock the catalog, not just unit-level events."""

    def _sync_completion(self) -> dict:
        article_id = self.workbench.article_id
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        operations = [
            {
                "op_id": "achievement-progress",
                "type": "article_progress",
                "payload": {
                    "article_uid": article_id,
                    "reading_percent": 100,
                    "practice_done": 1,
                    "practice_total": 1,
                    "occurred_at": now,
                    "last_studied_at": now,
                },
            },
            {
                "op_id": "achievement-attempt",
                "type": "attempt",
                "payload": {
                    "article_uid": article_id,
                    "exercise_id": "exercise-1",
                    "exercise_type": "choice",
                    "correct": True,
                    "prompt": "政策的初始目标是什么？",
                    "occurred_at": now,
                    "local_date": now[:10],
                    "timezone": "UTC",
                    "source": "workbench",
                    "elapsed_ms": 3000,
                },
            },
        ]
        result = self.workbench.request(
            "POST", "/api/state/sync", {"operations": operations}
        )
        self.assert_status(result, 200)
        return result.payload

    def test_completion_unlocks_reading_and_quiz_hidden_achievements(self):
        with patch(
            "workbench.learner.xp.local_moment",
            return_value=datetime(2026, 12, 11, 12, 0).astimezone(),
        ):
            synced = self._sync_completion()
        unlocked = {item["id"] for item in synced["xp"]["achievements"]}
        self.assertIn("reading_volume_1", unlocked)
        self.assertIn("hidden_perfect_quiz", unlocked)
        self.assertIn("hidden_fast_perfect", unlocked)

        profile = self.workbench.request("GET", "/api/profile").payload["profile"]
        self.assertEqual(profile["achievement_totals"]["tiers"], len(ACHIEVEMENTS))
        self.assertEqual(profile["achievement_totals"]["unlocked_tiers"], 3)
        self.assertEqual(len(profile["achievement_categories"]), 6)
        series = {item["id"]: item for item in profile["achievement_series"]}
        self.assertEqual(series["reading_volume"]["unlocked"], 1)
        self.assertEqual(series["reading_volume"]["next_target"], 3)

        row = next(
            item
            for item in profile["achievements"]
            if item["id"] == "reading_volume_1"
        )
        self.assertTrue(row["unlocked"])
        self.assertEqual(row["title"], "初窥门径")

    def test_long_sentence_collection_unlocks_the_feature_tier(self):
        sentence = (
            "Notwithstanding the visible risk, the policy was designed to "
            "mitigate a problem that no single agency could address alone."
        )
        result = self.workbench.request(
            "POST",
            "/api/notebook/patterns",
            {
                "pattern": "Notwithstanding __X__, __Y__",
                "source_sentence": sentence,
                "source_article_id": self.workbench.article_id,
            },
        )
        self.assert_status(result, 201)
        unlocked = {item["id"] for item in result.payload["xp"]["achievements"]}
        self.assertIn("long_sentence_1", unlocked)
        profile = self.workbench.request("GET", "/api/profile").payload["profile"]
        self.assertGreaterEqual(profile["counters"]["long_sentence"], 1)

    def test_long_annotation_counts_as_dissection(self):
        sentence = (
            "The policy was designed to mitigate a visible risk. "
            "A careful reader notices how the argument changes direction."
        )
        result = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_id,
                "paragraph_index": 0,
                "quote": sentence,
                "start_offset": 0,
                "end_offset": len(sentence),
                "text_kind": "en",
                "color": "argument",
                "note": "拆解主句与让步从句。",
            },
        )
        self.assert_status(result, 201)
        unlocked = {item["id"] for item in result.payload["xp"]["achievements"]}
        self.assertIn("long_sentence_1", unlocked)


class LegacyCatalogMigrationTests(unittest.TestCase):
    def test_schema_three_achievement_ids_translate_to_tiers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "learning").mkdir()
            old = {
                "version": 3,
                "xp": 500,
                "ability": 1200,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
                "last_activity_at": "2026-01-01T00:00:00+00:00",
                "award_keys": {},
                "daily": {},
                "articles": {},
                "achievements": {
                    "first_article": "2026-01-02T00:00:00+00:00",
                    "articles_10": "2026-01-03T00:00:00+00:00",
                    "streak_7": "2026-01-04T00:00:00+00:00",
                },
                "counters": {"article_complete": 12},
                "level_ups": [],
                "migration": {},
            }
            (root / "learning" / "profile.json").write_text(
                json.dumps(old), encoding="utf-8"
            )
            profile = LearnerProfile(root)
            ids = unlocked_ids(profile)
            self.assertIn("reading_volume_1", ids)
            self.assertIn("reading_volume_10", ids)
            self.assertIn("streak_7", ids)
            self.assertEqual(
                profile.view()["achievement_totals"]["unlocked_tiers"], 5
            )


if __name__ == "__main__":
    unittest.main()
