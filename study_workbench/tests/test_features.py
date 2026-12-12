from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.library.difficulty import compute_difficulty  # noqa: E402
from workbench.notes.notebook import Notebook, apply_srs  # noqa: E402
from workbench.llm.prompts import (
    build_system_prompt,
    default_exercise_count,
    normalize_analysis_depth,
)
from workbench.learner.levels import (
    MAX_LEVEL,
    difficulty_factor,
    difficulty_fit,
    legacy_score_to_xp,
    level_for_xp,
    level_progress,
    migrate_xp_to_current_curve,
    update_ability,
    xp_for_level,
    xp_for_next_level,
)
from workbench.learner.profile import DAILY_XP_CAP, LearnerProfile  # noqa: E402
from workbench.learner.stats import StatsAggregator  # noqa: E402


def frontend_script_text() -> str:
    web_root = APP_DIR / "web"
    paths = [web_root / "app.js"]
    for folder in ("bootstrap", "core", "features", "ui"):
        paths.extend(sorted((web_root / folder).glob("*.js")))
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def frontend_style_text() -> str:
    web_root = APP_DIR / "web"
    paths = [web_root / "styles.css"]
    paths.extend(sorted((web_root / "styles").glob("*.css")))
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


class PromptDepthTests(unittest.TestCase):
    def test_depth_normalization_and_defaults(self):
        self.assertEqual(normalize_analysis_depth("高阶"), "advanced")
        self.assertEqual(normalize_analysis_depth("unknown"), "standard")
        self.assertEqual(default_exercise_count("basic"), 10)
        self.assertEqual(default_exercise_count("standard"), 14)
        self.assertGreaterEqual(default_exercise_count("advanced", "a b c"), 16)

    def test_each_depth_has_a_policy_block(self):
        for depth in ("basic", "standard", "advanced"):
            prompt = build_system_prompt(depth)
            self.assertIn("ANALYSIS-DEPTH POLICY", prompt)
            self.assertIn("OUTPUT SHAPE", prompt)
        self.assertIn("basic", build_system_prompt("basic"))
        self.assertIn("English-first", build_system_prompt("advanced"))


class FrontendLayoutTests(unittest.TestCase):
    def test_learning_state_sync_has_accessible_status_and_server_paths(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        module = (APP_DIR / "web" / "learning-state.js").read_text(encoding="utf-8")
        css = frontend_style_text()
        self.assertLess(
            html.index('src="/assets/learning-state.js"'),
            html.index('src="/assets/app.js"'),
        )
        self.assertIn('id="learningSyncStatus"', html)
        self.assertIn('role="status"', html)
        self.assertIn('aria-live="polite"', html)
        for endpoint in (
            "/api/state/bootstrap",
            "/api/state/sync",
            "/api/state/migrate-local",
        ):
            self.assertIn(endpoint, script)
        self.assertIn("periodical_learning_outbox_v1", module)
        self.assertIn("periodical_learning_migration_v1", module)
        self.assertIn("mergeProgressRecords", script)
        self.assertIn('window.addEventListener("online"', script)
        self.assertIn('window.addEventListener("offline"', script)
        self.assertIn(".learning-sync-row.is-offline", css)
        self.assertIn("article.article_uid || article.id", script)
        self.assertIn("^#\\/study\\/([A-Za-z0-9_-]+)$", script)

    def test_vocabulary_catalog_and_reader_actions_use_single_clear_entry_points(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        renderer = (
            APP_DIR
            / "skill"
            / "english-periodical-study"
            / "scripts"
            / "generate_html.py"
        ).read_text(encoding="utf-8")
        renderer_js = (
            APP_DIR
            / "skill"
            / "english-periodical-study"
            / "assets"
            / "study.js"
        ).read_text(encoding="utf-8")
        renderer_css = (
            APP_DIR
            / "skill"
            / "english-periodical-study"
            / "assets"
            / "study.css"
        ).read_text(encoding="utf-8")

        self.assertIn('id="statsOpenNotebook"', html)
        self.assertNotIn("data-stats-vocab-notebook", script)
        self.assertIn("/api/vocabulary/catalog", script)
        self.assertIn('data-notebook-scope="saved"', html)
        self.assertIn("全部表达", html)
        self.assertIn("我的收藏", html)
        self.assertIn(".notebook-scope-switch", css)
        self.assertIn("notebook-master-toggle", script)
        self.assertIn("notebook-saved-details", script)
        self.assertIn("data-pattern-imitation", script)
        self.assertIn("data-pattern-score", script)
        self.assertNotIn("复习 ${formatNumber(pattern.reviews", script)
        self.assertNotIn('id="libraryImportButton"', html)
        self.assertNotIn('id="libraryNewStudyButton"', html)
        self.assertNotIn("按自己的节奏完成；计划只做建议，不施加硬性惩罚。", script)
        self.assertNotIn("智能排布 · 拖卡片手柄换位，拖右下角调整宽度", script)

        self.assertIn('data-translation-toggle', renderer)
        self.assertIn("paragraph-action-button", renderer)
        self.assertIn("argument-map-shell", renderer)
        self.assertIn("层层递进", renderer)
        self.assertNotIn("再次查询", renderer_js)
        self.assertIn(".paragraph-action-button", renderer_css)
        self.assertIn(".argument-map-shell", renderer_css)

    def test_data_safety_dialog_exposes_backup_restore_and_trash_actions(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn('id="openDataSafety"', html)
        self.assertRegex(
            html,
            r'<dialog class="[^"]*\bdialog-stack\b[^"]*"[^>]*id="dataSafetyDialog"',
        )
        for control_id in (
            "refreshDataSafety",
            "createDataSnapshot",
            "dataSnapshotList",
            "refreshTrash",
            "trashList",
        ):
            self.assertIn(f'id="{control_id}"', html)
        for endpoint in (
            "/api/health/data",
            "/api/data/snapshots",
            "/api/data/snapshot",
            "/api/data/restore/preview",
            "/api/data/restore",
            "/api/trash",
        ):
            self.assertIn(endpoint, script)
        self.assertIn('confirmation: "RESTORE"', script)
        self.assertIn('confirmation: "DELETE"', script)
        self.assertIn("data-delete-snapshot", script)
        self.assertIn("删除这份状态快照", script)
        self.assertIn("保留策略自动清理", html)
        self.assertIn('id="dataSnapshotPolicyText"', html)
        self.assertIn(".data-health-grid", css)
        self.assertIn(".data-safety-row", css)

    def test_today_plan_panel_is_actionable_and_idempotent_frontend(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn('id="todayPlanPanel"', html)
        self.assertIn('id="todayPlanHeading"', html)
        self.assertIn('id="planPromptDialog"', html)
        self.assertIn('id="planPromptForm"', html)
        for endpoint in (
            "/api/plan/today",
            "/api/plan/preferences",
            "/api/plan/sessions/",
        ):
            self.assertIn(endpoint, script)
        for marker in (
            "data-plan-start",
            "data-plan-adjust",
            "data-plan-open",
            "data-plan-complete",
        ):
            self.assertIn(marker, script)
        self.assertIn("loadTodayPlan", script)
        self.assertNotIn("这次任务实际用了多少分钟", script)
        self.assertIn("openPlanCompletionDialog", script)
        self.assertIn("openPlanAdjustmentDialog", script)
        self.assertIn(".today-plan-card", css)
        self.assertIn(".today-plan-task", css)

    def test_sidebar_navigation_buttons_keep_size_and_brand_row_forwards_wheel(self):
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn(
            "button.new-study-button:not(:disabled):not(.sidebar-backdrop):active",
            css,
        )
        self.assertIn(
            "button.library-manager-entry:not(:disabled):not(.sidebar-backdrop):active",
            css,
        )
        self.assertIn("scale: 1;", css)
        self.assertIn('$(".brand-row").addEventListener(', script)
        self.assertIn('const scroller = $("#sidebarUpperScroll");', script)
        self.assertIn("scroller.scrollTop = next;", script)
        self.assertIn("{ passive: false }", script)

    def test_direct_child_dialogs_use_the_scrollable_stack_layout(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn(".app-dialog.dialog-stack[open]", css)
        self.assertIn(".app-dialog.dialog-stack > .dialog-body", css)
        for dialog_id in (
            "jobsDialog",
            "rawDialog",
        ):
            self.assertRegex(
                html,
                rf'<dialog class="[^"]*\bdialog-stack\b[^"]*"[^>]*id="{dialog_id}"',
            )
        self.assertNotIn('id="rankCurveChart"', html)
        self.assertNotIn('$("#rankCurveChart")', script)
        self.assertNotIn("rankHistoryChartSVG", script)
        self.assertNotIn("HIDDEN SCORE TIMELINE", script)
        self.assertNotIn(".rank-chart-", css)
        self.assertIn("article-difficulty-badge", script)
        self.assertIn("management-difficulty", script)
        self.assertIn("--sidebar-width: 380px", css)
        self.assertIn('id="sidebarWidthResize"', html)
        self.assertIn('id="sidebarRecentResize"', html)
        self.assertIn("bindSidebarResizers", script)
        self.assertLess(
            html.index('class="sidebar-library-actions"'),
            html.index('id="sidebarRecentResize"'),
        )
        self.assertLess(
            html.index('id="sidebarRecentResize"'),
            html.index('class="sidebar-recent-heading"'),
        )
        self.assertIn('id="sidebarUpperScroll"', html)
        self.assertIn(".sidebar-upper-scroll {", css)
        self.assertIn("overflow-y: auto;", css)
        self.assertNotIn("sidebar-recent-overlay", script)
        self.assertNotIn("recentLift", script)
        self.assertIn("recentHeight", script)
        self.assertIn(".sidebar-recent-panel {", css)
        self.assertIn("flex: 0 0 var(--sidebar-recent-height);", css)
        self.assertIn(".dashboard-cards > .level-card { grid-column: span 2; }", css)
        for tier in range(9):
            self.assertIn(f'id="level-tier-{tier}"', html)
            self.assertIn(f".level-theme-{tier}", css)

    def test_level_xp_and_retest_surfaces_are_wired(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        for control_id in (
            "learningLevelRow",
            "achievementsPanel",
            "achievementsView",
            "achievementsPageGrid",
            "retestPanel",
            "retestDialog",
            "retestForm",
            "retestQuestions",
            "retestResults",
        ):
            self.assertIn(f'id="{control_id}"', html)
        for endpoint in ("/api/profile", "/api/retest/next", "/api/retest/submit"):
            self.assertIn(endpoint, script)
        for marker in (
            "levelShowcaseMarkup",
            "applyXpPayload",
            "data-level-card",
            "data-retest-start",
            "PARAGRAPH_DWELL_MS",
        ):
            self.assertIn(marker, script)
        for selector in (
            ".level-card",
            ".achievement-card",
            ".retest-question",
            ".retest-result",
        ):
            self.assertIn(selector, css)
        self.assertNotIn("postRankEvidence", script)
        self.assertNotIn("rankShowcaseMarkup", script)
        self.assertNotIn("/api/rank/", script)
        self.assertNotIn('id="rank-', html)
        self.assertNotIn("段位", html)

    def test_settings_theme_picker_persists_and_reaches_study_frame(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn('data-theme="paper"', html)
        self.assertIn('role="radiogroup"', html)
        self.assertNotIn("themePickerHelp", html)
        self.assertIn("periodical_workbench_theme_v1", html)
        for theme in ("paper", "forest", "midnight", "sea"):
            self.assertIn(f'name="workbenchTheme" value="{theme}"', html)
            self.assertIn(f'html[data-theme="{theme}"]', css)
        self.assertIn('theme: "periodical_workbench_theme_v1"', script)
        self.assertIn("applyThemeToStudyFrame", script)
        self.assertIn("root.style.setProperty(property, value)", script)
        self.assertIn('class="settings-theme-picker"', html)
        self.assertIn(".settings-theme-picker", css)
        self.assertIn(".theme-option:has(input:checked)", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)

    def test_frontend_is_split_into_bounded_es_modules_with_accessibility_guards(self):
        web_root = APP_DIR / "web"
        app_path = web_root / "app.js"
        app_lines = app_path.read_text(encoding="utf-8").splitlines()
        self.assertLess(len(app_lines), 1000)
        styles_entry = (web_root / "styles.css").read_text(encoding="utf-8")
        self.assertLess(len(styles_entry.splitlines()), 20)
        for relative in (
            "styles/base.css",
            "styles/dialogs.css",
            "styles/reading.css",
            "styles/library.css",
            "styles/tasks.css",
            "styles/views.css",
            "styles/themes.css",
        ):
            self.assertIn(f'@import url("./{relative}");', styles_entry)
        html = (web_root / "index.html").read_text(encoding="utf-8")
        self.assertIn('<script type="module" src="/assets/app.js"></script>', html)
        for relative in (
            "core/runtime.js",
            "core/api-theme-sidebar.js",
            "core/iframe-bridge.js",
            "features/library.js",
            "features/notebook-patterns.js",
            "features/events.js",
            "ui/dialog.js",
            "ui/keyboard.js",
            "ui/safe-dom.js",
            "ui/toast.js",
        ):
            path = web_root / relative
            self.assertTrue(path.is_file(), relative)
            self.assertIn(f'import "./{relative}";', "\n".join(app_lines))

        dialog = (web_root / "ui" / "dialog.js").read_text(encoding="utf-8")
        keyboard = (web_root / "ui" / "keyboard.js").read_text(encoding="utf-8")
        bridge = (web_root / "core" / "iframe-bridge.js").read_text(encoding="utf-8")
        server_source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                APP_DIR / "server.py",
                APP_DIR / "workbench" / "api" / "handler.py",
                APP_DIR / "workbench" / "render" / "inject.py",
            )
        )
        css = frontend_style_text()
        self.assertIn("DIALOG_RETURN_FOCUS", dialog)
        self.assertIn('dialog.setAttribute("aria-modal", "true")', dialog)
        self.assertIn("window.focusDialogEntry", dialog)
        self.assertIn("installRovingKeyboardNavigation", keyboard)
        self.assertIn("focusMainViewHeading", keyboard)
        self.assertIn("event.origin !== window.location.origin", bridge)
        self.assertIn("event.source !== frame.contentWindow", bridge)
        self.assertIn("STUDY_MESSAGE_MAX_BYTES", bridge)
        self.assertIn('menu.setAttribute(\'role\', \'menu\')', server_source)
        self.assertIn("event.altKey && event.shiftKey", server_source)
        self.assertIn("window.location.origin", server_source)
        self.assertIn(".collect-menu button:focus-visible", server_source)
        self.assertIn("main h2:focus", css)
        self.assertIn("outline: none;", css)
        self.assertIn("text-decoration-line: underline;", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)

    def test_key_storage_modes_and_security_headers_are_wired(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        server_source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                APP_DIR / "server.py",
                APP_DIR / "workbench" / "api" / "handler.py",
                APP_DIR / "workbench" / "render" / "inject.py",
            )
        )
        security_source = (APP_DIR / "workbench" / "platform" / "security.py").read_text(encoding="utf-8")
        self.assertIn('id="apiKeyStorage"', html)
        self.assertIn('value="keychain"', html)
        self.assertIn("不保存 · 每次任务前重新输入", html)
        self.assertNotIn('id="rememberApiKey"', html)
        self.assertIn('"X-Workbench-Client": "periodical-workbench-web"', script)
        self.assertIn('safeStorageRemove(localStorage, secretKey)', script)
        self.assertIn('apiKeyStorage === "keychain"', script)
        self.assertIn("/api/secrets/keychain", script)
        self.assertIn("Content-Security-Policy", server_source)
        self.assertIn("Cross-Origin-Resource-Policy", server_source)
        self.assertIn("Permissions-Policy", server_source)
        self.assertIn("SameSite=Strict", security_source)
        self.assertIn("add-generic-password", security_source)


class LevelCurveTests(unittest.TestCase):
    def test_level_thresholds_are_strictly_increasing_and_capped(self):
        self.assertEqual(xp_for_level(1), 0)
        self.assertEqual(level_for_xp(0), 1)
        previous = 0
        for level in (1, 2, 3, 5, 10, 50, 100, 500, MAX_LEVEL):
            threshold = xp_for_level(level)
            self.assertGreaterEqual(threshold, previous)
            previous = threshold
            self.assertEqual(level_for_xp(threshold), level)
            if level < MAX_LEVEL:
                self.assertEqual(level_for_xp(xp_for_level(level + 1) - 1), level)
        self.assertEqual(level_for_xp(10**9), MAX_LEVEL)
        self.assertEqual(xp_for_level(MAX_LEVEL + 50), xp_for_level(MAX_LEVEL))
        progress = level_progress(xp_for_level(MAX_LEVEL))
        self.assertIsNone(progress["next_level_xp"])
        self.assertEqual(progress["progress"], 1.0)
        self.assertEqual(progress["xp_to_next"], 0)

    def test_every_level_costs_more_than_the_one_before(self):
        costs = [xp_for_next_level(level) for level in range(1, 60)]
        self.assertEqual(costs[0], xp_for_level(2) - xp_for_level(1))
        for previous, current in zip(costs, costs[1:]):
            self.assertGreater(current, previous)
        self.assertEqual(xp_for_next_level(MAX_LEVEL), 0)

    def test_curve_migration_keeps_the_level_and_its_progress(self):
        def previous_threshold(level: int) -> int:
            return 0 if level <= 1 else int(round(15.0 * (level - 1) ** 1.4))

        for xp in (0, 15, 40, 120, 326, 2000, 20000):
            level = 1
            while level < MAX_LEVEL and previous_threshold(level + 1) <= xp:
                level += 1
            migrated = migrate_xp_to_current_curve(xp)
            self.assertEqual(level_for_xp(migrated), level)
            self.assertGreaterEqual(migrated, xp_for_level(level))
            self.assertLess(migrated, xp_for_level(level + 1))

    def test_level_progress_reports_xp_to_next_level(self):
        progress = level_progress(xp_for_level(5) + 1)
        self.assertEqual(progress["level"], 5)
        self.assertEqual(progress["level_floor_xp"], xp_for_level(5))
        self.assertEqual(progress["xp_into_level"], 1)
        self.assertEqual(
            progress["xp_to_next"], xp_for_level(6) - xp_for_level(5) - 1
        )
        self.assertGreater(progress["progress"], 0)

    def test_difficulty_fit_and_factor_follow_the_ability_estimate(self):
        self.assertEqual(difficulty_fit(1180, 1180), "match")
        self.assertEqual(difficulty_fit(500, 1180), "below")
        self.assertEqual(difficulty_fit(2000, 1180), "above")
        self.assertEqual(difficulty_factor(500, 1180), 0.6)
        self.assertEqual(difficulty_factor(1180, 1180), 1.0)
        self.assertEqual(difficulty_factor(2000, 1180), 1.4)

    def test_ability_moves_toward_observed_performance(self):
        self.assertGreater(update_ability(1180, 1500, 1.0), 1180)
        self.assertLess(update_ability(1180, 1500, 0.0), 1180)
        self.assertEqual(update_ability(1500, 1500, 0.75), 1500)
        self.assertLessEqual(update_ability(1180, 3000, 1.0), 3000)
        self.assertGreaterEqual(update_ability(1180, 0, 0.0), 0)


class NotebookTests(unittest.TestCase):
    def test_merge_contexts_review_and_export(self):
        with tempfile.TemporaryDirectory() as temporary:
            notebook = Notebook(Path(temporary))
            notebook.add_item(
                {
                    "term": "spell out",
                    "meaning": "详细说明",
                    "writing_alt": {
                        "expr": "set out in detail",
                        "usage": "用于正式写作。",
                        "example": "The report sets out the plan in detail.",
                    },
                    "context": {"article_id": "a", "paragraph": 1},
                }
            )
            notebook.add_item(
                {
                    "term": "spell out",
                    "meaning": "把意图说清楚",
                    "context": {"article_id": "b", "paragraph": 3},
                }
            )
            item = notebook.get_item("spell out")
            self.assertEqual(len(item["contexts"]), 2)
            self.assertEqual(item["writing_alt"]["expr"], "set out in detail")
            notebook.review("spell out", 4)
            reviewed = notebook.get_item("spell out")
            self.assertEqual(reviewed["srs"]["interval_days"], 1)
            content, _name = notebook.export(kind="tsv")
            self.assertIn("spell out", content)
            self.assertTrue(content.startswith("term\t"))

    def test_srs_lapse_resets_interval(self):
        srs = apply_srs({"interval_days": 6, "ease": 2.3}, 1)
        self.assertEqual(srs["interval_days"], 1)
        self.assertEqual(srs["lapses"], 1)

    def test_pattern_mastery_can_be_revoked(self):
        with tempfile.TemporaryDirectory() as temporary:
            notebook = Notebook(Path(temporary))
            pattern = notebook.add_pattern({"pattern": "Such is __X__ that __Y__"})
            reviewed = notebook.review_pattern(pattern["id"], 4)
            self.assertTrue(reviewed["mastered"])
            revoked = notebook.review_pattern(pattern["id"], 1)
            self.assertFalse(revoked["mastered"])

    def test_pattern_mastery_toggle_does_not_increment_reviews(self):
        with tempfile.TemporaryDirectory() as temporary:
            notebook = Notebook(Path(temporary))
            pattern = notebook.add_pattern({"pattern": "Such is __X__ that __Y__"})
            marked = notebook.add_pattern({"id": pattern["id"], "mastered": True})
            self.assertTrue(marked["mastered"])
            self.assertEqual(marked["reviews"], 0)
            revoked = notebook.add_pattern({"id": pattern["id"], "mastered": False})
            self.assertFalse(revoked["mastered"])
            self.assertEqual(revoked["reviews"], 0)


class DifficultyTests(unittest.TestCase):
    def test_advanced_text_scores_higher_than_basic_text(self):
        def article(text, difficulty):
            return {
                "meta": {
                    "title_en": "T",
                    "title_cn": "t",
                    "source": "x",
                    "difficulty": difficulty,
                    "category": "Economy",
                    "background": "b",
                    "reading_question": "q",
                    "argument_map": [{"label": "l", "text": "t"}] * 3,
                },
                "paragraphs": [
                    {
                        "index": 1,
                        "topic": "t",
                        "reading_note": "r",
                        "en": text,
                        "cn": "c",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                ],
                "exercises": [],
                "vocab_summary": {"notes": "", "extra_items": []},
            }

        basic = article("The cat sat on the mat. It was a nice day and the sun was warm.", "基础 / A2")
        advanced = article(
            "Notwithstanding the institutional complexity of the arrangements, successive governments "
            "have nonetheless demonstrated an increasing willingness to intervene whenever systemic "
            "vulnerabilities materialize, though their interventions remain largely inadequate.",
            "外刊进阶 / C1",
        )
        basic_score = compute_difficulty(basic)["score"]
        advanced_score = compute_difficulty(advanced)["score"]
        self.assertGreater(advanced_score, basic_score)
        self.assertGreaterEqual(advanced_score, 0)
        self.assertLessEqual(advanced_score, 3000)


class XpLedgerTests(unittest.TestCase):
    @staticmethod
    def _stored_profile(root: Path, **overrides) -> None:
        learning = root / "learning"
        learning.mkdir(parents=True, exist_ok=True)
        (learning / "profile.json").write_text(
            json.dumps({"profile_id": "local", **overrides}, ensure_ascii=False),
            encoding="utf-8",
        )

    def test_awards_are_idempotent_and_capped_per_day(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            first = profile.apply_events(
                [{"key": "exercise:a:1", "source": "exercise_first_correct"}]
            )
            self.assertEqual(first["awards"][0]["granted"], 3)
            self.assertEqual(profile.xp(), 3)
            duplicate = profile.apply_events(
                [{"key": "exercise:a:1", "source": "exercise_first_correct"}]
            )
            self.assertEqual(duplicate["awards"], [])
            self.assertEqual(profile.xp(), 3)

            capped = profile.apply_events(
                [
                    {"key": f"exercise:a:{index}", "source": "exercise_first_correct"}
                    for index in range(2, 40)
                ]
            )
            self.assertEqual(sum(award["granted"] for award in capped["awards"]), 42)
            self.assertEqual(profile.day_totals()["sources"]["exercise_first_correct"], 45)

            overflow = profile.apply_events(
                [
                    {"key": f"article:{index}", "source": "article_complete", "amount": 60}
                    for index in range(10)
                ]
            )
            article_awards = [
                award
                for award in overflow["awards"]
                if award["source"] == "article_complete"
            ]
            self.assertEqual(
                sum(award["granted"] for award in article_awards), DAILY_XP_CAP - 45
            )
            self.assertFalse(any(award["capped"] for award in article_awards[:5]))
            self.assertTrue(all(award["capped"] for award in article_awards[5:]))
            self.assertEqual(profile.day_totals()["total"], DAILY_XP_CAP)
            self.assertEqual(profile.view()["today"]["remaining"], 0)

    def test_level_ups_and_achievements_are_recorded_with_their_xp(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            result = profile.apply_events(
                [{"key": "article:first", "source": "article_complete", "amount": 30}],
                context={"streak_days": 7},
            )
            unlocked = {item["id"] for item in result["achievements"]}
            self.assertIn("reading_volume_1", unlocked)
            self.assertIn("streak_7", unlocked)
            sources = [award["source"] for award in result["awards"]]
            self.assertEqual(sources.count("achievement"), 2)
            self.assertEqual(profile.xp(), 30 + 80 + 212)
            self.assertEqual(len(result["level_ups"]), 1)
            self.assertEqual(result["level_ups"][0]["from_level"], 1)
            self.assertEqual(
                result["level_ups"][0]["to_level"], level_for_xp(profile.xp())
            )
            view = profile.view()
            self.assertEqual(view["level"]["level"], level_for_xp(profile.xp()))
            self.assertEqual(view["counters"]["article_complete"], 1)
            self.assertEqual(view["level_ups"][0]["to_level"], view["level"]["level"])
            by_id = {item["id"]: item for item in view["achievements"]}
            self.assertTrue(by_id["reading_volume_1"]["unlocked"])
            self.assertFalse(by_id["reading_volume_10"]["unlocked"])
            # Achievements are one-off: a second identical batch pays nothing.
            again = profile.apply_events(
                [{"key": "article:first", "source": "article_complete", "amount": 30}],
                context={"streak_days": 7},
            )
            self.assertEqual(again["awards"], [])
            self.assertEqual(again["achievements"], [])

    def test_profile_view_exposes_rules_today_and_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            profile.apply_events([{"key": "review:1", "source": "review"}])
            view = profile.view()
            self.assertEqual(view["level"]["max_level"], MAX_LEVEL)
            self.assertEqual(view["today"]["earned"], 3)
            self.assertEqual(view["today"]["cap"], DAILY_XP_CAP)
            self.assertEqual(view["rules"]["daily_cap"], DAILY_XP_CAP)
            self.assertIn("exercise_first_correct", view["rules"]["sources"])
            self.assertEqual(view["recommended_depth"], "standard")
            self.assertNotIn("rank", view)
            self.assertNotIn("transitions", view)
            history = profile.xp_history(3)
            self.assertEqual(len(history), 3)
            self.assertEqual(history[-1]["xp"], 3)
            self.assertEqual(history[0]["xp"], 0)

    def test_collection_sources_pay_xp_once_per_item(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            result = profile.apply_events(
                [
                    {"key": "vocab:term", "source": "vocab_collect"},
                    {"key": "pattern:1", "source": "pattern_collect"},
                    {"key": "annotation:1", "source": "annotation_create"},
                    {"key": "qa:1", "source": "qa_ask"},
                ]
            )
            self.assertEqual(
                [award["granted"] for award in result["awards"]], [3, 5, 4, 5]
            )
            again = profile.apply_events(
                [{"key": "vocab:term", "source": "vocab_collect"}]
            )
            self.assertEqual(again["awards"], [])
            self.assertEqual(profile.xp(), 17)

    def test_profile_saved_on_the_previous_curve_keeps_its_level(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._stored_profile(root, version=2, xp=326)
            profile = LearnerProfile(root)
            self.assertEqual(profile.level(), 10)
            self.assertGreaterEqual(profile.xp(), xp_for_level(10))
            self.assertLess(profile.xp(), xp_for_level(11))

    def test_legacy_hidden_score_profile_migrates_to_levels_with_a_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = {
                "history": [{"session_id": "exam-1", "delta": 20}],
                "last_exam_at": "2026-12-01T00:00:00+00:00",
                "protection_until": "2026-12-08T00:00:00+00:00",
                "demotion_watch": {"since": "2026-12-02T00:00:00+00:00"},
            }
            self._stored_profile(
                root, hidden_score=1500.0, rank="钻石 I", transitions=[], **legacy
            )
            profile = LearnerProfile(root)
            self.assertEqual(profile.xp(), legacy_score_to_xp(1500.0))
            self.assertGreater(profile.xp(), 0)
            self.assertEqual(profile.ability(), 1500.0)
            self.assertTrue(profile.needs_progress_backfill())
            backup_path = root / "learning" / "profile.pre-levels.json"
            self.assertTrue(backup_path.is_file())
            backup = json.loads(backup_path.read_text(encoding="utf-8"))
            for key, value in legacy.items():
                self.assertEqual(backup[key], value)
            self.assertEqual(backup["rank"], "钻石 I")

            profile.apply_events([{"key": "review:1", "source": "review"}])
            stored = json.loads(
                (root / "learning" / "profile.json").read_text(encoding="utf-8")
            )
            for key in ("history", "last_exam_at", "protection_until", "demotion_watch", "rank"):
                self.assertNotIn(key, stored)
            self.assertEqual(stored["version"], 3)
            self.assertEqual(
                json.loads(backup_path.read_text(encoding="utf-8")), backup
            )

    def test_legacy_default_score_starts_at_level_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._stored_profile(root, hidden_score=1180.0, rank="黄金 III")
            profile = LearnerProfile(root)
            self.assertEqual(profile.xp(), 0)
            self.assertEqual(profile.view()["level"]["level"], 1)
            self.assertEqual(profile.ability(), 1180.0)


class StatsTests(unittest.TestCase):
    def test_activity_series_and_streak(self):
        with tempfile.TemporaryDirectory() as temporary:
            stats = StatsAggregator(Path(temporary))
            stats.record_activity(
                {
                    "article_id": "a",
                    "reading_seconds": 120,
                    "exercises_done": 5,
                    "exercises_correct": 4,
                }
            )
            series = stats.series(3)
            today = series[-1]
            self.assertEqual(today["articles_read"], 1)
            self.assertEqual(today["exercises_done"], 5)
            self.assertGreaterEqual(stats.streak(), 1)
            accuracy = stats.accuracy_by_type(1)
            self.assertEqual(accuracy, {})
            stats.record_activity(
                {"exercises_by_type": {"choice": {"done": 4, "correct": 3}}}
            )
            accuracy = stats.accuracy_by_type(1)
            self.assertAlmostEqual(accuracy["choice"]["accuracy"], 0.75)


if __name__ == "__main__":
    unittest.main()
