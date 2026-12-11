"""Achievement progress payload and the achievements summary/dialog surfaces."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.learner.profile import ACHIEVEMENTS, LearnerProfile  # noqa: E402


def achievement_rows(view: dict) -> dict[str, dict]:
    return {item["id"]: item for item in view["achievements"]}


class AchievementProgressTests(unittest.TestCase):
    def test_unlocked_achievement_reports_full_progress(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            profile.apply_events(
                [{"key": "article:first", "source": "article_complete", "amount": 30}]
            )
            view = profile.view()
            by_id = achievement_rows(view)

            self.assertEqual(len(view["achievements"]), len(ACHIEVEMENTS))
            for row in view["achievements"]:
                for field in (
                    "id",
                    "title",
                    "description",
                    "xp",
                    "unlocked",
                    "unlocked_at",
                    "current",
                    "target",
                    "progress",
                ):
                    self.assertIn(field, row)
                self.assertIsInstance(row["current"], int)
                self.assertIsInstance(row["target"], int)
                self.assertGreaterEqual(row["current"], 0)
                self.assertGreaterEqual(row["target"], 1)
                self.assertLessEqual(row["current"], row["target"])
                self.assertGreaterEqual(row["progress"], 0)
                self.assertLessEqual(row["progress"], 1)

            first = by_id["first_article"]
            self.assertTrue(first["unlocked"])
            self.assertTrue(first["unlocked_at"])
            self.assertEqual(first["current"], first["target"])
            self.assertEqual(first["progress"], 1)

            locked = by_id["articles_10"]
            self.assertFalse(locked["unlocked"])
            self.assertLess(locked["current"], locked["target"])
            self.assertEqual(locked["current"], 1)
            self.assertEqual(locked["target"], 10)
            self.assertAlmostEqual(locked["progress"], 0.1)

    def test_counter_achievement_progress_tracks_events(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            profile.apply_events(
                [
                    {"key": "exercise:a:1", "source": "exercise_first_correct"},
                    {"key": "exercise:a:2", "source": "exercise_first_correct"},
                ]
            )
            by_id = achievement_rows(profile.view())
            exercises = by_id["exercises_100"]
            self.assertFalse(exercises["unlocked"])
            self.assertEqual(exercises["current"], 2)
            self.assertEqual(exercises["target"], 100)
            self.assertAlmostEqual(exercises["progress"], 0.02)
            # The same counter feeds the 500-question achievement.
            self.assertEqual(by_id["exercises_500"]["current"], 2)

    def test_streak_context_is_used_and_optional(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            without_context = profile.view()
            self.assertFalse(achievement_rows(without_context)["streak_7"]["unlocked"])
            self.assertEqual(achievement_rows(without_context)["streak_7"]["current"], 0)

            profile.apply_events(
                [{"key": "review:streak", "source": "review"}],
                context={"streak_days": 7},
            )
            view = profile.view(context={"streak_days": 7})
            streak = achievement_rows(view)["streak_7"]
            self.assertTrue(streak["unlocked"])
            self.assertEqual(streak["current"], streak["target"])
            self.assertEqual(streak["progress"], 1)

            partial = achievement_rows(profile.view(context={"streak_days": 3}))
            self.assertLessEqual(partial["streak_7"]["current"], 7)

    def test_view_without_context_keeps_working(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            view = profile.view()
            self.assertEqual(view["level"]["level"], 1)
            by_id = achievement_rows(view)
            self.assertEqual(by_id["level_10"]["current"], 1)
            self.assertFalse(by_id["level_10"]["unlocked"])
            self.assertEqual(by_id["streak_30"]["current"], 0)
            # A non-dict context must not break the payload either.
            self.assertEqual(len(profile.view(context=None)["achievements"]), len(ACHIEVEMENTS))


class AchievementSurfaceStaticTests(unittest.TestCase):
    def setUp(self):
        self.levels_js = (APP_DIR / "web" / "features" / "levels.js").read_text(
            encoding="utf-8"
        )
        self.center_js = (
            APP_DIR / "web" / "features" / "learning-center.js"
        ).read_text(encoding="utf-8")
        self.index_html = (APP_DIR / "web" / "index.html").read_text(
            encoding="utf-8"
        )

    def test_achievements_are_cards_and_expand_on_a_dedicated_page(self):
        self.assertIn("data-open-achievements", self.levels_js)
        self.assertIn("achievement-progress", self.levels_js)
        self.assertIn("achievement-card", self.levels_js)
        self.assertIn("role=\"progressbar\"", self.levels_js)
        self.assertIn("showAchievementsView", self.levels_js)
        self.assertIn("achievement-card-detail", self.levels_js)
        # The expandable surface is a real page, not a dialog.
        self.assertNotIn("achievementsDialog", self.levels_js)
        self.assertIn('id="achievementsView"', self.index_html)
        self.assertIn('id="achievementsPageGrid"', self.index_html)
        self.assertIn('id="achievementsBackToMap"', self.index_html)

    def test_learning_map_uses_fixed_narrative_and_separate_library_surfaces(self):
        self.assertIn("setLearningMapSurface", self.center_js)
        self.assertIn("setLearningLibraryTab", self.center_js)
        self.assertIn('data-learning-surface="overview"', self.index_html)
        self.assertIn('data-learning-library-tab="vocabulary"', self.index_html)
        self.assertIn("learning-command", self.index_html)
        self.assertIn("learning-diagnosis-section", self.index_html)
        self.assertNotIn("data-stats-layout-mode", self.index_html)
        self.assertNotIn("stats-drag-handle", self.index_html)


if __name__ == "__main__":
    unittest.main()
