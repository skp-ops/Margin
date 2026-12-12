"""Segment planning, alignment, merge, and conversion tests (spec 2.16)."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.llm.analyze import analyze_article  # noqa: E402
from workbench.llm.errors import ModelError  # noqa: E402
from workbench.llm.estimate import estimate_article_request  # noqa: E402
from workbench.llm.merge import (  # noqa: E402
    META_FALLBACK_WARNING,
    SegmentCheckpointFiles,
    align_en_to_source,
    fallback_meta,
    finalize_study,
    merge_segments,
    synthesize_meta,
)
from workbench.llm.long_text_layout import (  # noqa: E402
    MAX_PARAGRAPH_WORDS,
    merge_short_paragraphs,
)
from workbench.llm.segment import (  # noqa: E402
    LONG_INPUT_SEGMENT_WORDS,
    MAX_SEGMENT_WORDS,
    MAX_SEGMENTS,
    _allocate_quotas,
    _max_segment_words_for_budget,
    _segment_output_estimate,
    plan_segments,
)
from workbench.llm.segment_prompts import (  # noqa: E402
    build_segment_practice_block,
    build_segment_user_message,
)

PROMPT_VERSION = "english-periodical-study-workbench-v4"

SENTENCE = "The committee examined the evidence and reached a careful conclusion about the matter. "


def block_text(words: int) -> str:
    return (SENTENCE * max(1, (words + 11) // 13))[: words * 7]


def long_text(paragraphs: int, words: int) -> str:
    return "\n\n".join(block_text(words) for _ in range(paragraphs))


def plan(text: str, call_budget: int = 16000, exercise_count=None, level="medium", depth="standard", presets=None, window=None):
    return plan_segments(
        text,
        call_budget,
        exercise_count,
        level,
        depth,
        presets,
        PROMPT_VERSION,
        context_window=window,
    )


def truncation_error(output_tokens: int = 16_000) -> ModelError:
    return ModelError(
        "模型输出达到长度上限，精读 JSON 被截断。",
        422,
        kind="output_limit",
        usage={
            "input_tokens": 100,
            "output_tokens": output_tokens,
            "total_tokens": 100 + output_tokens,
            "usage_reported": True,
        },
        calls=1,
    )


def segment_payload(blocks, cn="中文译文") -> str:
    paragraphs = [
        {
            "index": index + 1,
            "topic": f"主题 {index + 1}",
            "reading_note": "注意论证走向。",
            "en": block,
            "cn": f"{cn} {index + 1}",
            "vocab": [],
            "short_sentences": [],
            "grammar": [],
            "exercises": [],
            "c2e_practice": [],
        }
        for index, block in enumerate(blocks)
    ]
    return json.dumps(
        {
            "segment": {"index": 1, "total": 1, "word_count": 100},
            "segment_summary": "本段说明论证如何推进。",
            "key_terms": ["argument", "evidence"],
            "paragraphs": paragraphs,
            "exercises": [],
        },
        ensure_ascii=False,
    )


META_PAYLOAD = json.dumps(
    {
        "meta": {
            "title_en": "A segmented book",
            "title_cn": "一本分段书",
            "source": "Test Press",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing",
            "background": "背景说明。",
            "reading_question": "读完全文后，概括整体论证结构。",
            "argument_map": [{"label": "起", "text": "提出观点。"}],
        },
        "vocab_summary": {"notes": "整体词汇说明。"},
    },
    ensure_ascii=False,
)


class PlanDeterminismTests(unittest.TestCase):
    def test_same_input_yields_same_plan_hash_and_segments(self):
        text = long_text(6, 220)
        first = plan(text, call_budget=32000)
        second = plan(text, call_budget=32000)
        self.assertEqual(first.plan_hash, second.plan_hash)
        self.assertEqual(first.mode, second.mode)
        self.assertEqual(
            [segment.blocks for segment in first.segments],
            [segment.blocks for segment in second.segments],
        )

    def test_different_budget_or_text_changes_hash(self):
        text = long_text(6, 220)
        base = plan(text, call_budget=32000)
        self.assertNotEqual(base.plan_hash, plan(text, call_budget=48000).plan_hash)
        self.assertNotEqual(base.plan_hash, plan(long_text(7, 220), call_budget=32000).plan_hash)

    def test_planner_version_invalidates_old_checkpoint_plans(self):
        text = long_text(6, 220)
        current = plan(text, call_budget=32000)
        with patch(
            "workbench.llm.segment.SEGMENT_PLAN_VERSION",
            "older-planner",
        ):
            older = plan(text, call_budget=32000)
        self.assertNotEqual(current.plan_hash, older.plan_hash)

    def test_single_mode_keeps_one_segment(self):
        text = long_text(2, 60)
        result = plan(text, call_budget=16000)
        self.assertEqual(result.mode, "single")
        self.assertEqual(len(result.segments), 1)

    def test_long_input_segments_even_when_whole_output_budget_is_generous(self):
        text = SENTENCE * 280
        result = plan(text, call_budget=64000)
        self.assertEqual(result.mode, "segmented")
        self.assertGreater(len(result.segments), 1)
        self.assertIn("自动分段", result.reason)
        for segment in result.segments:
            self.assertLessEqual(segment.word_count, LONG_INPUT_SEGMENT_WORDS)

    def test_output_budget_caps_each_segment_before_the_model_is_called(self):
        text = block_text(4_200)
        result = plan(text, call_budget=32_000)
        cap = _max_segment_words_for_budget(32_000, "standard")
        self.assertEqual(result.mode, "segmented")
        self.assertGreater(len(result.segments), 1)
        self.assertLess(cap, LONG_INPUT_SEGMENT_WORDS)
        for segment in result.segments:
            self.assertLessEqual(segment.word_count, cap)

    def test_multiple_chapter_titles_segment_without_merging_them_together(self):
        text = (
            "Chapter 1\n\n"
            + block_text(220)
            + "\n\nChapter 2\n\n"
            + block_text(220)
        )
        result = plan(text, call_budget=64000)
        self.assertEqual(result.mode, "segmented")
        self.assertEqual(
            [segment.section_title for segment in result.segments],
            ["Chapter 1", "Chapter 2"],
        )


class TitleRecognitionTests(unittest.TestCase):
    def test_markdown_and_chapter_titles_are_recorded(self):
        text = (
            "## Chapter 1\n\n"
            + block_text(200)
            + "\n\nPart II\n\n"
            + block_text(200)
            + "\n\n第3章\n\n"
            + block_text(200)
        )
        # A budget below two blocks' combined estimate keeps every titled
        # block its own segment, so each section title survives the plan.
        result = plan(text, call_budget=3072)
        self.assertEqual(result.mode, "segmented")
        titles = [segment.section_title for segment in result.segments]
        self.assertTrue(any("Chapter 1" in title for title in titles))
        self.assertTrue(any("Part II" in title for title in titles))
        self.assertTrue(any("第3章" in title for title in titles))

    def test_title_lines_are_not_body_blocks(self):
        text = "## Chapter 1\n\n" + block_text(80)
        result = plan(text, call_budget=16000)
        blocks = [block for segment in result.segments for block in segment.blocks]
        self.assertFalse(any("Chapter 1" in block for block in blocks))

    def test_single_newline_chapters_are_detected(self):
        text = (
            "Chapter 1\n"
            + block_text(220)
            + "\nChapter 2\n"
            + block_text(220)
        )
        result = plan(text, call_budget=32_000)
        self.assertEqual(result.mode, "segmented")
        self.assertEqual(
            [segment.section_title for segment in result.segments],
            ["Chapter 1", "Chapter 2"],
        )


class BlockMergingTests(unittest.TestCase):
    def test_short_blocks_premerge_without_crossing_titles(self):
        text = "\n\n".join(block_text(40) for _ in range(9))
        result = plan(text, call_budget=32000)
        # 40-word blocks merge until >= 60 words (pairs), so 9 blocks -> 5 groups.
        total_blocks = sum(len(segment.blocks) for segment in result.segments)
        self.assertEqual(total_blocks, 9)
        self.assertLess(len(result.segments), 9)

    def test_premerge_never_crosses_section_titles(self):
        text = (
            block_text(30)
            + "\n\n## Next\n\n"
            + block_text(30)
        )
        result = plan(text, call_budget=32000)
        segments_with_blocks = [s for s in result.segments if s.blocks]
        self.assertGreaterEqual(len(segments_with_blocks), 1)
        for segment in result.segments:
            self.assertLessEqual(len(segment.blocks), 2)


class OversizedBlockTests(unittest.TestCase):
    def test_oversized_block_splits_at_sentence_boundaries(self):
        text = block_text(MAX_SEGMENT_WORDS + 500)
        result = plan(text, call_budget=8000)
        self.assertEqual(result.mode, "segmented")
        self.assertGreater(len(result.segments), 1)
        for segment in result.segments:
            self.assertLessEqual(segment.word_count, MAX_SEGMENT_WORDS)
        self.assertFalse(result.warnings)  # sentence split is silent

    def test_single_endless_sentence_hard_splits_with_warning(self):
        text = "word " * (MAX_SEGMENT_WORDS + 100)
        result = plan(text, call_budget=8000)
        self.assertTrue(any("按词硬切" in warning for warning in result.warnings))
        for segment in result.segments:
            self.assertLessEqual(segment.word_count, MAX_SEGMENT_WORDS)


class PackingBudgetTests(unittest.TestCase):
    def test_segment_count_is_stable_and_within_limits(self):
        text = long_text(30, 200)
        first = plan(text, call_budget=32000)
        second = plan(text, call_budget=32000)
        self.assertEqual(len(first.segments), len(second.segments))
        self.assertGreater(len(first.segments), 1)
        for segment in first.segments:
            self.assertLessEqual(segment.word_count, MAX_SEGMENT_WORDS)
            _out_min, out_max = _segment_output_estimate(
                len(segment.blocks), segment.exercise_quota
            )
            self.assertLessEqual(out_max, first.safe_budget)

    def test_too_many_segments_raises_clear_error(self):
        text = long_text(MAX_SEGMENTS + 1, 100)
        with self.assertRaises(ModelError) as caught:
            plan(text, call_budget=256)
        self.assertEqual(caught.exception.status, 413)
        self.assertIn(str(MAX_SEGMENTS), str(caught.exception))

    def test_context_overflow_triggers_segmentation(self):
        text = long_text(2, 60)
        result = plan(text, call_budget=16000, window=2000)
        self.assertEqual(result.mode, "segmented")


class QuotaAllocationTests(unittest.TestCase):
    def test_largest_remainder_keeps_total_and_minimum(self):
        quotas = _allocate_quotas(10, [3000, 1000])
        self.assertEqual(sum(value for value in quotas if value), 10)
        self.assertTrue(all(value >= 1 for value in quotas))

    def test_fewer_exercises_than_segments_stays_exact(self):
        quotas = _allocate_quotas(2, [500, 400, 100])
        self.assertEqual([value for value in quotas if value].__len__(), 2)

    def test_plan_allocates_exact_total_quota(self):
        text = long_text(8, 250)
        result = plan(text, call_budget=32000, exercise_count=20)
        total_quota = sum(segment.exercise_quota or 0 for segment in result.segments)
        self.assertEqual(total_quota, 20)
        self.assertTrue(all((segment.exercise_quota or 0) >= 1 for segment in result.segments))

    def test_band_mode_has_no_quota(self):
        text = long_text(8, 250)
        result = plan(text, call_budget=32000, exercise_count=None, level="many")
        self.assertTrue(all(segment.exercise_quota is None for segment in result.segments))


class PromptBlockTests(unittest.TestCase):
    def test_precise_mode_reuses_exact_count_wording(self):
        block = build_segment_practice_block(7, "medium", 1000)
        self.assertIn("Requested exercise count: 7", block)
        self.assertIn("create exactly 7 exercises", block)

    def test_band_mode_uses_per_segment_bounds(self):
        block = build_segment_practice_block(None, "medium", 1000)
        self.assertIn("Practice volume: medium", block)
        self.assertIn("At least half of the exercises must be `choice`.", block)

    def test_focus_presets_are_injected(self):
        message = build_segment_user_message(
            segment_index=0,
            total_segments=3,
            word_count=100,
            section_title="Chapter 1",
            previous_summary=None,
            analysis_depth="standard",
            exercise_quota=None,
            exercise_level="medium",
            focus_presets=["kaoyan"],
            focus="",
            title_hint="A book",
            source_hint="",
            blocks=[block_text(80)],
        )
        self.assertIn("EXTRA LEARNING FOCUS", message)
        self.assertIn("[考研英语 · kaoyan]", message)
        self.assertIn("[B1]", message)


class AlignTests(unittest.TestCase):
    def test_equal_counts_overwrite_en_with_warning(self):
        blocks = ["First block text.", "Second block text."]
        data = {
            "paragraphs": [
                {"index": 1, "en": "rewritten text", "cn": "译文一"},
                {"index": 2, "en": "Second block text.", "cn": "译文二"},
            ]
        }
        missing: dict = {}
        warnings: list = []
        align_en_to_source(blocks, data, missing, warnings)
        self.assertEqual(data["paragraphs"][0]["en"], "First block text.")
        self.assertEqual(len(warnings), 1)
        self.assertFalse(missing)

    def test_mismatched_counts_align_and_record_missing(self):
        blocks = ["Alpha sentence.", "Beta sentence.", "Gamma sentence."]
        data = {
            "paragraphs": [
                {"index": 1, "en": "Alpha sentence.", "cn": "甲"},
                {"index": 2, "en": "Beta sentence.", "cn": "乙"},
            ]
        }
        missing: dict = {}
        warnings: list = []
        align_en_to_source(blocks, data, missing, warnings)
        self.assertEqual(len(data["paragraphs"]), 3)
        self.assertIn(2, missing)
        self.assertEqual(data["paragraphs"][2]["cn"], "")

    def test_extra_model_paragraph_merges_into_closest_block(self):
        blocks = ["Alpha sentence.", "Beta sentence."]
        data = {
            "paragraphs": [
                {"index": 1, "en": "Alpha sentence.", "cn": "甲"},
                {"index": 2, "en": "Beta sentence.", "cn": "乙"},
                {"index": 3, "en": "Extra stray paragraph.", "cn": "丁"},
            ]
        }
        missing: dict = {}
        warnings: list = []
        align_en_to_source(blocks, data, missing, warnings)
        self.assertEqual(len(data["paragraphs"]), 2)
        self.assertFalse(missing)
        self.assertTrue(any("并入" in warning for warning in warnings))


class MergeTests(unittest.TestCase):
    def make_result(self, index, section, paragraph_count, extra_terms, words=70):
        return {
            "index": index,
            "section_title": section,
            "data": {
                "paragraphs": [
                    {
                        "index": 99,
                        "topic": "主题",
                        "reading_note": "",
                        "en": f"Block {index}-{number}. {block_text(words)}",
                        "cn": "译文",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                    for number in range(paragraph_count)
                ],
                "exercises": [],
                "vocab_summary": {"notes": "", "extra_items": [
                    {"term": term} for term in extra_terms
                ]},
            },
            "warnings": ["测试警告"],
            "segment_summary": f"第 {index + 1} 段摘要",
            "key_terms": ["term"],
        }

    def test_merge_renumbers_and_builds_sections(self):
        results = [
            self.make_result(0, "Chapter 1", 2, ["Mitigate"]),
            self.make_result(1, "Chapter 1", 3, ["mitigate", "Policy"]),
            self.make_result(2, "Chapter 2", 1, ["Risk"]),
        ]
        meta = {"title_en": "Merged", "title_cn": "合并"}
        merged, warnings = merge_segments(results, meta=meta, vocab_notes="整体词汇")
        indices = [paragraph["index"] for paragraph in merged["paragraphs"]]
        self.assertEqual(indices, [1, 2, 3, 4, 5, 6])
        self.assertEqual(
            merged["sections"],
            [
                {"title": "Chapter 1", "start": 1, "end": 2},
                {"title": "Chapter 2", "start": 3, "end": 5},
                {"title": "Chapter 3", "start": 6, "end": 6},
            ],
        )
        terms = [item["term"] for item in merged["vocab_summary"]["extra_items"]]
        self.assertEqual(terms, ["Mitigate", "Policy", "Risk"])
        self.assertTrue(any("[第 1/3 段]" in warning for warning in warnings))

    def test_finalize_study_validates_and_keeps_sections(self):
        results = [self.make_result(0, "Chapter 1", 1, [])]
        meta = {
            "title_en": "Final",
            "title_cn": "最终",
            "source": "Test",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing",
            "background": "",
            "reading_question": "整篇在讲什么？",
            "argument_map": [{"label": "一", "text": "第一步。"}],
        }
        merged, _warnings = merge_segments(results, meta=meta, vocab_notes="")
        data, warnings = finalize_study(merged, exercise_level="medium")
        self.assertEqual(data["paragraphs"][0]["index"], 1)
        self.assertEqual(data["sections"], [{"title": "Chapter 1", "start": 1, "end": 1}])
        self.assertIn("meta", data)

    def test_untitled_segments_still_build_synthetic_sections(self):
        results = [
            self.make_result(0, "", 2, []),
            self.make_result(1, "", 1, []),
        ]
        merged, _warnings = merge_segments(
            results,
            meta={"title_en": "Long text", "title_cn": "长文"},
            vocab_notes="",
        )
        self.assertEqual(
            merged["sections"],
            [
                {"title": "Chapter 1", "start": 1, "end": 2},
                {"title": "Chapter 2", "start": 3, "end": 3},
            ],
        )

    def test_every_parsed_segment_gets_a_page_even_when_titles_are_missing(self):
        titles = [
            "Chapter 1",
            "Chapter 1",
            "Chapter 2",
            "Chapter 3",
            "Chapter 3",
            "Chapter 4",
            "Chapter 5",
            "Chapter 10",
            "Chapter 6",
        ]
        results = [
            self.make_result(index, title, 1, [])
            for index, title in enumerate(titles)
        ]
        merged, _warnings = merge_segments(
            results,
            meta={
                "title_en": "Nine sections",
                "title_cn": "九段长文",
                "source": "Test",
                "difficulty": "外刊进阶 / C1",
                "category": "Testing",
                "background": "",
                "reading_question": "九段如何展开？",
                "argument_map": [{"label": "一", "text": "逐步展开。"}],
            },
            vocab_notes="",
        )
        self.assertEqual(len(merged["sections"]), 9)
        self.assertEqual(
            [row["start"] for row in merged["sections"]],
            list(range(1, 10)),
        )
        self.assertEqual(
            [row["end"] for row in merged["sections"]],
            list(range(1, 10)),
        )
        self.assertEqual(
            [row["title"] for row in merged["sections"]],
            [f"Chapter {number}" for number in range(1, 10)],
        )
        finalized, _final_warnings = finalize_study(merged, exercise_level="medium")
        self.assertEqual(finalized["sections"], merged["sections"])

    def test_unique_ordered_source_titles_are_preserved(self):
        results = [
            self.make_result(0, "Chapter 1", 1, []),
            self.make_result(1, "Part II", 1, []),
        ]
        merged, _warnings = merge_segments(
            results,
            meta={"title_en": "Ordered titles", "title_cn": "有序标题"},
            vocab_notes="",
        )
        self.assertEqual(
            [row["title"] for row in merged["sections"]],
            ["Chapter 1", "Part II"],
        )

    def test_short_paragraph_merge_combines_content_and_remaps_exercises(self):
        paragraphs = [
            {
                "index": 1,
                "topic": "第一主题",
                "reading_note": "第一条提示。",
                "en": "short words " * 10,
                "cn": "第一段。",
                "vocab": [{"term": "short"}],
                "short_sentences": [{"en": "short words"}],
                "grammar": [],
                "exercises": [{"type": "choice", "_paragraph": 1}],
                "c2e_practice": [],
            },
            {
                "index": 2,
                "topic": "第二主题",
                "reading_note": "第二条提示。",
                "en": "more words " * 10,
                "cn": "第二段。",
                "vocab": [{"term": "more"}],
                "short_sentences": [],
                "grammar": [{"point": "比较结构"}],
                "exercises": [{"type": "cloze", "_paragraph": 2}],
                "c2e_practice": [{"prompt_cn": "翻译第二段。"}],
            },
        ]
        merged, index_map = merge_short_paragraphs(paragraphs, start_index=5)
        self.assertEqual(len(merged), 1)
        self.assertEqual(index_map, {1: 5, 2: 5})
        paragraph = merged[0]
        self.assertEqual(paragraph["index"], 5)
        self.assertEqual(paragraph["topic"], "第一主题")
        self.assertIn("short words", paragraph["en"])
        self.assertIn("more words", paragraph["en"])
        self.assertEqual([item["term"] for item in paragraph["vocab"]], ["short", "more"])
        self.assertEqual(len(paragraph["short_sentences"]), 1)
        self.assertEqual(paragraph["grammar"][0]["point"], "比较结构")
        self.assertEqual(
            [item["_paragraph"] for item in paragraph["exercises"]],
            [5, 5],
        )
        self.assertEqual(paragraph["c2e_practice"][0]["_paragraph"], 5)
        self.assertIn("第一条提示。 第二条提示。", paragraph["reading_note"])

    def test_short_paragraph_does_not_merge_past_the_word_cap(self):
        paragraphs = [
            {"index": 1, "en": "long words " * 100},
            {"index": 2, "en": "short words " * 60},
        ]
        merged, _index_map = merge_short_paragraphs(paragraphs)
        self.assertEqual(len(merged), 2)
        self.assertGreater(
            len((paragraphs[0]["en"] + paragraphs[1]["en"]).split()),
            MAX_PARAGRAPH_WORDS,
        )

    def test_merge_segments_never_combines_paragraphs_across_sections(self):
        results = [
            self.make_result(0, "Chapter 1", 1, [], words=10),
            self.make_result(1, "Chapter 2", 1, [], words=10),
        ]
        merged, _warnings = merge_segments(
            results,
            meta={"title_en": "Two sections", "title_cn": "两段"},
            vocab_notes="",
        )
        self.assertEqual(len(merged["paragraphs"]), 2)
        self.assertEqual(
            merged["sections"],
            [
                {"title": "Chapter 1", "start": 1, "end": 1},
                {"title": "Chapter 2", "start": 2, "end": 2},
            ],
        )

    def test_top_level_exercise_follows_its_merged_paragraph(self):
        result = self.make_result(0, "Chapter 1", 2, [], words=10)
        for number, paragraph in enumerate(result["data"]["paragraphs"], start=1):
            paragraph["index"] = number
        result["data"]["exercises"] = [
            {"type": "choice", "prompt_en": "second paragraph", "_paragraph": 2}
        ]
        merged, _warnings = merge_segments(
            [result],
            meta={"title_en": "Mapped", "title_cn": "映射"},
            vocab_notes="",
        )
        self.assertEqual(len(merged["paragraphs"]), 1)
        self.assertEqual(merged["exercises"][0]["_paragraph"], 1)


class MetaSynthesisTests(unittest.TestCase):
    def make_infos(self):
        return [
            {
                "index": 1,
                "total": 2,
                "section_title": "Chapter 1",
                "start": 1,
                "end": 2,
                "segment_summary": "第一段摘要",
                "key_terms": ["term"],
            },
            {
                "index": 2,
                "total": 2,
                "section_title": "Chapter 2",
                "start": 3,
                "end": 4,
                "segment_summary": "第二段摘要",
                "key_terms": [],
            },
        ]

    def test_synthesize_meta_parses_model_output(self):
        config = {
            "model": "meta-model",
            "api_mode": "chat",
            "currency": "USD",
            "model_max_tokens": 16000,
            "max_tokens": 16000,
        }
        with patch("workbench.llm.merge.call_model", return_value=META_PAYLOAD):
            meta, notes, _usage, calls = synthesize_meta(
                self.make_infos(), title_hint="", source_hint="", config=config
            )
        self.assertEqual(meta["title_en"], "A segmented book")
        self.assertEqual(notes, "整体词汇说明。")
        self.assertGreater(calls, 0)

    def test_fallback_meta_uses_summaries(self):
        meta, notes = fallback_meta(self.make_infos(), title_hint="", source_hint="")
        self.assertEqual(len(meta["argument_map"]), 2)
        self.assertIn("整体论证结构", meta["reading_question"])
        self.assertEqual(notes, "")


class AutoConversionTests(unittest.TestCase):
    def test_second_output_limit_converts_to_segmented(self):
        first = truncation_error(16_000)
        second = truncation_error(32_000)
        article = block_text(60)
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "convert-model",
            "api_mode": "chat",
            "max_tokens": 16000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[first, second, segment_payload([article])],
        ), patch(
            "workbench.llm.merge.call_model",
            side_effect=[META_PAYLOAD],
        ):
            data, warnings, meta = analyze_article(article, config)
        self.assertEqual(meta["analysis_mode"], "segmented")
        self.assertTrue(any("自动转为分段解析" in warning for warning in warnings), warnings)
        self.assertEqual(data["meta"]["title_en"], "A segmented book")

    def test_single_call_with_low_source_coverage_falls_back_to_segmented(self):
        article = block_text(600)
        partial = article[: int(len(article) * 0.3)]
        truncated_payload = json.dumps(
            {
                "meta": {"title_en": "Partial", "title_cn": "部分", "source": "Test"},
                "paragraphs": [
                    {
                        "index": 1,
                        "topic": "部分",
                        "reading_note": "",
                        "en": partial,
                        "cn": "译文",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                ],
                "exercises": [],
                "vocab_summary": {"notes": ""},
            },
            ensure_ascii=False,
        )
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "coverage-model",
            "api_mode": "chat",
            "max_tokens": 16000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[truncated_payload, segment_payload([article])],
        ), patch(
            "workbench.llm.merge.call_model",
            side_effect=[META_PAYLOAD],
        ):
            data, warnings, meta = analyze_article(article, config)
        self.assertEqual(meta["analysis_mode"], "segmented")
        self.assertTrue(any("只覆盖了原文约" in warning for warning in warnings), warnings)
        self.assertEqual(data["paragraphs"][0]["en"].strip(), article.strip())

    def test_segment_states_record_paragraph_counts(self):
        from workbench.llm.chain import normalize_model_chain
        from workbench.llm.merge import run_segmented_analysis

        text = long_text(30, 160)
        config = normalize_model_chain(
            [
                {
                    "base_url": "https://example.invalid/v1",
                    "api_key": "fake",
                    "model": "state-model",
                    "api_mode": "chat",
                    "max_tokens": 16000,
                    "timeout_seconds": 30,
                }
            ],
            fallback_limit=0,
            max_attempts=1,
        )

        def fake_run(config, messages, exercise_level=None, preprocess=None):
            user = messages[1]["content"]
            blocks = re.findall(r"\[B\d+\]\s*(.*?)(?=\n\[B\d+\]|\n</SEGMENT>|$)", user, re.S)
            data = {
                "meta": {"title_en": "x", "title_cn": "x", "source": "x"},
                "paragraphs": [
                    {
                        "index": index + 1,
                        "topic": "t",
                        "reading_note": "",
                        "en": block.strip(),
                        "cn": "译文",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                    for index, block in enumerate(blocks)
                ],
                "exercises": [],
                "vocab_summary": {"notes": ""},
            }
            if preprocess:
                data = preprocess(data)
            return data, [], {
                "model": "state-model",
                "api_mode": "chat",
                "currency": "USD",
                "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30, "usage_reported": True},
                "calls": 1,
                "estimated_cost": 0.0001,
            }

        with patch("workbench.llm.merge.call_model", side_effect=[META_PAYLOAD]):
            data, warnings, meta = run_segmented_analysis(
                text,
                config,
                call_budget=16000,
                title_hint="",
                source_hint="",
                focus="",
                exercise_count=None,
                exercise_level="medium",
                focus_ids=[],
                depth="standard",
                learner_description="",
                normalize_level="medium",
                public_chain=[],
                prior_attempts=None,
                extra_warnings=None,
                run_with_model=fake_run,
            )
        states = meta["segment_states"]
        self.assertGreater(len(states), 1)
        for state in states:
            self.assertGreaterEqual(state["paragraphs"], 1)
            self.assertGreater(state["words"], 0)
        self.assertEqual(len(data["paragraphs"]), 30)

    def test_segment_validation_failure_splits_and_retries(self):
        from workbench.llm.chain import normalize_model_chain
        from workbench.llm.errors import ModelError
        from workbench.llm.merge import run_segmented_analysis

        text = long_text(10, 260)
        config = normalize_model_chain(
            [
                {
                    "base_url": "https://example.invalid/v1",
                    "api_key": "fake",
                    "model": "validation-model",
                    "api_mode": "chat",
                    "max_tokens": 16000,
                    "timeout_seconds": 30,
                }
            ],
            fallback_limit=0,
            max_attempts=1,
        )

        def fake_run(config, messages, exercise_level=None, preprocess=None):
            user = messages[1]["content"]
            blocks = re.findall(r"\[B\d+\]\s*(.*?)(?=\n\[B\d+\]|\n</SEGMENT>|$)", user, re.S)
            if len(blocks) > 2:
                # A big segment "fails validation" so the runner halves it.
                raise ModelError(
                    "精读 JSON 含无法局部安全修复的字段：模拟校验失败",
                    422,
                    kind="validation",
                    calls=1,
                )
            data = {
                "meta": {"title_en": "x", "title_cn": "x", "source": "x"},
                "paragraphs": [
                    {
                        "index": index + 1,
                        "topic": "t",
                        "reading_note": "",
                        "en": block.strip(),
                        "cn": "译文",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                    for index, block in enumerate(blocks)
                ],
                "exercises": [],
                "vocab_summary": {"notes": ""},
            }
            if preprocess:
                data = preprocess(data)
            return data, [], {
                "model": "validation-model",
                "api_mode": "chat",
                "currency": "USD",
                "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30, "usage_reported": True},
                "calls": 1,
                "estimated_cost": 0.0001,
            }

        with patch("workbench.llm.merge.call_model", side_effect=[META_PAYLOAD]):
            data, warnings, meta = run_segmented_analysis(
                text,
                config,
                call_budget=16000,
                title_hint="",
                source_hint="",
                focus="",
                exercise_count=None,
                exercise_level="medium",
                focus_ids=[],
                depth="standard",
                learner_description="",
                normalize_level="medium",
                public_chain=[],
                prior_attempts=None,
                extra_warnings=None,
                run_with_model=fake_run,
            )
        self.assertTrue(
            any("未通过校验" in warning and "对半再切" in warning for warning in warnings),
            warnings,
        )
        self.assertEqual(len(data["paragraphs"]), 10)

    def test_segment_output_limit_splits_immediately_without_budget_escalation(self):
        from workbench.llm.chain import normalize_model_chain
        from workbench.llm.errors import ModelError
        from workbench.llm.merge import run_segmented_analysis

        text = long_text(30, 160)
        config = normalize_model_chain(
            [
                {
                    "base_url": "https://example.invalid/v1",
                    "api_key": "fake",
                    "model": "split-model",
                    "api_mode": "chat",
                    "max_tokens": 16000,
                    "timeout_seconds": 30,
                }
            ],
            fallback_limit=0,
            max_attempts=1,
        )
        attempted_words = []

        def fake_run(config, messages, exercise_level=None, preprocess=None):
            user = messages[1]["content"]
            blocks = re.findall(
                r"\[B\d+\]\s*(.*?)(?=\n\[B\d+\]|\n</SEGMENT>|$)",
                user,
                re.S,
            )
            words = sum(len(block.split()) for block in blocks)
            attempted_words.append(words)
            if words > 420:
                raise ModelError(
                    "模拟输出截断",
                    422,
                    kind="output_limit",
                    calls=1,
                )
            data = {
                "meta": {"title_en": "x", "title_cn": "x", "source": "x"},
                "paragraphs": [
                    {
                        "index": index + 1,
                        "topic": "t",
                        "reading_note": "",
                        "en": block.strip(),
                        "cn": "译文",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                    for index, block in enumerate(blocks)
                ],
                "exercises": [],
                "vocab_summary": {"notes": ""},
            }
            if preprocess:
                data = preprocess(data)
            return data, [], {
                "model": "split-model",
                "api_mode": "chat",
                "currency": "USD",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "total_tokens": 30,
                    "usage_reported": True,
                },
                "calls": 1,
                "estimated_cost": 0.0001,
            }

        with patch("workbench.llm.merge.call_model", side_effect=[META_PAYLOAD]):
            data, warnings, meta = run_segmented_analysis(
                text,
                config,
                call_budget=16000,
                title_hint="",
                source_hint="",
                focus="",
                exercise_count=None,
                exercise_level="medium",
                focus_ids=[],
                depth="standard",
                learner_description="",
                normalize_level="medium",
                public_chain=[],
                prior_attempts=None,
                extra_warnings=None,
                run_with_model=fake_run,
            )
        self.assertEqual(len(data["paragraphs"]), 30)
        self.assertTrue(
            any("输出仍超出预算" in warning for warning in warnings), warnings
        )
        self.assertFalse(
            any("单次最大输出 tokens 不足" in warning for warning in warnings),
            warnings,
        )
        self.assertTrue(attempted_words)
        self.assertTrue(any(words > 420 for words in attempted_words))
        self.assertTrue(any(words <= 420 for words in attempted_words))

    def test_coverage_fallback_failure_keeps_the_single_result(self):
        article = block_text(600)
        partial = article[: int(len(article) * 0.3)]
        truncated_payload = json.dumps(
            {
                "meta": {"title_en": "Partial", "title_cn": "部分", "source": "Test"},
                "paragraphs": [
                    {
                        "index": 1,
                        "topic": "部分",
                        "reading_note": "",
                        "en": partial,
                        "cn": "译文",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [],
                        "c2e_practice": [],
                    }
                ],
                "exercises": [],
                "vocab_summary": {"notes": ""},
            },
            ensure_ascii=False,
        )
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "coverage-fail-model",
            "api_mode": "chat",
            "max_tokens": 16000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[truncated_payload, "not json", "not json", "not json", "not json"],
        ), patch(
            "workbench.llm.merge.call_model",
            side_effect=[META_PAYLOAD],
        ):
            data, warnings, meta = analyze_article(article, config)
        self.assertEqual(meta["analysis_mode"], "single")
        self.assertEqual(len(data["paragraphs"]), 1)
        self.assertTrue(
            any("分段补全失败" in warning for warning in warnings), warnings
        )


class PreValidationNormalizationTests(unittest.TestCase):
    """Missing inferable fields and unusable items must not fail the job."""

    def test_inferable_exercise_fields_are_filled_before_validation(self):
        from workbench.core.validation import validate_study_fields
        from workbench.llm.normalize import prepare_study_for_validation

        data = {
            "meta": {
                "title_en": "T",
                "title_cn": "标题",
                "source": "S",
                "difficulty": "d",
                "category": "c",
                "background": "",
                "reading_question": "",
            },
            "paragraphs": [
                {
                    "index": 1,
                    "en": "The committee examined the evidence carefully.",
                    "cn": "委员会仔细审查了证据。",
                    "exercises": [
                        {"prompt": "为什么委员会要审查证据？", "options": ["a", "b", "c"], "answer": "A"},
                        {"prompt_en": "What does the writer imply?", "answer": "The writer implies doubt."},
                        {"options": ["x", "y", "z"]},
                    ],
                    "c2e_practice": [{"prompt_en": "翻译这句话。"}],
                    "short_sentences": [
                        {"en": "examined the evidence carefully", "cn": "仔细审查证据"},
                        {"en": "not in the source at all", "cn": "不在原文"},
                    ],
                }
            ],
            "exercises": [],
        }
        prepared = prepare_study_for_validation(data)
        paragraph = prepared["paragraphs"][0]
        self.assertEqual([item["type"] for item in paragraph["exercises"]], ["choice", "cloze"])
        self.assertTrue(paragraph["exercises"][0]["prompt_cn"])
        self.assertEqual(paragraph["exercises"][1]["answer_en"], "The writer implies doubt.")
        self.assertEqual(paragraph["c2e_practice"], [])
        self.assertEqual(
            [item["en"] for item in paragraph["short_sentences"]],
            ["examined the evidence carefully"],
        )
        self.assertEqual(validate_study_fields(prepared), [])

    def test_analyze_accepts_a_model_that_omits_exercise_fields(self):
        payload = json.dumps(
            {
                "meta": {"title_en": "Lenient", "title_cn": "宽容", "source": "Test"},
                "paragraphs": [
                    {
                        "index": 1,
                        "en": "A short article about a committee and its careful evidence.",
                        "cn": "一篇关于委员会及其谨慎证据的短文。",
                        "exercises": [
                            {"prompt": "委员会做了什么？", "options": ["a", "b", "c"], "answer": "B"}
                        ],
                        "c2e_practice": [],
                        "short_sentences": [],
                    }
                ],
                "exercises": [],
            },
            ensure_ascii=False,
        )
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "lenient-model",
            "api_mode": "chat",
            "max_tokens": 16000,
            "timeout_seconds": 30,
        }
        with patch("workbench.llm.analyze.call_model", return_value=payload):
            data, warnings, meta = analyze_article(
                "A short article about a committee and its careful evidence. " * 4,
                config,
            )
        self.assertEqual(meta["analysis_mode"], "single")
        exercise = data["paragraphs"][0]["exercises"][0]
        self.assertEqual(exercise["type"], "choice")
        self.assertTrue(exercise["prompt_cn"])


class CheckpointFileTests(unittest.TestCase):
    def test_checkpoint_write_and_read_roundtrip(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "job-1"
            checkpoints = SegmentCheckpointFiles(directory)
            checkpoints.save_plan(
                "hash-1",
                {"total": 1, "call_budget": 16000, "safe_budget": 12800},
                ["block"],
            )
            checkpoints.write_segment(0, {"index": 0, "data": {"paragraphs": []}})
            stored = checkpoints.load_plan()
            self.assertEqual(stored["plan_hash"], "hash-1")
            self.assertEqual(checkpoints.read_segment(0)["index"], 0)
            self.assertIsNone(checkpoints.read_segment(1))
            disabled = SegmentCheckpointFiles(None)
            self.assertIsNone(disabled.load_plan())
            self.assertIsNone(disabled.read_segment(0))


class EstimateSegmentTests(unittest.TestCase):
    def test_estimate_reports_segmented_fields(self):
        text = long_text(40, 200)
        chain = [
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "estimate-model",
                "max_tokens": 16000,
                "input_price_per_million": 2,
                "output_price_per_million": 8,
                "currency": "USD",
            }
        ]
        estimate = estimate_article_request(text, chain, exercise_level="medium")
        self.assertEqual(estimate["analysis_mode"], "segmented")
        total = estimate["segment_plan"]["total"]
        self.assertGreaterEqual(total, 1)
        self.assertEqual(estimate["estimated_calls_expected"], round(total * 1.2) + 1)
        self.assertEqual(estimate["estimated_calls_max"], total * 2 + 1)
        self.assertGreater(estimate["estimated_input_tokens"], 0)
        self.assertGreater(estimate["currencies"]["USD"]["maximum"], 0)

    def test_short_text_keeps_single_fields(self):
        text = long_text(2, 60)
        chain = [
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "estimate-model",
                "max_tokens": 16000,
                "input_price_per_million": 2,
                "output_price_per_million": 8,
                "currency": "USD",
            }
        ]
        estimate = estimate_article_request(text, chain, exercise_level="medium")
        self.assertEqual(estimate["analysis_mode"], "single")
        self.assertIsNone(estimate["segment_plan"])
        self.assertEqual(
            estimate["estimated_calls_expected"],
            estimate["estimated_calls_max"],
        )


if __name__ == "__main__":
    unittest.main()
