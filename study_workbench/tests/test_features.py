from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from assessment import AssessmentManager, question_correct_probability  # noqa: E402
from difficulty import compute_difficulty  # noqa: E402
from notebook import Notebook, apply_srs  # noqa: E402
from persistence import UsageLedger  # noqa: E402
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
            "assessmentArchiveDialog",
            "jobsDialog",
            "rawDialog",
            "articleChallengeDialog",
        ):
            self.assertRegex(
                html,
                rf'<dialog class="[^"]*\bdialog-stack\b[^"]*"[^>]*id="{dialog_id}"',
            )
        for control_id in (
            "assessmentArchiveDifficultyMin",
            "assessmentArchiveDifficultyMax",
            "assessmentArchiveExportCsv",
            "assessmentArchiveExportJson",
        ):
            self.assertIn(f'id="{control_id}"', html)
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

    def test_assessment_surfaces_local_bank_source_and_fallback_recovery(self):
        html = (APP_DIR / "web" / "index.html").read_text(encoding="utf-8")
        script = frontend_script_text()
        css = frontend_style_text()
        self.assertIn('id="assessmentBankStatus"', html)
        self.assertIn('role="status"', html)
        self.assertIn("本地题库 · 无需模型", html)
        self.assertIn("loadAssessmentBank", script)
        self.assertIn("/api/assessment/bank", script)
        self.assertIn("startLocalFallback", script)
        self.assertIn("assessmentSourceLabel", script)
        self.assertIn("assessment-result-provenance", script)
        self.assertIn('id="assessmentMaxCalls"', html)
        self.assertIn("max_generation_calls", script)
        self.assertIn("allow_generation_repair", script)
        self.assertIn("calls_limit", script)
        self.assertIn(".assessment-bank-status", css)
        self.assertIn(".assessment-question-meta", css)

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
            "features/assessment.js",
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

    def test_harder_question_wins_more(self):
        p_easy = question_correct_probability(0.0, -2.0, 1.0)
        p_hard = question_correct_probability(0.0, 2.0, 1.0)
        self.assertGreater(p_easy, p_hard)


class AssessmentTests(unittest.TestCase):
    @staticmethod
    def _mock_question_batch(count: int = 12) -> str:
        batch_token = uuid.uuid4().hex[:8]
        prompt_cn_frames = (
            "选择最合适的选项。",
            "请根据上下文选出最佳答案。",
            "判断下面哪一项最符合句意。",
        )
        prompt_en_frames = (
            "Batch {token} item {index}: she decided to ___ the meeting.",
            "In batch {token}, question {index}: they chose to ___ the plan.",
            "Reading set {token}, item {index}: we need to ___ the deadline.",
        )
        questions = [
            {
                "type": "choice" if index % 2 == 0 else "cloze",
                "difficulty": -0.5 + (index % 3) * 0.1,
                "discrimination": 1.0,
                "prompt_cn": prompt_cn_frames[index % len(prompt_cn_frames)],
                "prompt_en": prompt_en_frames[index % len(prompt_en_frames)].format(
                    token=batch_token,
                    index=index,
                ),
                "options": ["postpone", "cancel", "hold", "attend"],
                "answer": "A",
                "explanation": "postpone 表示“推迟”。",
                "skills": ["vocabulary"],
            }
            for index in range(count)
        ]
        return json.dumps(questions, ensure_ascii=False)

    def test_full_session_flow_and_rank_not_visible_early(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary), usage_ledger=UsageLedger(Path(temporary) / "usage.json"))
            config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "fake-model",
            }
            with patch(
                "assessment.call_model",
                return_value={
                    "text": self._mock_question_batch(12),
                    "calls": 1,
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 200,
                        "total_tokens": 300,
                        "usage_reported": True,
                    },
                },
            ):
                view = manager.start("quick", models=[config], background=False)
                self.assertEqual(view["length"], 12)
                self.assertEqual(view["status"], "generating")
                manager._run_generation(view["session_id"])
                view = manager.next()
                self.assertEqual(view["status"], "running")
                self.assertIsNotNone(view["current"])
                self.assertNotIn("questions", view)
                current_difficulty = float(view["current"]["difficulty"])
                self.assertGreaterEqual(current_difficulty, -1.2)
                self.assertLessEqual(current_difficulty, 0.0)
                for _ in range(6):
                    view = manager.answer("A")
                    if view["last"]["finished"]:
                        break
                    view = manager.next()
                result = manager.result()
                self.assertFalse(result["rank_visible"])
            summary = manager.usage_ledger.summary()
            self.assertGreaterEqual(summary["today_calls"], 1)
            self.assertGreater(summary["today_tokens"], 0)

    def test_exam_requires_model_and_can_be_retaken(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            with self.assertRaises(Exception):
                manager.start("quick")
            config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "fake-model",
            }
            with patch(
                "assessment.call_model",
                side_effect=lambda *_args, **_kwargs: {
                    "text": self._mock_question_batch(12),
                    "calls": 1,
                    "usage": {"total_tokens": 100},
                },
            ):
                first = manager.start("quick", models=[config], background=False)
                self.assertNotIn("questions", first)
                manager._run_generation(first["session_id"])
                first = manager.next()
                manager.abandon()
                second = manager.start("quick", models=[config], background=False)
                manager._run_generation(second["session_id"])
                second = manager.next()
            self.assertNotEqual(first["session_id"], second["session_id"])
            self.assertIsNotNone(second["current"])
            self.assertNotIn("questions", second)

    def test_repeated_start_during_generation_reuses_active_session(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
        }
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            first = manager.start(
                "quick",
                models=[config],
                background=False,
            )
            second = manager.start(
                "deep",
                models=[config],
                background=False,
            )
            self.assertEqual(first["session_id"], second["session_id"])
            self.assertEqual(second["kind"], "quick")
            self.assertEqual(second["status"], "generating")

    def test_dictionary_seeds_change_the_model_prompt_and_question_stems(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dictionary_dir = root / "questions"
            dictionary_dir.mkdir(parents=True)
            words = [
                "analysis",
                "argument",
                "context",
                "evidence",
                "inference",
                "nuance",
                "policy",
                "rhetoric",
                "strategy",
                "tension",
                "validity",
                "welfare",
            ]
            (dictionary_dir / "dictionary.json").write_text(
                json.dumps(
                    {
                        "questions": [
                            {
                                "id": f"dict-{index}",
                                "type": "choice",
                                "difficulty": -0.2 + index * 0.04,
                                "prompt_en": word,
                                "options": [
                                    {"text": f"释义 {word}", "correct": True},
                                    {"text": "其他释义 A", "correct": False},
                                    {"text": "其他释义 B", "correct": False},
                                ],
                            }
                            for index, word in enumerate(words)
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            manager = AssessmentManager(root)
            prompts: list[str] = []

            def fake_call(_config, messages, **_kwargs):
                user_prompt = str(messages[1]["content"])
                prompts.append(user_prompt)
                seeds = []
                for line in user_prompt.splitlines():
                    match = re.match(r"^\d+\.\s+(.+?)(?:\s+—\s+|（难度)", line)
                    if match:
                        seeds.append(match.group(1).strip())
                questions = [
                    {
                        "type": "choice" if index % 2 == 0 else "cloze",
                        "difficulty": 0.0,
                        "discrimination": 1.0,
                        "prompt_cn": (
                            "选择最合适的选项。"
                            if index % 3 == 0
                            else "请根据上下文选出最佳答案。"
                            if index % 3 == 1
                            else "判断下面哪一项最符合句意。"
                        ),
                        "prompt_en": (
                            f"The writer used “{term}” in passage {index}."
                            if index % 3 == 0
                            else f"In passage {index}, the writer chose “{term}”."
                            if index % 3 == 1
                            else f"Passage {index} says the writer used “{term}”."
                        ),
                        "options": ["first", "second", "third", "fourth"],
                        "answer": "A",
                        "explanation": f"{term} 的语境用法。",
                        "skills": ["vocabulary"],
                    }
                    for index, term in enumerate(seeds)
                ]
                return {
                    "text": json.dumps({"questions": questions}, ensure_ascii=False),
                    "calls": 1,
                    "usage": {"total_tokens": 100},
                }

            with patch("assessment.call_model", side_effect=fake_call):
                view = manager.start(
                    "quick",
                    models=[config],
                    question_source="model",
                    background=False,
                )
                manager._run_generation(view["session_id"])
            self.assertEqual(len(manager._session["questions"]), 12)
            self.assertGreaterEqual(len(set(prompts)), 3)
            all_seeds = {
                question["dictionary_seed"]
                for question in manager._session["questions"]
            }
            self.assertEqual(len(all_seeds), 12)
            self.assertIn("当前段位", prompts[0])
            self.assertIn("随机词典种子", prompts[0])

    def test_generated_questions_are_archived_and_hide_unanswered_active_items(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
        }
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            with patch(
                "assessment.call_model",
                return_value={
                    "text": self._mock_question_batch(12),
                    "calls": 1,
                    "usage": {"total_tokens": 20},
                },
            ):
                view = manager.start(
                    "quick",
                    models=[config],
                    background=False,
                )
                manager._run_generation(view["session_id"])
            hidden = manager.archive()
            self.assertEqual(hidden["total"], 0)
            self.assertEqual(hidden["hidden_active"], 12)
            self.assertEqual(hidden["archived_total"], 12)

            manager.answer("A")
            visible = manager.archive()
            self.assertEqual(visible["total"], 1)
            self.assertIsNotNone(visible["items"][0]["last_result"])

            reloaded = AssessmentManager(Path(temporary))
            reloaded_archive = reloaded.archive()
            self.assertEqual(reloaded_archive["total"], 1)
            self.assertIsNotNone(reloaded_archive["items"][0]["last_result"])

            manager.abandon()
            complete = manager.archive()
            self.assertEqual(complete["total"], 12)

    def test_archive_questions_can_be_deleted_and_cleared(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
        }
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            with patch(
                "assessment.call_model",
                return_value={
                    "text": self._mock_question_batch(12),
                    "calls": 1,
                    "usage": {"total_tokens": 20},
                },
            ):
                view = manager.start("quick", models=[config], background=False)
                manager._run_generation(view["session_id"])
            manager.answer("Z")
            visible = manager.archive()
            self.assertEqual(visible["total"], 1)
            question_id = visible["items"][0]["question"]["id"]
            deleted = manager.delete_questions([question_id])
            self.assertEqual(deleted["deleted"], 1)
            self.assertEqual(manager.archive()["total"], 0)
            self.assertEqual(manager.mistakes(), [])

            manager.answer("Z")
            manager.next()
            manager.answer("Z")
            self.assertGreaterEqual(manager.archive()["total"], 1)
            cleared = manager.clear_archive()
            self.assertGreaterEqual(cleared["deleted"], 1)
            manager.abandon()
            self.assertEqual(manager.archive()["total"], 0)
            self.assertEqual(manager.mistakes(), [])

    def test_synonym_question_gets_a_safe_visible_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            accepted = manager._normalize_batch(
                [
                    {
                        "type": "synonym",
                        "difficulty": 2.1,
                        "discrimination": 1.0,
                        "prompt_cn": "选出与句中划线词意思最接近的选项。",
                        "prompt_en": "The new policy was designed to mitigate the adverse effects.",
                        "options": ["alleviate", "aggravate", "approve"],
                        "answer": "A",
                        "explanation": "“mitigate”意为缓解、减轻。",
                        "skills": ["vocabulary"],
                    }
                ],
                1.5,
                2.7,
                "test",
            )
            self.assertEqual(len(accepted), 1)
            question = accepted[0]
            self.assertEqual(question["target"], "mitigate")
            self.assertEqual(
                question["prompt_en"],
                "The new policy was designed to mitigate the adverse effects.",
            )
            self.assertEqual(
                [option["id"] for option in question["options"]],
                ["A", "B", "C"],
            )
            self.assertEqual(
                sum(1 for option in question["options"] if option["correct"]),
                1,
            )

    def test_question_batch_parser_accepts_common_model_shapes(self):
        question = {
            "type": "choice",
            "difficulty": -0.5,
            "discrimination": 1.0,
            "prompt_cn": "选择最合适的选项。",
            "prompt_en": "She decided to ___ the meeting.",
            "options": ["postpone", "cancel", "hold", "attend"],
            "answer": "A",
            "explanation": "postpone 表示“推迟”。",
            "skills": ["vocabulary"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            shapes = [
                json.dumps([question], ensure_ascii=False),
                json.dumps({"questions": [question]}, ensure_ascii=False),
                json.dumps({"result": [question]}, ensure_ascii=False),
                "```json\n" + json.dumps([question]) + "\n```",
                "Here are the questions:\n"
                + json.dumps([question])
                + "\nHope this helps.",
                json.dumps(question, ensure_ascii=False),
            ]
            for shape in shapes:
                items = manager._parse_question_batch(shape)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["type"], "choice")
            with self.assertRaises(Exception):
                manager._parse_question_batch("no json anywhere in this text")

    def test_question_batch_parser_skips_difficulty_range_before_real_json(self):
        question = {
            "type": "synonym",
            "difficulty": 2.09,
            "discrimination": 1.0,
            "prompt_cn": "选择近义词。",
            "prompt_en": "Choose the closest synonym.",
            "options": ["first", "second", "third"],
            "answer": "A",
            "explanation": "解析。",
            "skills": ["lexical"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            reasoning_prefix = (
                "We need return JSON only. Difficulty must stay within "
                "[1.49,2.69], near 2.09. Let's compose the questions.\n"
            )
            raw = reasoning_prefix + json.dumps(
                {"questions": [question]},
                ensure_ascii=False,
            )
            items = manager._parse_question_batch(raw)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["type"], "synonym")
            with self.assertRaises(Exception):
                manager._parse_question_batch(reasoning_prefix)

    def test_generation_repairs_unparseable_batches(self):
        question = {
            "type": "choice",
            "difficulty": -0.5,
            "discrimination": 1.0,
            "prompt_cn": "选择最合适的选项。",
            "prompt_en": "She decided to ___ the meeting.",
            "options": ["postpone", "cancel", "hold", "attend"],
            "answer": "A",
            "explanation": "postpone 表示“推迟”。",
            "skills": ["vocabulary"],
        }
        valid_batches = [
            json.dumps(
                [
                    {
                        **question,
                        "prompt_cn": (
                            "选择最合适的选项。"
                            if index % 3 == 0
                            else "请根据上下文选出最佳答案。"
                            if index % 3 == 1
                            else "判断下面哪一项最符合句意。"
                        ),
                        "prompt_en": (
                            f"Repair batch {batch_index} item {index}: "
                            "she decided to ___ the meeting."
                            if index % 3 == 0
                            else f"In repair set {batch_index}, question {index}: "
                            "they planned to ___ the proposal."
                            if index % 3 == 1
                            else f"Reading item {index} from repair {batch_index}: "
                            "we need to ___ the deadline."
                        ),
                    }
                    for index in range(5)
                ],
                ensure_ascii=False,
            )
            for batch_index in range(3)
        ]
        garbage = "抱歉，我无法生成题目。"
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "fake-model",
            }
            with patch(
                "assessment.call_model",
                side_effect=[
                    response
                    for valid in valid_batches
                    for response in (
                        {"text": garbage, "calls": 1, "usage": {"total_tokens": 10}},
                        {"text": valid, "calls": 1, "usage": {"total_tokens": 20}},
                    )
                ],
            ):
                view = manager.start("quick", models=[config], background=False)
                manager._run_generation(view["session_id"])
            self.assertEqual(len(manager._session["questions"]), 12)
            self.assertEqual(manager._session["status"], "running")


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


class RankProfileTests(unittest.TestCase):
    def test_exam_promotes_and_protection_blocks_demotion(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            exam = {
                "kind": "standard",
                "session_id": "s1",
                "questions": 20,
                "correct": 18,
                "score": 1500.0,
                "theta": 1.1,
                "uncertainty": 0.2,
                "confident": True,
            }
            outcome = profile.apply_exam(exam)
            self.assertIn("promoted", outcome["events"])
            self.assertEqual(profile.view()["transitions"][0]["reason"], "experience_gain")
            self.assertGreater(outcome["delta"], 0)
            # A bad quick exam inside the protection window cannot demote.
            bad = {
                "kind": "quick",
                "session_id": "s2",
                "questions": 12,
                "correct": 2,
                "score": 300.0,
                "theta": -2.4,
                "uncertainty": 0.4,
                "confident": False,
            }
            before_bad = profile.score()
            outcome2 = profile.apply_exam(bad)
            self.assertLess(outcome2["delta"], 0)
            self.assertLess(profile.score(), before_bad)
            outcome3 = profile.apply_exam({**bad, "session_id": "s3"})
            self.assertIn("demotion_blocked_by_protection", outcome3["events"])

    def test_standard_exam_can_be_retaken_without_hard_cooldown(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = LearnerProfile(Path(temporary))
            profile.apply_exam(
                {
                    "kind": "standard",
                    "session_id": "s1",
                    "questions": 20,
                    "correct": 10,
                    "score": 1200.0,
                    "theta": 0.0,
                    "uncertainty": 0.3,
                    "confident": True,
                }
            )
            outcome = profile.apply_exam(
                {
                    "kind": "standard",
                    "session_id": "s2",
                    "questions": 20,
                    "correct": 17,
                    "score": 1800.0,
                    "theta": 1.8,
                    "uncertainty": 0.25,
                    "confident": True,
                }
            )
            self.assertEqual(outcome["profile"]["last_exam_kind"], "standard")
            self.assertEqual(outcome["profile"]["history"][0]["session_id"], "s2")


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
