from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.api.handler import WorkbenchHandler  # noqa: E402
from workbench.llm.client import ModelError  # noqa: E402
from workbench.core.persistence import UsageLedger  # noqa: E402
from workbench.qa.service import QAService, QAServiceError  # noqa: E402


def article_payload() -> dict:
    return {
        "meta": {
            "title_en": "Policy and evidence",
            "title_cn": "政策与证据",
            "source": "QA Journal / 2026-12-09",
        },
        "paragraphs": [
            {
                "index": 1,
                "topic": "The policy",
                "en": (
                    "The policy was designed to mitigate a visible risk. "
                    "It may still create unintended costs."
                ),
                "cn": "政策旨在缓解风险，但仍可能带来意外成本。",
            },
            {
                "index": 2,
                "topic": "The turn",
                "en": (
                    "However, the available evidence does not prove that the "
                    "policy will work in every institution."
                ),
                "cn": "然而，现有证据并不能证明政策在每个机构都有效。",
            },
            {
                "index": 3,
                "topic": "The conclusion",
                "en": (
                    "The writer therefore recommends a qualified trial rather "
                    "than immediate nationwide adoption."
                ),
                "cn": "因此作者建议有条件试点，而不是立即全国推行。",
            },
        ],
    }


def model_chain() -> list[dict]:
    return [
        {
            "model_id": "qa-model",
            "name": "QA model",
            "base_url": "https://example.invalid/v1",
            "api_key": "secret",
            "model": "qa-model-v1",
            "api_mode": "chat",
            "max_tokens": 1200,
            "model_max_tokens": 8000,
            "timeout_seconds": 30,
            "input_price_per_million": 1.0,
            "output_price_per_million": 2.0,
            "currency": "USD",
        }
    ]


def call_result(payload: dict) -> dict:
    text = json.dumps(payload, ensure_ascii=False)
    return {
        "text": text,
        "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        "calls": 1,
        "raw_responses": [text],
    }


class QAServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.ledger = UsageLedger(self.root / "usage" / "ledger.json")
        self.caller = Mock()
        self.service = QAService(
            self.root,
            usage_ledger=self.ledger,
            model_caller=self.caller,
        )
        self.article = article_payload()

    def tearDown(self):
        self.temporary.cleanup()

    def test_estimate_is_local_and_cache_hit_has_zero_future_cost(self):
        estimate = self.service.estimate(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "为什么作者在这里转折？",
            model_chain(),
        )
        self.assertGreater(estimate["estimated_input_tokens"], 0)
        self.assertGreater(estimate["estimated_output_tokens"], 0)
        self.assertGreater(estimate["estimated_cost"], 0)
        self.assertEqual(estimate["currency"], "USD")
        self.caller.assert_not_called()

        self.caller.return_value = call_result(
            {
                "answer": "作者先用让步限制结论，再提出有条件试点。",
                "evidence_paragraphs": [2, 3],
                "confidence": "high",
                "external_context_needed": False,
            }
        )
        answer = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "为什么作者在这里转折？",
            model_chain(),
        )
        self.assertTrue(answer["reliable"])
        cached_estimate = self.service.estimate(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "为什么作者在这里转折？",
            model_chain(),
        )
        self.assertTrue(cached_estimate["cache_hit"])
        self.assertEqual(cached_estimate["estimated_cost"], 0)

    def test_answer_validates_citations_and_reuses_cache_without_second_charge(self):
        self.caller.return_value = call_result(
            {
                "answer": "结论建立在第二、三段的让步和限制之上。",
                "evidence_paragraphs": [2, 99, 3],
                "confidence": "medium",
                "external_context_needed": False,
            }
        )
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "作者如何限制结论？",
            model_chain(),
        )
        self.assertEqual(first["evidence_paragraphs"], [2, 3])
        self.assertTrue(first["reliable"])
        self.assertFalse(first["cache_hit"])
        second = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "作者如何限制结论？",
            model_chain(),
        )
        self.assertTrue(second["cache_hit"])
        self.assertEqual(second["estimated_cost"], 0)
        self.assertEqual(self.caller.call_count, 1)
        usage = self.ledger.summary()
        self.assertEqual(usage["today_calls"], 1)
        self.assertEqual(usage["today_tokens"], 150)

    def test_answer_without_citations_is_explicitly_unreliable(self):
        self.caller.return_value = call_result(
            {
                "answer": "这项政策在其他国家也可能有效。[外部背景]",
                "evidence_paragraphs": [],
                "confidence": "high",
                "external_context_needed": True,
            }
        )
        result = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "别的国家会采用吗？",
            model_chain(),
        )
        self.assertFalse(result["reliable"])
        self.assertTrue(result["external_context_needed"])
        self.assertEqual(result["evidence_paragraphs"], [])
        self.assertIn("未引用原文", result["warning"])

    def test_selected_passage_is_sent_to_model_and_cached_separately_from_whole_paragraph(self):
        self.caller.side_effect = [
            call_result(
                {
                    "answer": "整段回答。",
                    "evidence_paragraphs": [2],
                    "confidence": "medium",
                    "external_context_needed": False,
                }
            ),
            call_result(
                {
                    "answer": "这里用 however 限制前一句的结论。",
                    "evidence_paragraphs": [2],
                    "confidence": "high",
                    "external_context_needed": False,
                }
            ),
        ]
        whole = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "这一段的结论是什么？",
            model_chain(),
        )
        selected = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "这一段的结论是什么？",
            model_chain(),
            selection={
                "quote": "However, the available evidence does not prove",
                "text_kind": "en",
                "start_offset": 0,
                "end_offset": 48,
            },
        )
        self.assertEqual(whole["scope"], "whole_paragraph")
        self.assertEqual(selected["scope"], "selected_passage")
        self.assertEqual(
            selected["selected_passage"]["quote"],
            "However, the available evidence does not prove",
        )
        self.assertEqual(self.caller.call_count, 2)
        user_payload = json.loads(self.caller.call_args.args[1][1]["content"])
        self.assertEqual(user_payload["scope"], "selected_passage")
        self.assertIn(
            "However, the available evidence",
            user_payload["selected_passage"]["quote"],
        )
        cached = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "这一段的结论是什么？",
            model_chain(),
            selection={
                "quote": "However, the available evidence does not prove",
                "text_kind": "en",
                "start_offset": 0,
                "end_offset": 48,
            },
        )
        self.assertTrue(cached["cache_hit"])
        self.assertEqual(self.caller.call_count, 2)

    def test_invalid_selection_is_rejected_instead_of_falling_back_to_whole_paragraph(self):
        with self.assertRaises(QAServiceError):
            self.service.estimate(
                "art_qa",
                "sha256:qa-content",
                self.article,
                1,
                "这句话为什么重要？",
                model_chain(),
                selection={
                    "quote": "This selected sentence is no longer present.",
                    "text_kind": "en",
                    "start_offset": 0,
                    "end_offset": 45,
                },
            )
        self.caller.assert_not_called()

    def test_followup_from_another_paragraph_is_rejected_with_409(self):
        self.caller.return_value = call_result(
            {
                "answer": "第一段说明政策目标。",
                "evidence_paragraphs": [1],
                "confidence": "medium",
                "external_context_needed": False,
            }
        )
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "第一段讲了什么？",
            model_chain(),
        )
        with self.assertRaises(QAServiceError) as caught:
            self.service.answer(
                "art_qa",
                "sha256:qa-content",
                self.article,
                1,
                "那第二段呢？",
                model_chain(),
                thread_id=first["thread_id"],
            )
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.caller.call_count, 1)

    def test_changed_selection_in_an_existing_thread_is_rejected_with_409(self):
        self.caller.return_value = call_result(
            {
                "answer": "这句话用 however 限制前一句。",
                "evidence_paragraphs": [2],
                "confidence": "high",
                "external_context_needed": False,
            }
        )
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "这句话为什么重要？",
            model_chain(),
            selection={
                "quote": "However, the available evidence does not prove",
                "text_kind": "en",
                "start_offset": 0,
                "end_offset": 48,
            },
        )
        with self.assertRaises(QAServiceError) as caught:
            self.service.answer(
                "art_qa",
                "sha256:qa-content",
                self.article,
                1,
                "换个选区再问？",
                model_chain(),
                thread_id=first["thread_id"],
                selection={
                    "quote": "The writer therefore recommends",
                    "text_kind": "en",
                    "start_offset": 0,
                    "end_offset": 34,
                },
            )
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.caller.call_count, 1)

    def test_followup_with_the_same_selection_keeps_the_thread(self):
        self.caller.return_value = call_result(
            {
                "answer": "这句话用 however 限制前一句。",
                "evidence_paragraphs": [2],
                "confidence": "high",
                "external_context_needed": False,
            }
        )
        selection = {
            "quote": "However, the available evidence does not prove",
            "text_kind": "en",
            "start_offset": 0,
            "end_offset": 48,
        }
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "这句话为什么重要？",
            model_chain(),
            selection=selection,
        )
        # The thread stores the resolved passage; a follow-up that repeats the
        # same selection must continue the thread instead of 409-ing.
        estimate = self.service.estimate(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "那它的语气如何？",
            model_chain(),
            thread_id=first["thread_id"],
            selection=selection,
        )
        self.assertEqual(estimate["scope"], "selected_passage")
        followup = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "那它的语气如何？",
            model_chain(),
            thread_id=first["thread_id"],
            selection=selection,
        )
        self.assertEqual(followup["thread_id"], first["thread_id"])
        self.assertEqual(followup["scope"], "selected_passage")
        self.assertEqual(
            followup["selected_passage"]["quote"],
            "However, the available evidence does not prove",
        )

    def _build_turns(self, count: int) -> str:
        """Answer `count` distinct questions and return the thread id."""
        thread_id = ""
        for index in range(count):
            result = self.service.answer(
                "art_qa",
                "sha256:qa-content",
                self.article,
                0,
                f"问题 {index}",
                model_chain(),
                thread_id=thread_id,
            )
            thread_id = result["thread_id"]
        return thread_id

    @staticmethod
    def _answer_result(text: str) -> dict:
        return call_result(
            {
                "answer": text,
                "evidence_paragraphs": [1],
                "confidence": "medium",
                "external_context_needed": False,
            }
        )

    def test_long_thread_compresses_older_turns_into_memory(self):
        self.caller.side_effect = [self._answer_result(f"回答 {i}") for i in range(8)] + [
            {
                "text": "学习者关注政策目标与让步结构；已确认 P1 结论；尚未解决：成本问题。",
                "usage": {
                    "input_tokens": 40,
                    "output_tokens": 60,
                    "total_tokens": 100,
                },
                "calls": 1,
            },
            self._answer_result("结合之前确认的目标，结论仍然成立。"),
        ]
        thread_id = self._build_turns(8)
        ninth = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "问题 8",
            model_chain(),
            thread_id=thread_id,
        )
        self.assertTrue(ninth["conversation_memory"]["summary"])
        self.assertEqual(ninth["conversation_memory"]["covered_turns"], 2)
        thread = self.service.thread(thread_id)
        self.assertEqual(thread["memory"]["version"], 1)
        self.assertEqual(thread["memory"]["covered_count"], 2)
        self.assertEqual(self.caller.call_count, 10)
        payload = json.loads(self.caller.call_args_list[-1].args[1][1]["content"])
        self.assertEqual(len(payload["previous_turns"]), 6)
        self.assertIn("已确认 P1", payload["conversation_memory"]["summary"])

    def test_summary_failure_degrades_to_current_behaviour(self):
        from workbench.llm.client import ModelError as LlmModelError

        self.caller.side_effect = [self._answer_result(f"回答 {i}") for i in range(8)] + [
            LlmModelError("供应商超时。", 500, kind="model"),
            self._answer_result("压缩失败后仍基于最近轮次回答。"),
        ]
        thread_id = self._build_turns(8)
        ninth = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "问题 8",
            model_chain(),
            thread_id=thread_id,
        )
        self.assertIsNone(ninth["conversation_memory"])
        self.assertIn("历史压缩失败", ninth["memory_warning"])
        thread = self.service.thread(thread_id)
        self.assertNotIn("memory", thread)
        self.assertEqual(self.caller.call_count, 10)

    def test_estimate_reports_history_compression(self):
        self.caller.side_effect = [self._answer_result(f"回答 {i}") for i in range(8)]
        thread_id = self._build_turns(8)
        estimate = self.service.estimate(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "问题 8",
            model_chain(),
            thread_id=thread_id,
        )
        self.assertTrue(estimate["history_compression"]["needed"])
        self.assertEqual(estimate["history_compression"]["turns_to_compress"], 2)
        self.assertGreater(
            estimate["history_compression"]["estimated_output_tokens"], 0
        )
        # One model in the chain: 1 answer call + 1 summary call.
        self.assertEqual(estimate["estimated_calls_max"], 2)
        self.assertEqual(self.caller.call_count, 8)

    def test_cache_key_distinguishes_memory_versions(self):
        self.caller.side_effect = [self._answer_result(f"回答 {i}") for i in range(8)] + [
            {
                "text": "学习者关注政策目标与让步结构；已确认 P1 结论。",
                "usage": {
                    "input_tokens": 30,
                    "output_tokens": 40,
                    "total_tokens": 70,
                },
                "calls": 1,
            },
            self._answer_result("第九轮回答。"),
        ]
        thread_id = self._build_turns(8)
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "问题 8",
            model_chain(),
            thread_id=thread_id,
        )
        self.assertFalse(first["cache_hit"])
        self.assertEqual(self.caller.call_count, 10)
        # An estimate computed before the compression ran used version 0; it
        # must never hit the entry stored afterwards under version 1.
        estimate = self.service.estimate(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "问题 8",
            model_chain(),
            thread_id=thread_id,
        )
        self.assertFalse(estimate["cache_hit"])
        # The memory version participates in the cache key, so a later
        # compression can never resurrect a stale pre-summary entry.
        self.assertNotEqual(
            QAService._cache_key("h", "m", "q", "p", None, 0),
            QAService._cache_key("h", "m", "q", "p", None, 1),
        )

    def test_followups_are_unlimited_and_history_keeps_every_turn(self):
        self.caller.side_effect = [
            call_result(
                {
                    "answer": "第一段提出目标，第二段开始限制这一目标。",
                    "evidence_paragraphs": [1, 2],
                    "confidence": "high",
                    "external_context_needed": False,
                }
            ),
            call_result(
                {
                    "answer": "第三段据此给出有条件试点的建议。",
                    "evidence_paragraphs": [3],
                    "confidence": "medium",
                    "external_context_needed": False,
                }
            ),
            call_result(
                {
                    "answer": "第四段补充了适用范围与退出条件。",
                    "evidence_paragraphs": [3],
                    "confidence": "medium",
                    "external_context_needed": False,
                }
            ),
        ]
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "论证如何展开？",
            model_chain(),
        )
        followup = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "最后的建议是什么？",
            model_chain(),
            thread_id=first["thread_id"],
        )
        self.assertEqual(followup["turn_index"], 1)
        messages = self.caller.call_args.args[1]
        self.assertIn("论证如何展开", json.dumps(messages, ensure_ascii=False))
        self.assertIn("第一段提出目标", json.dumps(messages, ensure_ascii=False))
        third = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "还能继续追问吗？",
            model_chain(),
            thread_id=first["thread_id"],
        )
        self.assertEqual(third["turn_index"], 2)
        self.assertEqual(self.caller.call_count, 3)
        thread = self.service.thread(first["thread_id"])
        self.assertEqual(
            [turn["turn_index"] for turn in thread["turns"]],
            [0, 1, 2],
        )
        history = self.service.history("art_qa")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["thread_id"], first["thread_id"])
        self.assertEqual(len(history[0]["turns"]), 3)

    def test_history_is_paginated_without_changing_legacy_list_shape(self):
        self.caller.return_value = call_result(
            {
                "answer": "这是针对当前段落的回答。[P1]",
                "evidence_paragraphs": [1],
                "confidence": "high",
                "external_context_needed": False,
            }
        )
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "第一段的问题",
            model_chain(),
        )
        second = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "第二段的问题",
            model_chain(),
        )
        page = self.service.history_page("art_qa", limit=1, offset=1)
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["limit"], 1)
        self.assertEqual(page["offset"], 1)
        self.assertEqual(len(page["conversations"]), 1)
        self.assertIn(
            page["conversations"][0]["thread_id"],
            {first["thread_id"], second["thread_id"]},
        )
        legacy = self.service.history("art_qa", limit=2)
        self.assertIsInstance(legacy, list)
        self.assertEqual(len(legacy), 2)

    def test_model_failure_falls_back_and_keeps_cache_clean(self):
        chain = model_chain() + [
            {
                **model_chain()[0],
                "model_id": "qa-backup",
                "name": "QA backup",
                "model": "qa-backup-v1",
            }
        ]
        self.caller.side_effect = [
            ModelError("模拟超时", 504, kind="timeout"),
            call_result(
                {
                    "answer": "转折出现在第二段。",
                    "evidence_paragraphs": [2],
                    "confidence": "medium",
                    "external_context_needed": False,
                }
            ),
        ]
        result = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "转折在哪里？",
            chain,
        )
        self.assertEqual(result["model_id"], "qa-backup")
        self.assertEqual(len(result["model_attempts"]), 2)
        self.assertTrue(result["reliable"])
        cached = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "转折在哪里？",
            chain,
        )
        self.assertTrue(cached["cache_hit"])
        self.assertEqual(self.caller.call_count, 2)

    def test_delete_thread_removes_conversation_and_turns(self):
        self.caller.return_value = call_result(
            {
                "answer": "这段提出风险并限定结论。[P1]",
                "evidence_paragraphs": [1],
                "confidence": "medium",
                "external_context_needed": False,
            }
        )
        first = self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            0,
            "这段的结论是什么？",
            model_chain(),
        )
        removed = self.service.delete_thread(first["thread_id"])
        self.assertTrue(removed["deleted"])
        self.assertEqual(removed["removed_turns"], 1)
        self.assertEqual(self.service.history("art_qa"), [])
        with self.assertRaises(QAServiceError):
            self.service.thread(first["thread_id"])

    def test_context_only_contains_current_and_adjacent_paragraphs(self):
        self.caller.return_value = call_result(
            {
                "answer": "当前段落与相邻段落形成让步。",
                "evidence_paragraphs": [2],
                "confidence": "medium",
                "external_context_needed": False,
            }
        )
        self.service.answer(
            "art_qa",
            "sha256:qa-content",
            self.article,
            1,
            "这里的转折是什么？",
            model_chain(),
        )
        messages = json.dumps(
            self.caller.call_args.args[1],
            ensure_ascii=False,
        )
        self.assertIn("The policy was designed", messages)
        self.assertIn("However, the available evidence", messages)
        self.assertIn("The writer therefore recommends", messages)
        self.assertNotIn("unrelated article", messages)


class QAHandlerErrorTests(unittest.TestCase):
    def test_post_qa_preserves_structured_error_details(self):
        details = json.dumps(
            {
                "code": "budget_confirmation_required",
                "violations": [{"type": "task_budget"}],
            },
            ensure_ascii=False,
        )
        handler = object.__new__(WorkbenchHandler)
        handler.path = "/api/qa"
        handler.server = SimpleNamespace(ctx=SimpleNamespace())
        handler._guard_request = Mock(return_value=True)
        handler._read_json_body = Mock(return_value={})
        with (
            patch(
                "workbench.api.handler.hydrate_request_models",
                return_value={},
            ),
            patch(
                "workbench.api.routes.dispatch_post",
                side_effect=QAServiceError(
                    "预计最坏费用超过预算限制。",
                    409,
                    details=details,
                ),
            ),
            patch(
                "workbench.api.handler.static.send_error_json"
            ) as send_error,
        ):
            WorkbenchHandler.do_POST(handler)
        send_error.assert_called_once()
        self.assertEqual(send_error.call_args.kwargs["details"], details)
        self.assertEqual(send_error.call_args.args[1], 409)


if __name__ == "__main__":
    unittest.main()
