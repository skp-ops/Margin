"""Contracts for the data center, weekly guidance, and standalone HTML export.

Every capability in these contracts now runs against production code; the
explicit expected-failure markers have been removed as the features landed.
"""

from __future__ import annotations

import gc
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import contract_support


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.platform.data_safety import DataSafetyManager  # noqa: E402
from workbench.core.persistence import atomic_write_json  # noqa: E402


class ExistingDataAndWeeklyRegression(contract_support.PendingRequirementTestCase):
    def test_snapshot_manifest_covers_articles_settings_learning_and_index_metadata(self):
        atomic_write_json(
            self.workbench.root / "data" / "workspace.json",
            {"library_dir": str(self.workbench.study_dir)},
        )
        atomic_write_json(
            self.workbench.root / "data" / "learning" / "profile.json",
            {"version": 1, "score": 1200},
        )
        atomic_write_json(
            self.workbench.root / "data" / "index" / "article_registry.json",
            {"version": 2, "articles": []},
        )
        self.assert_status(
            self.workbench.request("POST", "/api/data/snapshot", {"label": "coverage"}),
            201,
        )
        snapshots = self.workbench.request("GET", "/api/data/snapshots?limit=5")
        self.assert_status(snapshots, 200)
        manifest = snapshots.payload["snapshots"][0]
        paths = {row["path"] for row in manifest["files"]}
        self.assertTrue(any(path.endswith("contract-article.json") for path in paths))
        self.assertTrue(any(path.endswith("workspace.json") for path in paths))
        self.assertTrue(any("/learning/" in path for path in paths))
        self.assertTrue(any("/index/" in path for path in paths))
        self.assertTrue(all(len(row.get("sha256", "")) == 64 for row in manifest["files"]))

    def test_week_overview_exposes_existing_metric_baseline(self):
        overview = self.workbench.request("GET", "/api/stats/overview")
        self.assert_status(overview, 200)
        weekly = overview.payload["overview"]["weekly_report"]
        self.assert_keys(
            weekly,
            "week_start",
            "articles",
            "exercises",
            "correct",
            "vocab_reviewed",
            "reading_minutes",
        )

    def test_data_center_diagnoses_orphans_duplicates_contexts_and_old_schema(self):
        diagnostics = self.workbench.request("GET", "/api/health/data")
        self.assert_status(diagnostics, 200)
        self.assert_keys(
            diagnostics.payload,
            "orphan_references",
            "duplicate_articles",
            "missing_vocabulary_contexts",
            "schema_migrations",
        )
        self.assertIsInstance(diagnostics.payload["orphan_references"], list)
        self.assertIsInstance(diagnostics.payload["duplicate_articles"], list)
        self.assertIsInstance(diagnostics.payload["schema_migrations"], list)

    def test_migration_preview_snapshots_before_apply(self):
        preview = self.workbench.request(
            "POST",
            "/api/data/migrations/preview",
            {"target_schema": 2},
        )
        self.assert_status(preview, 200)
        self.assert_keys(preview.payload, "migration", "token")
        migration = preview.payload["migration"]
        self.assert_keys(
            migration,
            "from_schema",
            "to_schema",
            "changes",
            "counts",
            "requires_snapshot",
        )
        self.assertTrue(migration["requires_snapshot"])

        applied = self.workbench.request(
            "POST",
            "/api/data/migrations/apply",
            {
                "token": preview.payload["token"],
                "target_schema": 2,
            },
        )
        self.assert_status(applied, 200)
        self.assertTrue(applied.payload["pre_migration_snapshot"])

    def test_data_center_ui_exposes_restore_preview_and_all_health_categories(self):
        source = contract_support.frontend_source()
        for text in (
            "最近备份",
            "立即备份",
            "恢复预览",
            "数据体检",
            "孤立引用",
            "重复文章",
            "缺失词汇上下文",
            "旧 schema",
        ):
            self.assertIn(text, source)


class WeeklyGuidanceContracts(contract_support.PendingRequirementTestCase):
    def test_weekly_goals_persist_and_report_completion_against_them(self):
        updated = self.workbench.request(
            "PATCH",
            "/api/stats/weekly-goals",
            {
                "sessions": 3,
                "minutes": 120,
                "vocab_reviews": 40,
                "timezone": "Asia/Shanghai",
            },
        )
        self.assert_status(updated, 200)
        self.assert_keys(updated.payload, "goals")
        self.assertEqual(updated.payload["goals"]["sessions"], 3)

        report = self.workbench.request(
            "GET",
            "/api/stats/weekly-report?timezone=Asia%2FShanghai",
        )
        self.assert_status(report, 200)
        self.assert_keys(
            report.payload,
            "period",
            "goals",
            "completion",
            "declining_question_types",
            "repeatedly_forgotten_words",
            "reread_candidates",
            "suggestions",
        )
        completion = report.payload["completion"]
        self.assertEqual(set(completion), {"sessions", "minutes", "vocab_reviews"})

    def test_weekly_suggestions_are_local_deterministic_linked_and_capped_at_three(self):
        report = self.workbench.request(
            "GET",
            "/api/stats/weekly-report?timezone=Asia%2FShanghai",
        )
        self.assert_status(report, 200)
        self.assertLessEqual(len(report.payload["suggestions"]), 3)
        for suggestion in report.payload["suggestions"]:
            self.assert_keys(suggestion, "rule_id", "text", "action")
            self.assertRegex(suggestion["action"]["route"], r"^#/")
            self.assertNotIn("也许", suggestion["text"])

    def test_weekly_empty_state_says_there_is_not_enough_data_for_advice(self):
        report = self.workbench.request(
            "GET",
            "/api/stats/weekly-report?date=2026-12-08&timezone=UTC",
        )
        self.assert_status(report, 200)
        self.assertEqual(report.payload["suggestions"], [])
        self.assertEqual(report.payload["insufficient_data_reason"], "not_enough_data")
        self.assertIn("尚不足以形成建议", report.payload["message"])

    def test_weekly_ui_has_goal_controls_and_links_each_suggestion_to_an_action(self):
        source = contract_support.frontend_source()
        self.assertRegex(source, r"(每周|本周).*?(目标|goal)")
        for label in ("精读次数", "学习分钟", "复习词汇"):
            self.assertIn(label, source)
        self.assertRegex(source, r"(尚不足以形成建议)")
        self.assertRegex(source, r"(data-weekly|weekly).*?(action|route)")


class HtmlExportContracts(contract_support.PendingRequirementTestCase):
    def test_export_options_offer_none_builtin_and_custom_dictionary_modes(self):
        result = self.workbench.request(
            "GET",
            f"/api/export/html/options?article_uid={self.workbench.article_uid}",
        )
        self.assert_status(result, 200)
        self.assert_keys(result.payload, "article_uid", "filename", "options")
        modes = {row["dictionary_mode"]: row for row in result.payload["options"]}
        self.assertEqual(set(modes), {"none", "builtin", "custom"})
        for row in modes.values():
            self.assert_keys(
                row,
                "available",
                "estimated_size_bytes",
                "offline_ready",
            )
            self.assertGreater(row["estimated_size_bytes"], 0)

    def test_none_mode_exports_one_self_contained_offline_html_file(self):
        created = self.workbench.request(
            "POST",
            "/api/export/html",
            {
                "article_uid": self.workbench.article_uid,
                "dictionary_mode": "none",
                "allow_online_fallback": False,
                "filename_hint": "contract-article",
            },
        )
        self.assert_status(created, 201)
        task = created.payload["task"]
        self.assertTrue(task["task_id"])
        downloaded = self.workbench.request(
            "GET",
            f"/api/export/html/tasks/{task['task_id']}/download",
        )
        self.assert_status(downloaded, 200)
        self.assertIn("text/html", downloaded.content_type)
        html = downloaded.text.lower()
        self.assertIn("<!doctype html>", html)
        self.assertIn("mitigate", html)
        self.assertIn("localstorage", html)
        self.assertNotIn("/api/", html)
        self.assertNotIn("127.0.0.1", html)
        self.assertNotIn("window.parent.postmessage", html)
        self.assertNotIn("<script src=", html)
        self.assertNotIn("<link rel=\"stylesheet\" href=\"http", html)
        self.assertNotIn("api_key", html)
        disposition = downloaded.headers.get("Content-Disposition", "")
        self.assertRegex(
            disposition,
            r"contract-article-\d{4}-\d{2}-\d{2}-offline\.html",
        )

    def test_builtin_dictionary_mode_embeds_index_without_network_dependency(self):
        created = self.workbench.request(
            "POST",
            "/api/export/html",
            {
                "article_uid": self.workbench.article_uid,
                "dictionary_mode": "builtin",
                "allow_online_fallback": False,
            },
        )
        self.assert_status(created, 201)
        downloaded = self.workbench.request(
            "GET",
            f"/api/export/html/tasks/{created.payload['task']['task_id']}/download",
        )
        self.assert_status(downloaded, 200)
        html = downloaded.text
        self.assertRegex(html, r"(?i)(browser-index|dictionary-index|embedded dictionary)")
        for word in (
            "mitigate",
            "policy",
            "risk",
            "notwithstanding",
            "ubiquitous",
            "incentive",
            "however",
            "evidence",
            "argument",
            "context",
            "public",
        ):
            self.assertIn(word, html.lower())
        self.assertNotIn("/api/dictionary.js", html)
        self.assertNotIn("127.0.0.1", html)

    def test_custom_dictionary_registration_prepares_hash_cached_browser_index(self):
        dictionary = self.workbench.root / "my-collins.sqlite"
        with sqlite3.connect(dictionary) as db:
            db.execute(
                "CREATE TABLE entries (word_lower TEXT PRIMARY KEY, word TEXT, raw_html TEXT)"
            )
            for word in ("mitigate", "policy", "risk", "public", "argument"):
                raw = (
                    '<div class="collins_en_cn"><div class="caption">'
                    f'<span class="st">VERB</span><span class="text_blue">契约释义</span> '
                    f'{word} definition'
                    "</div><ul><li><p>We should {word} the risk.</p>"
                    f"<p>我们应当{word}风险。</p></li></ul></div>"
                )
                db.execute(
                    "INSERT INTO entries VALUES (?, ?, ?)",
                    (word, word, raw),
                )
            db.commit()
        registered = self.workbench.request(
            "POST",
            "/api/dictionaries/register",
            {
                "display_name": "我的柯林斯词典",
                "source_path": str(dictionary),
                "format": "sqlite",
            },
        )
        self.assert_status(registered, (200, 201))
        self.assert_keys(registered.payload, "dictionary")
        row = registered.payload["dictionary"]
        self.assert_keys(
            row,
            "id",
            "display_name",
            "source_size",
            "source_hash",
            "status",
        )

        prepared = self.workbench.request(
            "POST",
            f"/api/dictionaries/{row['id']}/prepare",
            {},
        )
        self.assert_status(prepared, (200, 202))
        self.assert_keys(prepared.payload, "dictionary")
        ready = prepared.payload["dictionary"]
        self.assertEqual(ready["status"], "ready")
        self.assertGreater(ready["entry_count"], 0)
        cache_path = Path(ready["browser_index_path"])
        self.assertTrue(cache_path.is_file())
        first_mtime = cache_path.stat().st_mtime_ns
        repeated = self.workbench.request(
            "POST",
            f"/api/dictionaries/{row['id']}/prepare",
            {},
        )
        self.assert_status(repeated, 200)
        self.assertEqual(cache_path.stat().st_mtime_ns, first_mtime)

    def test_custom_dictionary_export_hides_source_path_and_online_requests(self):
        dictionary = self.workbench.root / "export-custom.sqlite"
        with sqlite3.connect(dictionary) as db:
            db.execute(
                "CREATE TABLE entries (word_lower TEXT PRIMARY KEY, word TEXT, raw_html TEXT)"
            )
            for word in ("mitigate", "policy", "risk"):
                raw = (
                    '<div class="collins_en_cn"><div class="caption">'
                    f'<span class="st">VERB</span><span class="text_blue">导出释义</span> '
                    f'{word} definition'
                    "</div><ul><li><p>We should {word} the risk.</p>"
                    f"<p>我们应当{word}风险。</p></li></ul></div>"
                )
                db.execute("INSERT INTO entries VALUES (?, ?, ?)", (word, word, raw))
            db.commit()
        self.workbench.request(
            "POST",
            "/api/dictionaries/register",
            {
                "display_name": "导出自定义词典",
                "source_path": str(dictionary),
                "format": "sqlite",
            },
        )
        registered = self.workbench.request(
            "GET",
            "/api/dictionaries",
        )
        self.assert_status(registered, 200)
        custom = next(
            row for row in registered.payload["dictionaries"] if row.get("custom")
        )
        self.workbench.request(
            "POST",
            f"/api/dictionaries/{custom['id']}/prepare",
            {},
        )
        created = self.workbench.request(
            "POST",
            "/api/export/html",
            {
                "article_uid": self.workbench.article_uid,
                "dictionary_mode": "custom",
                "dictionary_id": custom["id"],
                "allow_online_fallback": False,
            },
        )
        self.assert_status(created, 201)
        downloaded = self.workbench.request(
            "GET",
            f"/api/export/html/tasks/{created.payload['task']['task_id']}/download",
        )
        self.assert_status(downloaded, 200)
        self.assertNotIn(custom.get("source_path", "__missing__"), downloaded.text)
        self.assertIn(custom["display_name"], downloaded.text)
        self.assertNotIn("127.0.0.1", downloaded.text)

    def test_invalid_empty_oversized_and_corrupt_dictionaries_fail_explicitly(self):
        oversized = self.workbench.root / "oversized.mdx"
        with oversized.open("wb") as handle:
            handle.seek(200 * 1024 * 1024)
            handle.write(b"\0")
        too_large = self.workbench.request(
            "POST",
            "/api/dictionaries/register",
            {
                "display_name": "超大词典",
                "source_path": str(oversized),
                "format": "mdx",
            },
        )
        self.assert_status(too_large, (400, 413, 422))
        self.assertIn("200", too_large.text)

        corrupt = self.workbench.root / "corrupt.sqlite"
        corrupt.write_text("not sqlite", encoding="utf-8")
        invalid = self.workbench.request(
            "POST",
            "/api/dictionaries/register",
            {
                "display_name": "损坏词典",
                "source_path": str(corrupt),
                "format": "sqlite",
            },
        )
        self.assert_status(invalid, (400, 422))
        self.assertNotIn(str(corrupt), invalid.text)

    def test_filename_and_html_escape_chinese_quotes_and_script_end_tags(self):
        dangerous_title = '中文 "标题" </script><script>alert(1)</script>'
        payload = contract_support.study_payload(dangerous_title)
        payload["paragraphs"][0]["en"] += " </script>"
        entry = self.workbench.request(
            "POST",
            "/api/articles",
            {"data": payload, "filename": "dangerous-contract.json"},
        )
        self.assert_status(entry, 201)
        uid = entry.payload["article"]["article_uid"]
        exported = self.workbench.request(
            "POST",
            "/api/export/html",
            {
                "article_uid": uid,
                "dictionary_mode": "none",
                "allow_online_fallback": False,
                "filename_hint": dangerous_title,
            },
        )
        self.assert_status(exported, 201)
        downloaded = self.workbench.request(
            "GET",
            f"/api/export/html/tasks/{exported.payload['task']['task_id']}/download",
        )
        self.assert_status(downloaded, 200)
        disposition = downloaded.headers.get("Content-Disposition", "")
        self.assertNotRegex(disposition, r"[\r\n]")
        self.assertEqual(downloaded.text.count("<script>alert(1)</script>"), 0)
        self.assertIn("&lt;/script&gt;", downloaded.text)

    def test_export_ui_has_dropdown_three_modes_stages_and_mobile_warning(self):
        source = contract_support.frontend_source()
        self.assertIn("导出单篇 HTML", source)
        self.assertNotIn("下载精读 JSON", source)
        for text in (
            "不内嵌离线词典",
            "内嵌内置柯林斯词典",
            "内嵌自定义词典",
            "允许在线词典兜底",
        ):
            self.assertIn(text, source)
        self.assertRegex(source, r"(正在准备词典|preparing_dictionary)")
        self.assertRegex(source, r"(生成索引|render.*html|准备下载)")
        self.assertRegex(source, r"(体积|隐私).*?(提示|warning)")
        self.assertRegex(source, r"@media.*max-width|width:\s*100%")


class PortableSnapshotRegression(unittest.TestCase):
    def test_snapshot_copy_can_restore_into_a_second_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_root = root / "source"
            learning = source_root / "data" / "learning"
            learning.mkdir(parents=True)
            atomic_write_json(
                learning / "notebook.json",
                {
                    "version": 1,
                    "items": {"mitigate": {"term": "mitigate"}},
                    "patterns": {},
                },
            )
            with sqlite3.connect(source_root / "data" / "learning" / "workbench.db") as db:
                db.execute("CREATE TABLE progress (article_uid TEXT PRIMARY KEY, value INTEGER)")
                db.execute("INSERT INTO progress VALUES ('art_one', 42)")
            db.close()

            source = DataSafetyManager(source_root, data_root=source_root)
            snapshot = source.create_snapshot(label="portable", include_articles=True)
            snapshot_dir = source.snapshot_root / snapshot["id"]

            destination_root = root / "destination"
            destination_snapshots = (
                destination_root / "data" / "backups" / "snapshots"
            )
            destination_snapshots.mkdir(parents=True)
            shutil.copytree(
                snapshot_dir,
                destination_snapshots / snapshot["id"],
            )
            destination = DataSafetyManager(
                destination_root,
                data_root=destination_root / "data",
            )
            preview = destination.preview_restore(snapshot["id"])
            self.assertGreaterEqual(preview["counts"]["add"], 2)
            restored = destination.restore(
                snapshot_id=snapshot["id"],
                token=preview["token"],
                confirmation="RESTORE",
            )
            self.assertGreaterEqual(restored["restored"], 2)
            copied = json.loads(
                (
                    destination_root / "data" / "learning" / "notebook.json"
                ).read_text(encoding="utf-8")
            )
            self.assertIn("mitigate", copied["items"])
            with sqlite3.connect(
                destination_root / "data" / "learning" / "workbench.db"
            ) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT value FROM progress WHERE article_uid='art_one'"
                    ).fetchone()[0],
                    42,
                )
            db.close()
            gc.collect()


if __name__ == "__main__":
    unittest.main()
