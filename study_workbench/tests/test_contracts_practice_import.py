"""Forward contracts for pattern production and source imports."""

from __future__ import annotations

import unittest
import zipfile
from unittest.mock import patch

import contract_support
import workbench.api.routes.learner as learner_routes


class PatternProductionContracts(contract_support.PendingRequirementTestCase):
    def test_pattern_attempt_round_trip_keeps_user_sentence_and_feedback(self):
        pattern = self.workbench.request(
            "POST",
            "/api/notebook/patterns",
            {
                "pattern": "The policy was designed to __X__, but __Y__.",
                "source_sentence": (
                    "The policy was designed to mitigate risk, but its effects varied."
                ),
            },
        )
        self.assert_status(pattern, 201)
        pattern_id = pattern.payload["pattern"]["id"]
        with patch.object(
            learner_routes,
            "judge_free_answer",
            return_value={
                "score": 0.84,
                "feedback": "句型结构保持完整，替换内容自然；可把 delivery 写得更具体。",
                "correct": True,
                "usage": {"total_tokens": 120},
                "calls": 1,
            },
        ):
            created = self.workbench.request(
                "POST",
                f"/api/notebook/patterns/{pattern_id}/attempts",
                {
                    "user_sentence": (
                        "The campaign was designed to reduce costs, but it delayed delivery."
                    ),
                    "blanks": {
                        "X": "reduce costs",
                        "Y": "it delayed delivery",
                    },
                    "self_rating": 3,
                    "models": [
                        {
                            "base_url": "https://example.invalid/v1",
                            "api_key": "test-key",
                            "model": "judge-model",
                        }
                    ],
                },
            )
        self.assert_status(created, 201)
        self.assert_keys(created.payload, "attempt")
        attempt = created.payload["attempt"]
        self.assert_keys(
            attempt,
            "attempt_id",
            "pattern_id",
            "user_sentence",
            "blanks",
            "rubric",
            "created_at",
            "ai_review",
        )
        self.assertEqual(attempt["ai_review"]["score"], 0.84)
        self.assertTrue(attempt["ai_review"]["correct"])
        self.assertIn("句型结构", attempt["ai_review"]["feedback"])
        history = self.workbench.request(
            "GET",
            f"/api/notebook/patterns/{pattern_id}/history",
        )
        self.assert_status(history, 200)
        self.assertEqual(
            history.payload["attempts"][0]["user_sentence"],
            "The campaign was designed to reduce costs, but it delayed delivery.",
        )
        self.assertEqual(
            history.payload["attempts"][0]["ai_review"]["score"],
            0.84,
        )
        patterns = self.workbench.request("GET", "/api/notebook/patterns")
        self.assert_status(patterns, 200)
        saved_pattern = next(
            item
            for item in patterns.payload["patterns"]
            if item["id"] == pattern_id
        )
        self.assertEqual(
            saved_pattern["last_attempt"]["ai_review"]["score"],
            0.84,
        )

    def test_pattern_production_schedules_one_three_and_seven_day_reviews(self):
        pattern = self.workbench.request(
            "POST",
            "/api/notebook/patterns",
            {"pattern": "Such is __X__ that __Y__."},
        )
        self.assert_status(pattern, 201)
        pattern_id = pattern.payload["pattern"]["id"]
        intervals = []
        for _ in range(3):
            attempt = self.workbench.request(
                "POST",
                f"/api/notebook/patterns/{pattern_id}/attempts",
                {
                    "user_sentence": "Such was the delay that the plan changed.",
                    "self_rating": 3,
                },
            )
            self.assert_status(attempt, 201)
            intervals.append(attempt.payload["attempt"]["next_review_in_days"])
        self.assertEqual(intervals, [1, 3, 7])

    def test_pattern_mastery_update_is_not_a_review_and_accepts_existing_id(self):
        created = self.workbench.request(
            "POST",
            "/api/notebook/patterns",
            {"pattern": "Such is __X__ that __Y__."},
        )
        self.assert_status(created, 201)
        pattern_id = created.payload["pattern"]["id"]
        marked = self.workbench.request(
            "POST",
            "/api/notebook/patterns",
            {"id": pattern_id, "mastered": True},
        )
        self.assert_status(marked, 201)
        self.assertTrue(marked.payload["pattern"]["mastered"])
        self.assertEqual(marked.payload["pattern"]["reviews"], 0)
        revoked = self.workbench.request(
            "POST",
            "/api/notebook/patterns",
            {
                "id": pattern_id,
                "pattern": "Such is __X__ that __Y__.",
                "mastered": False,
            },
        )
        self.assert_status(revoked, 201)
        self.assertFalse(revoked.payload["pattern"]["mastered"])
        self.assertEqual(revoked.payload["pattern"]["reviews"], 0)

    def test_pattern_ui_removes_speech_and_uses_the_shared_mastery_control(self):
        source = contract_support.frontend_source()
        self.assertNotIn("speechSynthesis", source)
        self.assertNotIn("data-pattern-speak", source)
        self.assertIn("data-pattern-mastered", source)
        self.assertRegex(source, r"<strong>已掌握</strong>")


class ImportPipelineContracts(contract_support.PendingRequirementTestCase):
    def test_url_preview_detects_duplicate_without_model_cost_or_library_write(self):
        before = self.workbench.request("GET", "/api/articles?limit=100")
        self.assert_status(before, 200)
        usage_before = self.workbench.request("GET", "/api/usage")
        self.assert_status(usage_before, 200)

        preview = self.workbench.request(
            "POST",
            "/api/import/url",
            {
                "url": "https://example.com/articles/contract-preview",
                "body": (
                    "The policy was designed to mitigate a visible risk. "
                    "A careful reader notices how the argument changes direction."
                ),
                "title": "Contract article",
                "source": "Contract Journal",
            },
        )
        self.assert_status(preview, (200, 201))
        self.assert_keys(preview.payload, "preview")
        row = preview.payload["preview"]
        self.assert_keys(
            row,
            "title",
            "word_count",
            "duplicate",
            "estimated_model_cost",
            "staged",
        )
        self.assertTrue(row["duplicate"])
        self.assertEqual(row["estimated_model_cost"], 0)
        after = self.workbench.request("GET", "/api/articles?limit=100")
        self.assert_status(after, 200)
        self.assertEqual(after.payload["total"], before.payload["total"])

    def test_url_import_rejects_non_http_and_unbounded_remote_fetching(self):
        invalid_scheme = self.workbench.request(
            "POST",
            "/api/import/url",
            {"url": "file:///Users/example/private-notes.txt"},
        )
        self.assert_status(invalid_scheme, (400, 422))

        too_large = self.workbench.request(
            "POST",
            "/api/import/url",
            {
                "url": "https://example.com/huge",
                "content_length": 30 * 1024 * 1024,
            },
        )
        self.assert_status(too_large, (400, 413, 422))
        self.assertNotIn("file:///", too_large.text)

    def test_epub_preview_allows_one_article_or_the_whole_book(self):
        book = self.workbench.root / "contract-book.epub"
        with zipfile.ZipFile(book, "w") as archive:
            for index in range(2):
                archive.writestr(
                    f"chapter-{index + 1}.html",
                    "<html><body>"
                    "<h1>Chapter %d</h1>"
                    "<p>The policy was designed to mitigate a visible risk. "
                    "A careful reader notices how the argument changes direction.</p>"
                    "</body></html>" % (index + 1),
                )
        result = self.workbench.request(
            "POST",
            "/api/import/epub/preview",
            {
                "filename": "contract-book.epub",
                "source_path": str(book),
                "selection": "all",
            },
        )
        self.assert_status(result, (200, 201))
        self.assert_keys(result.payload, "preview")
        preview = result.payload["preview"]
        self.assert_keys(preview, "articles", "duplicate_count", "estimated_model_cost")
        self.assertGreaterEqual(len(preview["articles"]), 1)
        self.assertTrue(
            all("article_index" in item and "title" in item for item in preview["articles"])
        )

    def test_failed_import_keeps_retryable_source_and_error_in_staging(self):
        failed = self.workbench.request(
            "POST",
            "/api/import/rss",
            {
                "url": "https://example.com/broken-feed.xml",
                "simulate_error": "invalid_xml",
            },
        )
        self.assert_status(failed, (200, 201, 422))
        self.assert_keys(failed.payload, "import")
        record = failed.payload["import"]
        self.assert_keys(record, "import_id", "status", "source", "error", "retryable")
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["source"], "https://example.com/broken-feed.xml")
        self.assertTrue(record["retryable"])
        self.assertIn("staging", record["staging_path"])

        retried = self.workbench.request(
            "POST",
            f"/api/import/{record['import_id']}/retry",
            {},
        )
        self.assert_status(retried, (200, 202))

    def test_import_ui_surfaces_preview_quality_and_does_not_spend_before_confirmation(self):
        source = contract_support.frontend_source()
        self.assertIn('id="openImportManager"', source)
        self.assertIn('id="importsView"', source)
        self.assertIn('id="importJsonFromManager"', source)
        self.assertIn('id="openBatchImportEntry"', source)
        self.assertIn('id="openSourceImportEntry"', source)
        self.assertNotIn('id="openBatchImport"', source)
        self.assertNotIn('id="openSourceImport"', source)
        self.assertRegex(source, r"(?i)(url|链接).*?(导入|import)")
        self.assertRegex(source, r"(?i)(epub)")
        self.assertRegex(source, r"(?i)(rss)")
        self.assertRegex(source, r"(?i)(预览|preview)")
        self.assertRegex(source, r"(?i)(重复|duplicate)")
        self.assertRegex(source, r"(?i)(预计|估算).*(费用|cost)")
        self.assertRegex(source, r"(?i)(确认|confirm).*?(加入|import)")


if __name__ == "__main__":
    unittest.main()
