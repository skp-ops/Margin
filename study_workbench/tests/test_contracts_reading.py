"""Contracts for annotations, search, and article-grounded Q&A."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import contract_support
import workbench.api.routes.search as search_routes


APP_DIR = Path(__file__).resolve().parents[1]


def qa_model_payload() -> list[dict]:
    return [
        {
            "model_id": "qa-contract-model",
            "name": "QA contract model",
            "base_url": "https://example.invalid/v1",
            "api_key": "contract-secret",
            "model": "qa-contract-v1",
            "api_mode": "chat",
            "max_tokens": 1200,
            "model_max_tokens": 8000,
            "timeout_seconds": 30,
            "input_price_per_million": 1.0,
            "output_price_per_million": 2.0,
            "currency": "USD",
        }
    ]


def qa_call_result(answer: str, evidence: list[int]) -> dict:
    text = json.dumps(
        {
            "answer": answer,
            "evidence_paragraphs": evidence,
            "confidence": "medium",
            "external_context_needed": False,
        },
        ensure_ascii=False,
    )
    return {
        "text": text,
        "usage": {"input_tokens": 90, "output_tokens": 40, "total_tokens": 130},
        "calls": 1,
        "raw_responses": [text],
    }


class AnnotationContracts(contract_support.PendingRequirementTestCase):
    def test_annotation_lifecycle_persists_with_a_precise_paragraph_anchor(self):
        created = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_uid,
                "paragraph_index": 0,
                "quote": "The policy was designed to mitigate a visible risk.",
                "start_offset": 0,
                "end_offset": 52,
                "color": "evidence",
                "note": "这里把政策目标与风险对应起来。",
                "tags": ["argument", "policy"],
            },
        )
        self.assert_status(created, 201)
        self.assert_keys(created.payload, "annotation")
        annotation = created.payload["annotation"]
        self.assert_keys(
            annotation,
            "annotation_id",
            "article_uid",
            "paragraph_index",
            "quote",
            "start_offset",
            "end_offset",
            "color",
            "note",
            "tags",
            "created_at",
        )
        annotation_id = annotation["annotation_id"]

        listed = self.workbench.request(
            "GET",
            f"/api/annotations?article_uid={self.workbench.article_uid}",
        )
        self.assert_status(listed, 200)
        self.assert_keys(listed.payload, "annotations")
        self.assertEqual(
            listed.payload["annotations"][0]["annotation_id"],
            annotation_id,
        )
        self.assertEqual(listed.payload["annotations"][0]["paragraph_index"], 0)

        updated = self.workbench.request(
            "PATCH",
            f"/api/annotations/{annotation_id}",
            {"note": "目标与手段并非同一件事。"},
        )
        self.assert_status(updated, 200)
        self.assertEqual(
            updated.payload["annotation"]["note"],
            "目标与手段并非同一件事。",
        )

        deleted = self.workbench.request(
            "DELETE",
            f"/api/annotations/{annotation_id}",
        )
        self.assert_status(deleted, 200)
        after_delete = self.workbench.request(
            "GET",
            f"/api/annotations?article_uid={self.workbench.article_uid}",
        )
        self.assert_status(after_delete, 200)
        self.assertEqual(after_delete.payload["annotations"], [])

    def test_annotation_reanchors_after_minor_edit_and_marks_missing_quote(self):
        created = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_uid,
                "paragraph_index": 0,
                "quote": "A careful reader notices how the argument changes direction.",
                "start_offset": 54,
                "end_offset": 112,
                "color": "turn",
                "note": "转折句。",
            },
        )
        self.assert_status(created, 201)

        article_path = next(self.workbench.study_dir.glob("*.json"))
        data = json.loads(article_path.read_text(encoding="utf-8"))
        data["paragraphs"][0]["en"] = (
            "A short added preface. "
            + data["paragraphs"][0]["en"]
        )
        article_path.write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )
        relocated = self.workbench.request(
            "GET",
            f"/api/annotations?article_uid={self.workbench.article_uid}",
        )
        self.assert_status(relocated, 200)
        row = relocated.payload["annotations"][0]
        self.assertGreater(row["start_offset"], 54)
        self.assertIn(row["anchor_status"], {"relocated", "active"})

        data["paragraphs"][0]["en"] = (
            "The paragraph was replaced and no longer contains the selected quote."
        )
        article_path.write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )
        stale = self.workbench.request(
            "GET",
            f"/api/annotations?article_uid={self.workbench.article_uid}",
        )
        self.assert_status(stale, 200)
        row = stale.payload["annotations"][0]
        self.assertEqual(row["anchor_status"], "needs_relocation")
        self.assertIn("A careful reader", row["quote"])

    def test_annotation_export_contains_quote_note_and_source(self):
        created = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_uid,
                "paragraph_index": 0,
                "quote": "The policy was designed to mitigate a visible risk.",
                "start_offset": 0,
                "end_offset": 52,
                "color": "evidence",
                "note": "用于导出的批注。",
            },
        )
        self.assert_status(created, 201)
        exported = self.workbench.request(
            "GET",
            f"/api/annotations/export?article_uid={self.workbench.article_uid}",
        )
        self.assert_status(exported, 200)
        self.assertIn("text/markdown", exported.content_type)
        self.assertIn("The policy was designed to mitigate a visible risk.", exported.text)
        self.assertIn("用于导出的批注。", exported.text)
        self.assertIn("Contract Journal / 2026-12-08", exported.text)

    def test_annotation_pages_are_limited_and_overlapping_ranges_are_rejected(self):
        first = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_uid,
                "paragraph_index": 0,
                "quote": "The policy was designed",
                "start_offset": 0,
                "end_offset": 23,
                "color": "argument",
                "tags": "论证，政策",
            },
        )
        self.assert_status(first, 201)
        self.assertEqual(first.payload["annotation"]["tags"], ["论证", "政策"])
        duplicate = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_uid,
                "paragraph_index": 0,
                "quote": "policy was designed",
                "start_offset": 4,
                "end_offset": 23,
                "color": "evidence",
            },
        )
        self.assert_status(duplicate, 409)
        second = self.workbench.request(
            "POST",
            "/api/annotations",
            {
                "article_uid": self.workbench.article_uid,
                "paragraph_index": 0,
                "quote": "A careful reader notices",
                "start_offset": 55,
                "end_offset": 78,
                "color": "turn",
            },
        )
        self.assert_status(second, 201)
        page_one = self.workbench.request(
            "GET",
            "/api/annotations/all?limit=1&offset=0",
        )
        page_two = self.workbench.request(
            "GET",
            "/api/annotations/all?limit=1&offset=1",
        )
        self.assert_status(page_one, 200)
        self.assert_status(page_two, 200)
        self.assertEqual(page_one.payload["total"], 2)
        self.assertEqual(page_one.payload["count"], 1)
        self.assertEqual(page_two.payload["count"], 1)
        self.assertNotEqual(
            page_one.payload["annotations"][0]["annotation_id"],
            page_two.payload["annotations"][0]["annotation_id"],
        )

    def test_annotation_ui_exposes_accessible_tools_drawer_and_visibility_toggle(self):
        source = contract_support.frontend_source()
        self.assertRegex(source, r"(?i)(highlight|高亮)")
        self.assertRegex(source, r"(?i)(annotation|批注)")
        self.assertIn("本段批注", source)
        self.assertRegex(source, r"(?i)(hide|隐藏).*?(annotation|批注)")
        for label in ("论点", "证据", "转折", "疑问"):
            self.assertIn(label, source)
        self.assertIn("postMessage", source)
        self.assertRegex(source, r"STUDY_MESSAGE_MAX_BYTES|study.*selection")


class SearchContracts(contract_support.PendingRequirementTestCase):
    def test_search_returns_grouped_typed_results_and_merges_article_hits(self):
        self.assert_status(
            self.workbench.request(
                "POST",
                "/api/notebook/items",
                {
                    "term": "mitigate",
                    "meaning": "缓解",
                    "pos": "v.",
                    "context": {
                        "article_id": self.workbench.article_uid,
                        "paragraph": 1,
                        "sentence": "The policy was designed to mitigate risk.",
                    },
                },
            ),
            201,
        )
        self.assert_status(
            self.workbench.request(
                "POST",
                "/api/notebook/patterns",
                {
                    "pattern": "be designed to __X__",
                    "source_sentence": "The policy was designed to mitigate risk.",
                    "source_article_id": self.workbench.article_uid,
                },
            ),
            201,
        )
        self.assert_status(
            self.workbench.request(
                "POST",
                "/api/state/attempts",
                {
                    "op_id": "search-mitigate-wrong",
                    "article_uid": self.workbench.article_uid,
                    "exercise_id": "search-ex-1",
                    "exercise_type": "choice",
                    "correct": False,
                    "prompt": "What does mitigate mean in this paragraph?",
                    "occurred_at": "2026-12-08T12:00:00Z",
                    "timezone": "Asia/Shanghai",
                },
            ),
            201,
        )
        self.assert_status(
            self.workbench.request(
                "POST",
                "/api/annotations",
                {
                    "article_uid": self.workbench.article_uid,
                    "paragraph_index": 0,
                    "quote": "The policy was designed to mitigate a visible risk.",
                    "start_offset": 0,
                    "end_offset": 52,
                    "color": "evidence",
                    "note": "mitigate 表示缓解风险。",
                },
            ),
            201,
        )
        result = self.workbench.request(
            "GET",
            "/api/search?q=mitigate&type=all&limit=20",
        )
        self.assert_status(result, 200)
        self.assert_keys(result.payload, "query", "groups", "total")
        self.assertEqual(result.payload["query"], "mitigate")
        groups = result.payload["groups"]
        for group in (
            "articles",
            "paragraphs",
            "vocabulary",
            "patterns",
            "mistakes",
            "annotations",
        ):
            self.assertIn(group, groups)
        self.assertTrue(groups["vocabulary"])
        self.assertTrue(groups["patterns"])
        self.assertTrue(groups["mistakes"])
        self.assertTrue(groups["annotations"])
        self.assertLessEqual(
            len(
                [
                    row
                    for row in groups["articles"]
                    if row.get("article_uid") == self.workbench.article_uid
                ]
            ),
            3,
        )

    def test_search_suggestions_are_prefix_ranked_and_empty_search_keeps_reading_available(self):
        suggested = self.workbench.request(
            "GET",
            "/api/search/suggest?q=miti",
        )
        self.assert_status(suggested, 200)
        self.assert_keys(suggested.payload, "suggestions")
        terms = [
            str(row.get("text") or row.get("term") or "")
            for row in suggested.payload["suggestions"]
        ]
        self.assertTrue(any(term.lower().startswith("miti") for term in terms))

        empty = self.workbench.request(
            "GET",
            "/api/search?q=definitely-no-contract-result&type=all&limit=20",
        )
        self.assert_status(empty, 200)
        self.assertEqual(empty.payload["total"], 0)
        article = self.workbench.request(
            "GET",
            f"/api/articles/{self.workbench.article_uid}",
        )
        self.assert_status(article, 200)

    def test_exact_dictionary_lookup_is_added_when_vocabulary_index_has_no_hit(self):
        with patch.object(
            search_routes,
            "find_headword",
            return_value={
                "term": "serendipity",
                "pos": "NOUN 名词",
                "meaning": "意外发现美好事物的运气",
                "example_en": "A fortunate serendipity changed the plan.",
            },
        ):
            result = self.workbench.request(
                "GET",
                "/api/search?q=serendipity&type=all&limit=20",
            )
        self.assert_status(result, 200)
        vocabulary = result.payload["groups"]["vocabulary"]
        self.assertTrue(vocabulary)
        self.assertEqual(vocabulary[0]["title"], "serendipity")
        self.assertEqual(vocabulary[0]["route"], "#/notebook")
        self.assertEqual(vocabulary[0]["match_rank"], 3)

    def test_command_palette_supports_shortcut_filters_and_rebuild_recovery(self):
        source = contract_support.frontend_source()
        self.assertRegex(source, r"(?i)(command palette|命令面板)")
        self.assertRegex(source, r"metaKey|ctrlKey")
        self.assertRegex(source, r'toLowerCase\(\)\s*===\s*"k"')
        for label in ("文章", "段落", "词汇", "句型", "错题", "批注"):
            self.assertIn(label, source)
        self.assertRegex(source, r"(?i)(rebuild|重建).*?(index|索引)")
        self.assertRegex(source, r"(?i)(clear|清除).*?(filter|筛选)")


class GroundedQuestionAnswerContracts(contract_support.PendingRequirementTestCase):
    def test_answer_schema_only_cites_existing_paragraphs(self):
        with patch.object(
            contract_support.workbench_server.CTX.qa,
            "model_caller",
            return_value=qa_call_result(
                "作者先用政策目标建立前提，再转到论证方向。[P1]",
                [1],
            ),
        ):
            result = self.workbench.request(
                "POST",
                "/api/qa",
                {
                    "article_uid": self.workbench.article_uid,
                    "paragraph_index": 0,
                    "question": "作者为什么在第二句改变论证方向？",
                    "models": qa_model_payload(),
                },
            )
        self.assert_status(result, (200, 201))
        self.assert_keys(
            result.payload,
            "answer",
            "evidence_paragraphs",
            "confidence",
            "external_context_needed",
        )
        self.assertTrue(result.payload["evidence_paragraphs"])
        article = self.workbench.request(
            "GET",
            f"/api/articles/{self.workbench.article_uid}",
        )
        self.assert_status(article, 200)
        paragraph_indexes = {
            int(item.get("index", 0))
            for item in article.payload["data"]["paragraphs"]
        }
        self.assertLessEqual(
            set(result.payload["evidence_paragraphs"]),
            paragraph_indexes,
        )
        self.assertIn(result.payload["confidence"], {"low", "medium", "high"})
        self.assertIsInstance(result.payload["external_context_needed"], bool)

    def test_estimate_precedes_paid_answer_and_service_failure_does_not_block_reading(self):
        caller = Mock()
        with patch.object(
            contract_support.workbench_server.CTX.qa,
            "model_caller",
            caller,
        ):
            estimate = self.workbench.request(
                "POST",
                "/api/qa",
                {
                    "article_uid": self.workbench.article_uid,
                    "paragraph_index": 0,
                    "question": "这一段的核心论点是什么？",
                    "models": qa_model_payload(),
                    "estimate_only": True,
                },
            )
        self.assert_status(estimate, 200)
        self.assert_keys(
            estimate.payload,
            "estimated_input_tokens",
            "estimated_output_tokens",
            "estimated_cost",
            "currency",
        )
        caller.assert_not_called()

        article = self.workbench.request(
            "GET",
            f"/api/articles/{self.workbench.article_uid}",
        )
        self.assert_status(article, 200)

    def test_answer_cache_unlimited_followups_and_history_over_http(self):
        caller = Mock(
            side_effect=[
                qa_call_result("第一段先建立政策目标。[P1]", [1]),
                qa_call_result("转折仍集中在第一段。[P1]", [1]),
                qa_call_result("限制条件在第二段补充说明。[P1]", [1]),
            ]
        )
        body = {
            "article_uid": self.workbench.article_uid,
            "paragraph_index": 0,
            "question": "第一段的论点是什么？",
            "models": qa_model_payload(),
        }
        with patch.object(
            contract_support.workbench_server.CTX.qa,
            "model_caller",
            caller,
        ):
            first = self.workbench.request("POST", "/api/qa", body)
            self.assert_status(first, 201)
            cached = self.workbench.request("POST", "/api/qa", body)
            self.assert_status(cached, 200)
            self.assertTrue(cached.payload["cache_hit"])
            self.assertEqual(cached.payload["estimated_cost"], 0)
            self.assertEqual(caller.call_count, 1)

            followup = self.workbench.request(
                "POST",
                "/api/qa",
                {
                    **body,
                    "question": "这个论点在哪里发生转折？",
                    "thread_id": first.payload["thread_id"],
                },
            )
            self.assert_status(followup, 201)
            self.assertEqual(followup.payload["turn_index"], 1)
            self.assertEqual(caller.call_count, 2)
            third = self.workbench.request(
                "POST",
                "/api/qa",
                {
                    **body,
                    "question": "还能再追问吗？",
                    "thread_id": first.payload["thread_id"],
                },
            )
            self.assert_status(third, 201)
            self.assertEqual(third.payload["turn_index"], 2)
            history = self.workbench.request(
                "GET",
                f"/api/qa/history?article_uid={self.workbench.article_uid}",
            )
            self.assert_status(history, 200)
            self.assertEqual(len(history.payload["conversations"]), 1)
            self.assertEqual(
                [turn["turn_index"] for turn in history.payload["conversations"][0]["turns"]],
                [0, 1, 2],
            )
            deleted = self.workbench.request(
                "DELETE",
                f"/api/qa/threads/{first.payload['thread_id']}",
            )
            self.assert_status(deleted, 200)
            after_delete = self.workbench.request(
                "GET",
                f"/api/qa/history?article_uid={self.workbench.article_uid}",
            )
            self.assertEqual(after_delete.payload["conversations"], [])

    def test_selected_passage_is_sent_and_invalid_selection_is_rejected_over_http(self):
        caller = Mock(
            return_value=qa_call_result(
                "这里的 mitigate 说明政策首先针对可见风险。[P1]",
                [1],
            )
        )
        selection = {
            "quote": "The policy was designed to mitigate a visible risk.",
            "text_kind": "en",
            "start_offset": 0,
            "end_offset": 52,
        }
        body = {
            "article_uid": self.workbench.article_uid,
            "paragraph_index": 0,
            "question": "这里为什么用 mitigate？",
            "models": qa_model_payload(),
            "selection": selection,
        }
        with patch.object(
            contract_support.workbench_server.CTX.qa,
            "model_caller",
            caller,
        ):
            result = self.workbench.request("POST", "/api/qa", body)
            self.assert_status(result, 201)
            self.assertEqual(result.payload["scope"], "selected_passage")
            self.assertEqual(
                result.payload["selected_passage"]["quote"],
                selection["quote"],
            )
            user_payload = json.loads(caller.call_args.args[1][1]["content"])
            self.assertEqual(user_payload["scope"], "selected_passage")
            self.assertEqual(
                user_payload["selected_passage"]["quote"],
                selection["quote"],
            )

            invalid = self.workbench.request(
                "POST",
                "/api/qa",
                {
                    **body,
                    "estimate_only": True,
                    "selection": {
                        **selection,
                        "quote": "This sentence is not in the article.",
                    },
                },
            )
            self.assert_status(invalid, 409)

    def test_qa_ui_shows_evidence_cost_retry_and_unreliable_state(self):
        source = contract_support.frontend_source()
        self.assertRegex(source, r"(问这一段|基于原文提问)")
        self.assertRegex(source, r"(引用段落|evidence_paragraphs)")
        self.assertRegex(source, r"(预计|估算).*(token|费用)|token.*费用")
        self.assertRegex(source, r"(不可靠|待核实)")
        self.assertRegex(source, r"(重试|retry)")


if __name__ == "__main__":
    unittest.main()
