"""Contracts for the workspace settings flow and the analysis volume controls.

These tests are intentionally static: they pin the wiring between the settings
dialog, the new close-reading dialog, the batch dialog, and the backend prompt
contract so a future refactor cannot silently re-couple analysis depth with the
number of active-practice exercises.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.llm.prompts import (
    MAX_EXERCISE_COUNT,
    MIN_EXERCISE_COUNT,
    SYSTEM_PROMPT_BY_DEPTH,
    build_user_prompt,
)


def read_web(relative: str) -> str:
    return (APP_DIR / "web" / relative).read_text(encoding="utf-8")


class SettingsAutoSaveContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = read_web("index.html")
        cls.settings_js = read_web("features/settings.js")
        cls.events_js = read_web("features/events.js")
        cls.runtime_js = read_web("core/runtime.js")

    def test_save_button_label_is_unified(self):
        self.assertIn('id="saveSettingsButton" type="submit">保存</button>', self.html)
        block = self.settings_js.split("function settingsSaveLabel", 1)[1]
        block = block.split("function settingsModelHasInput", 1)[0]
        self.assertIn('return "保存";', block)
        for legacy in ("保存文章库", "保存外观设置", "保存学习默认", "保存模型设置"):
            self.assertNotIn(legacy, self.html)
        # The old per-panel label map must be gone from the settings script.
        self.assertNotIn("settingsLibrary: \"保存文章库\"", self.settings_js)
        self.assertNotIn("settingsAppearance: \"保存外观设置\"", self.settings_js)

    def test_settings_auto_save_is_wired(self):
        self.assertIn('id="settingsAutoSaveStatus"', self.html)
        self.assertIn('role="status"', self.html)
        self.assertIn("window.autoSaveSettings", self.settings_js)
        self.assertIn("window.startSettingsAutoSave", self.settings_js)
        self.assertIn("window.scheduleSettingsAutoSave", self.settings_js)
        # A periodic check keeps saving a few seconds after the last edit.
        self.assertRegex(self.settings_js, r"setInterval\([\s\S]{0,400}?,\s*4000\)")
        self.assertIn(
            'addEventListener("input", () => window.scheduleSettingsAutoSave())',
            self.events_js,
        )
        self.assertIn(
            'addEventListener("change", () => window.scheduleSettingsAutoSave())',
            self.events_js,
        )
        self.assertIn("flushDirtySettings", self.events_js)
        # Auto-save must not close the dialog.
        auto_block = self.settings_js.split("window.autoSaveSettings", 1)[1]
        self.assertNotIn("closeDialog(", auto_block.split("window.startSettingsAutoSave", 1)[0])

    def test_save_validation_and_billing_short_circuits_respect_auto_mode(self):
        self.assertIn("if (auto) {\n            reportFailure(validationError);", self.settings_js)
        self.assertIn("if (auto) reportFailure(message);", self.settings_js)


class ExerciseLevelContractTests(unittest.TestCase):
    """The practice-volume UI is now a three-level (few/medium/many) contract.

    The backend still clamps a legacy exact `exercise_count` to the same
    5-40 range, but the frontend no longer edits an exact number: it sends
    `options.exercise_level` and lets the model decide the exact count.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.html = read_web("index.html")
        cls.runtime_js = read_web("core/runtime.js")
        cls.settings_js = read_web("features/settings.js")
        cls.events_js = read_web("features/events.js")
        cls.jobs_js = read_web("features/jobs-batches.js")

    def test_backend_exact_count_bounds_unchanged(self):
        self.assertEqual(MIN_EXERCISE_COUNT, 5)
        self.assertEqual(MAX_EXERCISE_COUNT, 40)

    def test_runtime_declares_exercise_levels(self):
        self.assertIn(
            'window.EXERCISE_LEVELS = Object.freeze(["few", "medium", "many"]);',
            self.runtime_js,
        )
        self.assertIn('window.DEFAULT_EXERCISE_LEVEL = "medium";', self.runtime_js)
        self.assertIn("window.EXERCISE_LEVEL_LABELS", self.runtime_js)
        self.assertIn("periodical_workbench_default_exercise_level_v1", self.runtime_js)

    def test_three_segmented_level_controls_keep_dialog_help_text(self):
        for control_id in (
            "exerciseLevelControl",
            "defaultExerciseLevelControl",
            "batchExerciseLevelControl",
        ):
            self.assertIn(f'id="{control_id}"', self.html)
        self.assertEqual(
            self.html.count("题数由模型按文章长度与考点密度决定"), 2
        )
        self.assertIn('role="radiogroup"', self.html)
        self.assertIn('aria-checked="true"', self.html)
        for level in ("few", "medium", "many"):
            self.assertEqual(
                self.html.count(f'data-level="{level}" role="radio"'), 3, level
            )

    def test_settings_exposes_level_helpers(self):
        self.assertIn("window.normalizeExerciseLevel", self.settings_js)
        self.assertIn("window.readExerciseLevel", self.settings_js)
        self.assertIn("window.setExerciseLevelPicker", self.settings_js)
        self.assertIn("window.syncExerciseLevelPickers", self.settings_js)

    def test_legacy_count_key_migration_maps_to_levels(self):
        block = self.settings_js.split("window.migrateDefaultExerciseLevel", 1)[1]
        self.assertIn("STORAGE.defaultExerciseCount", block)
        self.assertIn('count <= 10 ? "few" : count <= 18 ? "medium" : "many"', block)
        self.assertIn(
            "safeStorageRemove(localStorage, STORAGE.defaultExerciseCount)", block
        )

    def test_request_payloads_send_level_not_count(self):
        self.assertIn('exercise_level: readExerciseLevel("analysis")', self.settings_js)
        self.assertIn('focus_presets: readFocusPresets("analysis")', self.settings_js)
        self.assertIn("exercise_level:", self.jobs_js)
        self.assertIn("focus_presets:", self.jobs_js)
        self.assertNotIn("exercise_count:", self.settings_js)
        self.assertNotIn("exercise_count:", self.jobs_js)
        self.assertNotIn("data-exercise-picker", self.html)
        self.assertNotIn("data-exercise-preset", self.html)
        self.assertNotIn("window.readExerciseCount", self.settings_js)
        self.assertNotIn("window.setExerciseCountPicker", self.settings_js)


class DepthDetailContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.prompts_js = read_web("features/notebook-patterns.js")
        cls.html = read_web("index.html")

    def test_depth_help_no_longer_promises_fixed_exercise_counts(self):
        for depth in ("basic", "standard", "advanced"):
            block = SYSTEM_PROMPT_BY_DEPTH[depth]
            self.assertNotRegex(block.lower(), r"(?:about|exactly|~)\s*\d{1,2}\s+exercises")
            self.assertNotIn("16-18", block)
        self.assertNotRegex(self.prompts_js, r"(?:约\s*)?1[0-9]\s*道(?:选择|混合|产出)")
        self.assertNotIn("约 14 道混合练习", self.html)

    def test_depth_controls_detail_not_practice_volume(self):
        for depth in ("basic", "standard", "advanced"):
            block = SYSTEM_PROMPT_BY_DEPTH[depth]
            self.assertIn("ANALYSIS-DEPTH POLICY", block)
            # The backend prompt reflows text across line breaks; collapse
            # whitespace so the contract survives re-wrapping.
            flattened = " ".join(block.split())
            self.assertIn("explanation detail only", flattened)
            self.assertIn("never by this block", flattened)
        self.assertIn("举一反三", SYSTEM_PROMPT_BY_DEPTH["basic"])
        self.assertIn("举一反三", SYSTEM_PROMPT_BY_DEPTH["advanced"])
        prompt = build_user_prompt(
            "Sentence with useful analysis. " * 30, exercise_count=12
        )
        self.assertIn("transfer examples (举一反三)", prompt)


class DefaultsSyncContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.settings_js = read_web("features/settings.js")
        cls.jobs_js = read_web("features/jobs-batches.js")
        cls.notebook_js = read_web("features/notebook-patterns.js")

    def test_new_analysis_and_batch_reset_to_saved_defaults(self):
        analysis_block = self.settings_js.split("window.openAnalysisDialog", 1)[1]
        self.assertIn(
            'setExerciseLevelPicker("analysis", state.defaultExerciseLevel)',
            analysis_block,
        )
        self.assertIn("state.defaultAnalysisDepth", analysis_block)
        batch_block = self.jobs_js.split("window.openBatchDialog", 1)[1]
        self.assertIn(
            'window.setExerciseLevelPicker("batch", state.defaultExerciseLevel)',
            batch_block,
        )
        self.assertIn("state.defaultAnalysisDepth", batch_block)

    def test_choosing_depth_in_the_dialog_no_longer_overwrites_defaults(self):
        block = self.notebook_js.split("window.selectAnalysisDepth", 1)[1]
        block = block.split("window.openNotebookReview", 1)[0]
        self.assertNotIn("safeStorageSet(localStorage, STORAGE.analysisDepth", block)
        # Only the explicit settings writer persists the default.
        self.assertIn("STORAGE.defaultAnalysisDepth", self.settings_js)
        self.assertIn("state.defaultAnalysisDepth = ANALYSIS_DEPTHS.includes", self.settings_js)


class ModelContextVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = read_web("index.html")
        cls.library_js = read_web("features/library.js")
        cls.jobs_js = read_web("features/jobs-batches.js")
        cls.events_js = read_web("features/events.js")

    def test_context_and_output_fields_are_visible_outside_collapsed_details(self):
        output_start = self.html.index('class="settings-output-panel"')
        advanced_start = self.html.index('class="settings-advanced-panel"')
        self.assertLess(output_start, advanced_start)
        visible_block = self.html[output_start:advanced_start]
        for field in ("#maxTokens", "#modelMaxTokens", "#contextWindow"):
            element_id = field.lstrip("#")
            self.assertIn(f'id="{element_id}"', visible_block)
        self.assertNotIn("单次最大输出 tokens", self.html[advanced_start:])

    def test_analysis_dialog_reports_context_and_output_limits(self):
        self.assertIn('id="analysisModelLimits"', self.html)
        self.assertIn("formatTokenLimit", self.library_js)
        self.assertIn("单次输出上限", self.library_js)

    def test_output_limit_failure_offers_a_direct_settings_action(self):
        self.assertIn('data-raise-output', self.jobs_js)
        self.assertIn('data-raise-output', self.events_js)
        self.assertIn("大模型上下文与输出", self.jobs_js)


if __name__ == "__main__":
    unittest.main()
