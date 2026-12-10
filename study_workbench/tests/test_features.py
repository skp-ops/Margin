from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from difficulty import compute_difficulty  # noqa: E402
from notebook import Notebook, apply_srs  # noqa: E402
from prompts import (  # noqa: E402
    build_system_prompt,
    default_exercise_count,
    normalize_analysis_depth,
)
from rank import LearnerProfile  # noqa: E402
from ranks import next_rank, progress_to_next, score_to_rank  # noqa: E402
from stats import StatsAggregator  # noqa: E402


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
        self.assertIn("article-rank-badge", script)
        self.assertIn("management-rank", script)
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
        self.assertIn(".dashboard-cards > .rank-card { grid-column: span 2; }", css)
        for key in (
            "iron",
            "bronze",
            "silver",
            "gold",
            "platinum",
            "diamond",
            "ascendant",
            "immortal",
            "radiant",
        ):
            self.assertIn(f'id="rank-{key}"', html)
            self.assertIn(f".rank-theme-{key}", css)

    def test_settings_theme_picker_persists_and_reaches_study_frame(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn('data-theme="paper"', html)
        self.assertIn('role="radiogroup"', html)
        self.assertIn("themePickerHelp", html)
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
        server_source = (APP_DIR / "server.py").read_text(encoding="utf-8")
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
        server_source = (APP_DIR / "server.py").read_text(encoding="utf-8")
        security_source = (APP_DIR / "security.py").read_text(encoding="utf-8")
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


class RankLadderTests(unittest.TestCase):
    def test_ladder_boundaries_and_progress(self):
        self.assertEqual(score_to_rank(0)["full_name"], "黑铁 I")
        self.assertEqual(score_to_rank(2400)["full_name"], "辐能 Tier 500")
        self.assertEqual(score_to_rank(3000)["full_name"], "辐能 Tier 1")
        self.assertEqual(next_rank(1199)["full_name"], "白金 I")
        progress = progress_to_next(1180)
        self.assertEqual(progress["next_rank"], "白金 I")
        self.assertAlmostEqual(progress["progress"], 0.8, places=3)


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


class RankEvidenceTests(unittest.TestCase):
    def test_daily_evidence_can_promote_and_records_a_transition(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            self.assertEqual(profile.view()["rank"]["name"], "黄金 III")
            profile.record_evidence(
                {
                    "practice_done": 10,
                    "practice_correct": 10,
                    "comprehension_done": 10,
                    "comprehension_correct": 10,
                }
            )
            outcome = profile.apply_daily_evidence()
            self.assertTrue(outcome["updated"])
            self.assertEqual(outcome["before_rank"], "黄金 III")
            self.assertEqual(outcome["after_rank"], "白金 I")
            self.assertEqual(outcome["events"], ["promoted"])
            transition = outcome["profile"]["transitions"][0]
            self.assertEqual(transition["reason"], "evidence_gain")
            self.assertEqual(transition["from_rank"], "黄金 III")
            self.assertEqual(transition["to_rank"], "白金 I")

    def test_profile_view_drops_exam_history_and_keeps_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            view = LearnerProfile(Path(temporary)).view()
            self.assertNotIn("last_exam_at", view)
            self.assertNotIn("history", view)
            for stale_key in ("freshness", "needs_recheck", "exam_stale"):
                self.assertNotIn(stale_key, view["rank"])
            self.assertIn("evidence_7d", view)
            self.assertIn("transitions", view)

    @staticmethod
    def _stored_profile(root: Path, **overrides) -> None:
        learning = root / "learning"
        learning.mkdir(parents=True, exist_ok=True)
        stored = {"profile_id": "local", "transitions": [], **overrides}
        (learning / "profile.json").write_text(
            json.dumps(stored, ensure_ascii=False), encoding="utf-8"
        )

    def test_score_history_uses_the_latest_transition_of_each_day(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            day = (datetime.now(timezone.utc).date() - timedelta(days=2)).isoformat()
            self._stored_profile(
                root,
                hidden_score=1350.0,
                rank="白金 II",
                # Newest first, exactly as ``_record_transition`` stores them.
                transitions=[
                    {
                        "id": "tr_new",
                        "changed_at": f"{day}T10:00:00+00:00",
                        "from_rank": "白金 I",
                        "to_rank": "白金 II",
                        "from_score": 1300.0,
                        "to_score": 1350.0,
                        "reason": "evidence_gain",
                        "evidence": {},
                    },
                    {
                        "id": "tr_old",
                        "changed_at": f"{day}T08:00:00+00:00",
                        "from_rank": "黄金 III",
                        "to_rank": "白金 I",
                        "from_score": 1250.0,
                        "to_score": 1300.0,
                        "reason": "evidence_gain",
                        "evidence": {},
                    },
                ],
            )
            history = {
                row["date"]: row["score"]
                for row in LearnerProfile(root).score_history(5)
            }
            self.assertEqual(history[day], 1350.0)

    def test_stale_stored_rank_is_resynced_and_never_recorded_as_a_demotion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # The retired exam flow could lower the score during a demotion
            # watch while keeping the stored rank above it.
            self._stored_profile(root, hidden_score=1300.0, rank="黄金 I")
            profile = LearnerProfile(root)
            self.assertEqual(profile.view()["rank"]["name"], "白金 II")
            profile.record_evidence({"practice_done": 3, "practice_correct": 3})
            outcome = profile.apply_daily_evidence()
            self.assertGreater(outcome["delta"], 0)
            self.assertEqual(outcome["before_rank"], "白金 II")
            self.assertEqual(outcome["after_rank"], "白金 II")
            self.assertEqual(outcome["events"], [])
            self.assertEqual(outcome["profile"]["transitions"], [])

    def test_legacy_assessment_fields_are_backed_up_before_they_are_dropped(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = {
                "history": [{"session_id": "exam-1", "delta": 20}],
                "last_exam_at": "2026-12-01T00:00:00+00:00",
                "last_exam_kind": "standard",
                "protection_until": "2026-12-08T00:00:00+00:00",
                "promotion_watch": {},
                "demotion_watch": {"since": "2026-12-02T00:00:00+00:00"},
            }
            self._stored_profile(root, hidden_score=1300.0, rank="白金 II", **legacy)
            profile = LearnerProfile(root)
            backup_path = root / "learning" / "profile.pre-assessment-removal.json"
            self.assertTrue(backup_path.is_file())
            backup = json.loads(backup_path.read_text(encoding="utf-8"))
            for key, value in legacy.items():
                self.assertEqual(backup[key], value)
            profile.record_evidence({"practice_done": 1})
            stored = json.loads(
                (root / "learning" / "profile.json").read_text(encoding="utf-8")
            )
            for key in legacy:
                self.assertNotIn(key, stored)
            # The one-time backup keeps the original legacy data.
            self.assertEqual(
                json.loads(backup_path.read_text(encoding="utf-8")), backup
            )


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
