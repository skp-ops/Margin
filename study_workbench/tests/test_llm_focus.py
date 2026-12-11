"""Tests for the learner focus presets (spec 5 / appendix A.3, 需求四)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.llm.focus import (  # noqa: E402
    FOCUS_PRESETS,
    FOCUS_WRAPPER,
    MAX_FOCUS_PRESETS,
    build_focus_hint,
    focus_preset_block,
    normalize_focus_presets,
)
from workbench.llm.prompts import build_system_prompt, build_user_prompt  # noqa: E402


class FocusPresetCatalogTests(unittest.TestCase):
    def test_all_eight_presets_carry_the_expected_fields(self):
        expected_ids = [
            "kaoyan",
            "ielts_reading",
            "cet4",
            "cet6",
            "toefl",
            "academic_writing",
            "business",
            "spoken",
        ]
        self.assertEqual([preset["id"] for preset in FOCUS_PRESETS], expected_ids)
        for preset in FOCUS_PRESETS:
            for field in ("id", "label", "description", "block"):
                self.assertIn(field, preset)
                self.assertTrue(str(preset[field]).strip(), preset["id"])
            self.assertIn(f"[{preset['label']} · {preset['id']}]", preset["block"])
            self.assertIn("- Vocabulary:", preset["block"])
            self.assertIn("- Exercises:", preset["block"])
            self.assertIn("- Explanations:", preset["block"])

    def test_expected_labels(self):
        labels = {preset["id"]: preset["label"] for preset in FOCUS_PRESETS}
        self.assertEqual(labels["kaoyan"], "考研英语")
        self.assertEqual(labels["ielts_reading"], "雅思阅读")
        self.assertEqual(labels["cet4"], "大学英语四级")
        self.assertEqual(labels["cet6"], "大学英语六级")
        self.assertEqual(labels["toefl"], "托福阅读")
        self.assertEqual(labels["academic_writing"], "学术写作")
        self.assertEqual(labels["business"], "职场商务")
        self.assertEqual(labels["spoken"], "口语表达")


class NormalizeFocusPresetsTests(unittest.TestCase):
    def test_non_list_input_is_empty(self):
        for value in (None, "kaoyan", 3, {"id": "kaoyan"}):
            with self.subTest(value=value):
                self.assertEqual(normalize_focus_presets(value), ([], []))

    def test_duplicates_are_removed_keeping_first_order(self):
        ids, warnings = normalize_focus_presets(["cet6", "kaoyan", "cet6", "cet6"])
        self.assertEqual(ids, ["cet6", "kaoyan"])
        self.assertEqual(warnings, [])

    def test_empty_strings_are_ignored(self):
        ids, warnings = normalize_focus_presets(["", "kaoyan", "  ", "toefl"])
        self.assertEqual(ids, ["kaoyan", "toefl"])
        self.assertEqual(warnings, [])

    def test_unknown_ids_are_ignored_with_a_warning(self):
        ids, warnings = normalize_focus_presets(["kaoyan", "gre", "kaoyan"])
        self.assertEqual(ids, ["kaoyan"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("gre", warnings[0])

    def test_more_than_three_presets_keep_the_first_three_and_warn(self):
        ids, warnings = normalize_focus_presets(
            ["kaoyan", "toefl", "cet4", "business", "spoken"]
        )
        self.assertEqual(ids, ["kaoyan", "toefl", "cet4"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("business", warnings[0])
        self.assertIn("spoken", warnings[0])


class FocusPresetBlockTests(unittest.TestCase):
    def test_block_wraps_selected_presets_in_selection_order(self):
        block = focus_preset_block(["ielts_reading", "kaoyan"])
        self.assertIn(FOCUS_WRAPPER, block)
        self.assertLess(block.index("ielts_reading"), block.index("kaoyan"))

    def test_empty_selection_returns_empty_string(self):
        self.assertEqual(focus_preset_block(None), "")
        self.assertEqual(focus_preset_block([]), "")
        self.assertEqual(focus_preset_block(["unknown"]), "")

    def test_wrapper_contains_the_priority_rule(self):
        self.assertIn("custom text > earlier preset > later preset", FOCUS_WRAPPER)
        self.assertIn("EXTRA LEARNING FOCUS", FOCUS_WRAPPER)


class BuildFocusHintTests(unittest.TestCase):
    def test_presets_produce_wrapper_and_blocks(self):
        hint = build_focus_hint(["kaoyan"])
        self.assertTrue(hint.startswith(FOCUS_WRAPPER))
        self.assertIn("[考研英语 · kaoyan]", hint)

    def test_custom_focus_is_appended_after_presets(self):
        hint = build_focus_hint(["kaoyan"], custom_focus="多讲让步与转折句式")
        self.assertIn("Custom focus: 多讲让步与转折句式", hint)
        self.assertGreater(
            hint.index("[考研英语 · kaoyan]"),
            hint.index("EXTRA LEARNING FOCUS"),
        )
        self.assertGreater(
            hint.index("Custom focus:"),
            hint.index("[考研英语 · kaoyan]"),
        )

    def test_custom_focus_alone_still_renders(self):
        hint = build_focus_hint(None, custom_focus="只练推断题")
        self.assertEqual(hint, "Custom focus: 只练推断题")

    def test_both_empty_returns_empty_string(self):
        self.assertEqual(build_focus_hint(None, ""), "")
        self.assertEqual(build_focus_hint([], "  "), "")

    def test_unknown_ids_do_not_break_the_hint(self):
        hint = build_focus_hint(["kaoyan", "made-up-exam"])
        self.assertIn("[考研英语 · kaoyan]", hint)
        self.assertNotIn("made-up-exam", hint)


class Rule15Tests(unittest.TestCase):
    def test_rule_15_uses_focus_preset_gating(self):
        for depth in ("basic", "standard", "advanced"):
            with self.subTest(depth=depth):
                prompt = build_system_prompt(depth)
                self.assertIn("standardized tests", prompt)
                self.assertIn("focus preset", prompt)
                self.assertNotIn("Never mention IELTS", prompt)

    def test_preset_selection_injects_exam_guidance_into_user_prompt(self):
        prompt = build_user_prompt(
            "This is a complete sentence with useful analysis. " * 20,
            focus_presets=["ielts_reading"],
        )
        self.assertIn("True/False/Not Given", prompt)
        self.assertIn("[雅思阅读 · ielts_reading]", prompt)

    def test_no_preset_means_no_exam_guidance(self):
        prompt = build_user_prompt(
            "This is a complete sentence with useful analysis. " * 20,
        )
        self.assertNotIn("True/False/Not Given", prompt)
        self.assertNotIn("考研高频", prompt)


class MaxPresetConstantTests(unittest.TestCase):
    def test_max_focus_presets_is_three(self):
        self.assertEqual(MAX_FOCUS_PRESETS, 3)


if __name__ == "__main__":
    unittest.main()
