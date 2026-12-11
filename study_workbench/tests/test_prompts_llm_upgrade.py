from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.llm.client import (
    ModelError,
    _provider_token_limit,
    analyze_article,
    call_model,
    estimate_article_request,
)
from workbench.llm.prompts import (
    DEFAULT_ANALYSIS_DEPTH,
    DEFAULT_EXERCISE_COUNT,
    MAX_EXERCISE_COUNT,
    MIN_EXERCISE_COUNT,
    PROMPT_VERSION,
    SYSTEM_PROMPT_BY_DEPTH,
    SYSTEM_PROMPT_COMMON,
    build_system_prompt,
    build_user_prompt,
    default_exercise_count,
    normalize_exercise_count,
)


ARTICLE = "This is a complete sentence with useful analysis. " * 20

DEPTH_QUOTA_PATTERN = re.compile(
    r"(?:about|exactly|create|write|give|use)\s+\d+\s*(?:[-–—]\s*\d+\s*)?exercises?"
    r"|exercise\s+policy"
    r"|\d+\s*(?:[-–—]\s*\d+\s*)?exercises?\b",
    re.IGNORECASE,
)


def sample_study() -> dict:
    return {
        "meta": {
            "title_en": "A test article",
            "title_cn": "测试文章",
            "source": "Test Journal / 2026-12-07",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing / Tests",
            "background": "这是一段用于测试工作台的背景说明。",
            "reading_question": "这篇文章如何推进论证？",
            "argument_map": [
                {"label": "现象", "text": "先提出一个现象。"},
                {"label": "解释", "text": "随后解释成因。"},
            ],
        },
        "paragraphs": [
            {
                "index": 1,
                "topic": "现象",
                "reading_note": "注意开场的转折。",
                "en": "A careful reader notices how the argument changes direction.",
                "cn": "细心的读者会注意到论证如何改变方向。",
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


def api_config(**overrides) -> dict:
    config = {
        "base_url": "https://example.invalid/v1",
        "api_key": "fake",
        "model": "upgrade-model",
        "api_mode": "chat",
        "max_tokens": 16_000,
        "model_max_tokens": 128_000,
        "context_window": 1_000_000,
        "timeout_seconds": 30,
        "auto_repair_json": True,
    }
    config.update(overrides)
    return config


def truncation_error(*, input_tokens: int = 100, output_tokens: int = 16_000, calls: int = 1) -> ModelError:
    return ModelError(
        "模型输出达到长度上限，精读 JSON 被截断。",
        422,
        "finish_reason=length",
        kind="output_limit",
        usage={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "usage_reported": True,
            "estimated": False,
            "mode": "chat",
        },
        calls=calls,
    )


class ExerciseCountContractTests(unittest.TestCase):
    def test_constants_match_frontend_range(self):
        self.assertEqual(MIN_EXERCISE_COUNT, 5)
        self.assertEqual(MAX_EXERCISE_COUNT, 40)
        self.assertEqual(DEFAULT_EXERCISE_COUNT, 14)
        self.assertEqual(DEFAULT_ANALYSIS_DEPTH, "standard")
        self.assertEqual(PROMPT_VERSION, "english-periodical-study-workbench-v3")

    def test_none_and_blank_fall_back_to_depth_default(self):
        self.assertEqual(normalize_exercise_count(None), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count(""), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count("   "), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(
            normalize_exercise_count(None, depth="basic"),
            default_exercise_count("basic"),
        )
        self.assertEqual(
            normalize_exercise_count("", depth="advanced"),
            default_exercise_count("advanced"),
        )

    def test_valid_values_are_clamped_to_5_40(self):
        self.assertEqual(normalize_exercise_count(5), 5)
        self.assertEqual(normalize_exercise_count(40), 40)
        self.assertEqual(normalize_exercise_count(23), 23)
        self.assertEqual(normalize_exercise_count("23"), 23)
        self.assertEqual(normalize_exercise_count(3), MIN_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count(99), MAX_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count(-10), MIN_EXERCISE_COUNT)

    def test_invalid_values_fall_back_to_default(self):
        self.assertEqual(normalize_exercise_count("many"), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count("12.5"), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count(object()), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count(True), DEFAULT_EXERCISE_COUNT)
        self.assertEqual(normalize_exercise_count(float("nan")), DEFAULT_EXERCISE_COUNT)

    def test_default_exercise_count_is_only_a_fallback(self):
        self.assertEqual(default_exercise_count("basic"), 10)
        self.assertEqual(default_exercise_count("standard"), 14)
        self.assertGreaterEqual(default_exercise_count("advanced", ARTICLE), 16)
        # The fallback must stay inside the new hard range.
        for depth in ("basic", "standard", "advanced"):
            fallback = default_exercise_count(depth, ARTICLE)
            self.assertGreaterEqual(fallback, MIN_EXERCISE_COUNT)
            self.assertLessEqual(fallback, MAX_EXERCISE_COUNT)


class UserPromptTests(unittest.TestCase):
    def test_custom_count_is_stated_exactly(self):
        prompt = build_user_prompt(ARTICLE, exercise_count=23)
        self.assertIn("Requested exercise count: 23", prompt)
        self.assertIn("create exactly 23 exercises (not fewer, not more)", prompt)
        self.assertIn("it must NOT change the requested exercise count or exercise mix", prompt)
        self.assertIn("Analysis depth controls", prompt)
        self.assertIn("transfer examples (举一反三)", prompt)

    def test_other_custom_counts_are_not_clamped_back_to_18(self):
        for count in (5, 40):
            prompt = build_user_prompt(ARTICLE, exercise_count=count)
            self.assertIn(f"Requested exercise count: {count}", prompt)
            self.assertIn(f"create exactly {count} exercises", prompt)

    def test_depth_blocks_no_longer_contain_exercise_quotas(self):
        for depth, block in SYSTEM_PROMPT_BY_DEPTH.items():
            with self.subTest(depth=depth):
                self.assertNotIn("about 10 exercises", block)
                self.assertNotIn("about 14", block)
                self.assertNotIn("16-18 exercises", block)
                match = DEPTH_QUOTA_PATTERN.search(block)
                self.assertIsNone(
                    match,
                    f"{depth} depth block still contains an exercise quota: "
                    f"{match.group(0) if match else ''!r}",
                )
        self.assertNotIn("per the depth policy", SYSTEM_PROMPT_COMMON)
        self.assertIn("independent of the analysis depth", SYSTEM_PROMPT_COMMON)

    def test_both_settings_are_described_as_independent(self):
        prompt = build_user_prompt(ARTICLE, exercise_count=37)
        self.assertIn("Requested exercise count: 37", prompt)
        self.assertIn("it must NOT change the requested exercise count or exercise mix", prompt)


class DepthPolicyTests(unittest.TestCase):
    def test_each_depth_keeps_compatibility_markers(self):
        for depth in ("basic", "standard", "advanced"):
            prompt = build_system_prompt(depth)
            self.assertIn("ANALYSIS-DEPTH POLICY", prompt)
            self.assertIn("OUTPUT SHAPE", prompt)
            self.assertIn(depth, prompt.lower())

    def test_advanced_remains_english_first(self):
        prompt = build_system_prompt("advanced")
        self.assertIn("English-first", prompt)
        self.assertIn("stylistic", prompt)
        self.assertIn("never reduce, reshape, or skip exercises", prompt)

    def test_basic_and_standard_describe_detail_not_counts(self):
        self.assertIn("Transfer examples (举一反三)", build_system_prompt("basic"))
        self.assertIn("common pitfalls", build_system_prompt("standard"))


class EstimateAndAnalyzeCountTests(unittest.TestCase):
    def test_estimate_uses_custom_exercise_count(self):
        chain = [api_config()]
        custom = estimate_article_request(ARTICLE, chain, exercise_count=23)
        self.assertEqual(custom["exercise_count"], 23)
        low = estimate_article_request(ARTICLE, chain, exercise_count=5)
        high = estimate_article_request(ARTICLE, chain, exercise_count=40)
        self.assertEqual(low["exercise_count"], 5)
        self.assertEqual(high["exercise_count"], 40)
        self.assertLess(
            low["estimated_output_tokens_max"],
            high["estimated_output_tokens_max"],
        )

    def test_estimate_clamps_out_of_range_values(self):
        chain = [api_config()]
        self.assertEqual(estimate_article_request(ARTICLE, chain, exercise_count=3)["exercise_count"], 5)
        self.assertEqual(estimate_article_request(ARTICLE, chain, exercise_count=99)["exercise_count"], 40)


class OutputLimitRecoveryTests(unittest.TestCase):
    def test_output_limit_escalates_once_and_warns(self):
        raw = json.dumps(sample_study(), ensure_ascii=False)
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[truncation_error(), raw],
        ) as mocked:
            data, warnings, meta = analyze_article(ARTICLE, api_config())
        self.assertEqual(data["meta"]["title_en"], "A test article")
        self.assertEqual(mocked.call_count, 2)
        first_kwargs = mocked.call_args_list[0].kwargs
        second_kwargs = mocked.call_args_list[1].kwargs
        self.assertNotIn("max_tokens", first_kwargs)
        self.assertEqual(second_kwargs["max_tokens"], 32_000)
        self.assertEqual(meta["max_tokens"], 32_000)
        self.assertEqual(meta["calls"], 2)
        self.assertGreater(meta["usage"]["total_tokens"], 0)
        escalation = [warning for warning in warnings if "自动提升" in warning]
        self.assertTrue(escalation, warnings)
        self.assertIn("16000", escalation[0])
        self.assertIn("32000", escalation[0])
        self.assertIn("设置 → 模型中心 → 大模型上下文与输出", escalation[0])

    def test_escalation_is_capped_by_model_max_tokens(self):
        raw = json.dumps(sample_study(), ensure_ascii=False)
        config = api_config(max_tokens=16_000, model_max_tokens=20_000)
        with patch("workbench.llm.analyze.call_model", side_effect=[truncation_error(), raw]) as mocked:
            _data, warnings, meta = analyze_article(ARTICLE, config)
        self.assertEqual(mocked.call_args_list[1].kwargs["max_tokens"], 20_000)
        self.assertEqual(meta["max_tokens"], 20_000)
        self.assertTrue(any("自动提升" in warning for warning in warnings))

    def test_no_retry_when_model_already_at_ceiling(self):
        config = api_config(max_tokens=16_000, model_max_tokens=16_000)
        with patch("workbench.llm.analyze.call_model", side_effect=truncation_error()) as mocked:
            with self.assertRaises(ModelError) as caught:
                analyze_article(ARTICLE, config)
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(caught.exception.kind, "output_limit")
        self.assertIn("单次最大输出 tokens", str(caught.exception))
        self.assertIn("设置 → 模型中心 → 大模型上下文与输出", str(caught.exception))

    def test_second_output_limit_raises_actionable_message_and_merges_usage(self):
        first = truncation_error(input_tokens=100, output_tokens=16_000)
        second = truncation_error(input_tokens=100, output_tokens=32_000)
        with patch("workbench.llm.analyze.call_model", side_effect=[first, second]) as mocked:
            with self.assertRaises(ModelError) as caught:
                analyze_article(ARTICLE, api_config())
        exception = caught.exception
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(exception.kind, "output_limit")
        message = str(exception)
        self.assertIn("设置 → 模型中心 → 大模型上下文与输出", message)
        self.assertIn("单次最大输出 tokens", message)
        self.assertIn("32000", message)
        self.assertEqual(exception.calls, 2)
        self.assertEqual(exception.usage["total_tokens"], 48_200)
        self.assertEqual(exception.usage["output_tokens"], 48_000)

    def test_normal_path_is_not_retried(self):
        raw = json.dumps(sample_study(), ensure_ascii=False)
        with patch("workbench.llm.analyze.call_model", return_value=raw) as mocked:
            _data, warnings, meta = analyze_article(ARTICLE, api_config())
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(meta["calls"], 1)
        self.assertFalse(any("自动提升" in warning for warning in warnings))


class ProviderTokenLimitTests(unittest.TestCase):
    def test_call_model_retries_lower_on_range_limit_message(self):
        calls = []

        def fake_post(url, api_key, body, timeout, ca_file=""):
            calls.append(dict(body))
            if len(calls) == 1:
                raise ModelError(
                    "模型接口返回错误（HTTP 400）",
                    400,
                    '{"error":{"message":"max_tokens must be between 1 and 8192"}}',
                )
            return {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ]
            }

        config = api_config(max_tokens=100_000, model_max_tokens=384_000)
        with patch("workbench.llm.transport._post_json", side_effect=fake_post):
            result = call_model(config, [{"role": "user", "content": "test"}])
        self.assertEqual(result["text"], "OK")
        self.assertEqual(result["calls"], 2)
        self.assertEqual(calls[0]["max_tokens"], 100_000)
        self.assertEqual(calls[1]["max_tokens"], 8_192)

    def test_end_to_end_transport_truncation_is_recovered(self):
        raw = json.dumps(sample_study(), ensure_ascii=False)
        bodies = []

        def fake_post(url, api_key, body, timeout, ca_file=""):
            bodies.append(dict(body))
            if len(bodies) == 1:
                return {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": ""},
                            "finish_reason": "length",
                        }
                    ]
                }
            return {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": raw},
                        "finish_reason": "stop",
                    }
                ]
            }

        with patch("workbench.llm.transport._post_json", side_effect=fake_post):
            data, warnings, meta = analyze_article(ARTICLE, api_config())
        self.assertEqual(data["meta"]["title_en"], "A test article")
        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[0]["max_tokens"], 16_000)
        self.assertEqual(bodies[1]["max_tokens"], 32_000)
        self.assertTrue(any("自动提升" in warning for warning in warnings))
        self.assertEqual(meta["calls"], 2)

    def test_provider_limit_phrasings(self):
        cases = {
            '{"error":{"message":"max_tokens is too large; maximum is 32768 tokens"}}': 32_768,
            "Invalid value: max_tokens: [1, 8192]": 8_192,
            "max_tokens must be between 1 and 8192": 8_192,
            "max_tokens must be less than or equal to 8192": 8_192,
            "max_tokens must be <= 8192": 8_192,
            "max_tokens up to 8192": 8_192,
            "no more than 8192 tokens": 8_192,
            "maximum allowed output is 8192 tokens": 8_192,
        }
        for details, expected in cases.items():
            with self.subTest(details=details):
                self.assertEqual(_provider_token_limit(details, 100_000), expected)

    def test_unsafe_or_unrelated_values_are_ignored(self):
        self.assertIsNone(_provider_token_limit("maximum is 8192 tokens", 1_000))
        self.assertIsNone(_provider_token_limit("maximum is 128 tokens", 100_000))
        self.assertIsNone(_provider_token_limit("invalid api key", 100_000))
        self.assertIsNone(_provider_token_limit("max_tokens is too large", 100_000))


if __name__ == "__main__":
    unittest.main()
