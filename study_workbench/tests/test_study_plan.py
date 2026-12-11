from __future__ import annotations

import gc
import sys
import tempfile
import time
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.learner.plan import TodayPlanManager, build_plan_tasks  # noqa: E402


def article(article_id: str, title: str, exercises: int = 10) -> dict:
    return {
        "id": article_id,
        "title": title,
        "exercise_count": exercises,
        "modified_at": "2026-12-08T08:00:00+00:00",
        "difficulty_score": 1500,
    }


class PlanBuilderTests(unittest.TestCase):
    def test_empty_library_returns_one_first_article_task(self):
        tasks = build_plan_tasks(
            articles=[],
            progress={},
            due_vocab=[],
            due_vocab_total=0,
            patterns=[],
            target_minutes=20,
            goal="balanced",
        )
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["kind"], "first_article")
        self.assertEqual(tasks[0]["action"]["type"], "new_analysis")

    def test_combo_plan_avoids_duplicate_articles_and_fits_target(self):
        articles = [
            article("a1", "Current article"),
            article("a2", "Weak article"),
            article("a3", "Another article"),
        ]
        progress = {
            "a1": {
                "reading": 40,
                "practice": 2,
                "practiceTotal": 10,
                "lastStudiedAt": "2026-12-08T08:00:00Z",
                "wrongExerciseIds": [],
                "practiceAttempts": [],
            },
            "a2": {
                "reading": 20,
                "practice": 1,
                "practiceTotal": 10,
                "lastStudiedAt": "2026-12-07T08:00:00Z",
                "wrongExerciseIds": ["ex-1", "ex-2"],
                "practiceAttempts": [
                    {
                        "id": "ex-2",
                        "type": "choice",
                        "correct": False,
                        "prompt": "What does the writer imply?",
                        "at": "2026-12-07T08:00:00Z",
                    }
                ],
            },
        }
        tasks = build_plan_tasks(
            articles=articles,
            progress=progress,
            due_vocab=[
                {"term": "one"},
                {"term": "two"},
                {"term": "three"},
            ],
            due_vocab_total=3,
            patterns=[{"id": "p1", "pattern": "It is __ that __", "mastered": False}],
            target_minutes=20,
            goal="balanced",
        )
        kinds = {task["kind"] for task in tasks}
        self.assertIn("vocab_review", kinds)
        self.assertIn("reading", kinds)
        self.assertIn("weak_practice", kinds)
        self.assertIn("pattern_production", kinds)
        article_targets = {
            task["target"].get("article_id")
            for task in tasks
            if task["target"].get("article_id")
        }
        self.assertEqual(len(article_targets), len(
            [
                task
                for task in tasks
                if task["target"].get("article_id")
            ]
        ))
        self.assertLessEqual(
            sum(task["estimated_minutes"] for task in tasks),
            23,
        )

    def test_500_articles_build_without_article_file_reads(self):
        articles = [
            article(f"a{index}", f"Article {index}")
            for index in range(500)
        ]
        progress = {
            f"a{index}": {
                "reading": index % 100,
                "practice": index % 8,
                "practiceTotal": 10,
                "wrongExerciseIds": ["ex-1"] if index % 17 == 0 else [],
                "practiceAttempts": [],
            }
            for index in range(0, 500, 2)
        }
        started = time.perf_counter()
        tasks = build_plan_tasks(
            articles=articles,
            progress=progress,
            due_vocab=[{"term": "due"}],
            due_vocab_total=8,
            patterns=[],
            target_minutes=20,
            goal="balanced",
        )
        elapsed = time.perf_counter() - started
        self.assertTrue(tasks)
        self.assertLess(elapsed, 0.3)


class TodayPlanManagerTests(unittest.TestCase):
    def test_session_is_idempotent_and_completion_is_repeatable(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = TodayPlanManager(Path(temporary))
            tasks = [
                {
                    "id": "task-1",
                    "kind": "reading",
                    "title": "Read",
                    "estimated_minutes": 10,
                    "priority": 0.8,
                    "reason": "test",
                    "target": {"article_id": "a1"},
                    "action": {"type": "open_article", "route": "#/study/a1"},
                }
            ]
            first = manager.ensure_day(
                local_date="2026-12-08",
                timezone_name="Asia/Shanghai",
                tasks=tasks,
                target_minutes=20,
                goal="balanced",
            )
            second = manager.ensure_day(
                local_date="2026-12-08",
                timezone_name="Asia/Shanghai",
                tasks=tasks,
                target_minutes=20,
                goal="balanced",
            )
            self.assertEqual(first["session_id"], second["session_id"])
            self.assertEqual(len(second["tasks"]), 1)
            started = manager.start(first["session_id"])
            self.assertEqual(started["status"], "active")
            completed, duplicate = manager.complete_task(
                first["session_id"],
                "task-1",
                actual_minutes=25,
            )
            self.assertFalse(duplicate)
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(completed["actual_minutes"], 25)
            self.assertTrue(completed["adjustment_suggestion"])
            repeated, duplicate = manager.complete_task(
                first["session_id"],
                "task-1",
                actual_minutes=1,
            )
            self.assertTrue(duplicate)
            self.assertEqual(repeated["actual_minutes"], 25)
            gc.collect()

    def test_preferences_are_persisted_and_validated(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = TodayPlanManager(Path(temporary))
            updated = manager.update_preferences(
                {"daily_minutes": 35, "goal": "output"}
            )
            self.assertEqual(updated["daily_minutes"], 35)
            self.assertEqual(manager.preferences()["goal"], "output")
            gc.collect()


if __name__ == "__main__":
    unittest.main()
