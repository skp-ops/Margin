"""Achievement catalog progress and the grouped achievement payload."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.learner.achievements import (  # noqa: E402
    ACHIEVEMENTS,
    HIDDEN_ACHIEVEMENTS,
    SERIES,
)
from workbench.learner.profile import LearnerProfile  # noqa: E402


def achievement_rows(view: dict) -> dict[str, dict]:
    return {item["id"]: item for item in view["achievements"]}


class AchievementCatalogTests(unittest.TestCase):
    def test_catalog_matches_the_product_table(self):
        self.assertEqual(len(SERIES), 15)
        self.assertEqual(len(HIDDEN_ACHIEVEMENTS), 11)
        self.assertEqual(len(ACHIEVEMENTS), 124)
        self.assertEqual(
            [row["category"] for row in SERIES],
            [
                "深耕阅海",
                "深耕阅海",
                "深耕阅海",
                "深耕阅海",
                "深耕阅海",
                "深耕阅海",
                "百炼成钢",
                "百炼成钢",
                "百炼成钢",
                "遗忘对抗",
                "遗忘对抗",
                "遗忘对抗",
                "自律成习",
                "自律成习",
                "巅峰里程",
            ],
        )
        reading = next(row for row in SERIES if row["id"] == "reading_volume")
        self.assertEqual(
            [target for target, _title in reading["tiers"]],
            [1, 3, 5, 10, 20, 50, 100, 150, 200, 500],
        )
        self.assertEqual(reading["tiers"][0][1], "初窥门径")
        self.assertEqual(reading["tiers"][-1][1], "精读宗师")
        level = next(row for row in SERIES if row["id"] == "level")
        self.assertEqual(level["tiers"][-1], (999, "至臻殿堂"))

    def test_hidden_achievements_are_one_off_and_named(self):
        names = {row["name"] for row in HIDDEN_ACHIEVEMENTS}
        self.assertIn("零失误通关", names)
        self.assertIn("深夜灯火", names)
        self.assertIn("周末学者", names)
        self.assertIn("久别重逢", names)
        self.assertIn("死磕到底", names)
        self.assertIn("硬核首秀", names)
        self.assertIn("长篇巨制", names)
        self.assertIn("二十连击", names)
        self.assertIn("秒速破局", names)
        self.assertIn("岁月刻度", names)
        for row in HIDDEN_ACHIEVEMENTS:
            self.assertEqual(row["target"] >= 1, True)
            self.assertTrue(row["display"])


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
                    "series",
                    "category",
                    "type",
                    "tier",
                    "metric",
                    "hidden",
                ):
                    self.assertIn(field, row)
                self.assertIsInstance(row["current"], int)
                self.assertIsInstance(row["target"], int)
                self.assertGreaterEqual(row["current"], 0)
                self.assertGreaterEqual(row["target"], 1)
                self.assertLessEqual(row["current"], row["target"])
                self.assertGreaterEqual(row["progress"], 0)
                self.assertLessEqual(row["progress"], 1)

            first = by_id["reading_volume_1"]
            self.assertTrue(first["unlocked"])
            self.assertTrue(first["unlocked_at"])
            self.assertEqual(first["title"], "初窥门径")
            self.assertEqual(first["series"], "精读里程")
            self.assertEqual(first["current"], first["target"])
            self.assertEqual(first["progress"], 1)

            locked = by_id["reading_volume_10"]
            self.assertFalse(locked["unlocked"])
            self.assertLess(locked["current"], locked["target"])
            self.assertEqual(locked["current"], 1)
            self.assertEqual(locked["target"], 10)
            self.assertAlmostEqual(locked["progress"], 0.1)

            series = {
                item["id"]: item for item in view["achievement_series"]
            }
            reading = series["reading_volume"]
            self.assertEqual(reading["unlocked"], 1)
            self.assertEqual(reading["total"], 10)
            self.assertEqual(reading["next_target"], 3)
            self.assertEqual(reading["next_title"], "循序渐进")
            self.assertEqual(reading["highest_title"], "初窥门径")

    def test_counter_achievement_progress_tracks_answer_correct(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            profile.apply_events(
                [
                    {"key": "answer:1", "source": "answer_correct"},
                    {"key": "answer:2", "source": "answer_correct"},
                ]
            )
            by_id = achievement_rows(profile.view())
            exercises = by_id["precise_answers_10"]
            self.assertFalse(exercises["unlocked"])
            self.assertEqual(exercises["current"], 2)
            self.assertEqual(exercises["target"], 10)
            self.assertAlmostEqual(exercises["progress"], 0.2)
            # The same counter feeds the next tier.
            self.assertEqual(by_id["precise_answers_50"]["current"], 2)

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

    def test_hidden_achievement_is_masked_until_unlocked(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            by_id = achievement_rows(profile.view())
            hidden = by_id["hidden_perfect_quiz"]
            self.assertTrue(hidden["hidden"])
            self.assertTrue(hidden["secret"])
            self.assertEqual(hidden["title"], "？？？")
            self.assertEqual(hidden["description"], "隐藏成就，达成后揭晓。")
            self.assertEqual(hidden["current"], 0)
            self.assertEqual(hidden["display"], "")

            profile.apply_events(
                [{"key": "perfect:a", "source": "perfect_quiz"}]
            )
            unlocked = achievement_rows(profile.view())["hidden_perfect_quiz"]
            self.assertTrue(unlocked["unlocked"])
            self.assertFalse(unlocked["secret"])
            self.assertEqual(unlocked["title"], "零失误通关")
            self.assertEqual(unlocked["display"], "弹无虚发")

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
            self.assertEqual(
                len(profile.view(context=None)["achievements"]), len(ACHIEVEMENTS)
            )
            self.assertEqual(len(view["achievement_categories"]), 6)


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
        # Categories and series are grouped, not one flat wall of cards.
        self.assertIn("achievement-category-section", self.levels_js)
        self.assertIn("achievement-series-section", self.levels_js)
        self.assertIn("data-achievement-category-filter", self.levels_js)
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
