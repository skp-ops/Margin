from __future__ import annotations

import gc
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.library.store import StudyLibrary  # noqa: E402
from workbench.llm.client import (
    ModelError,
    _ssl_context,
    analyze_article,
    call_model,
    estimate_article_request,
    extract_json_object,
    normalize_api_config,
    normalize_study,
)
from workbench.jobs.analysis import AnalysisJobManager  # noqa: E402
from workbench.jobs.batches import BatchManager  # noqa: E402
from workbench.core.persistence import UsageLedger  # noqa: E402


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


class LibraryTests(unittest.TestCase):
    def test_save_read_list_delete_and_secret_is_not_persisted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            entry = library.save(
                sample_study(),
                filename_hint="test-article.json",
                metadata={"model": "fake-model", "api_key": "must-not-be-written"},
            )
            self.assertEqual(entry["title_en"], "A test article")
            self.assertTrue((study_dir / "test-article.json").exists())
            data, loaded_entry = library.read(entry["id"])
            self.assertEqual(loaded_entry["id"], entry["id"])
            self.assertEqual(data["meta"]["title_cn"], "测试文章")
            stored_text = (study_dir / "test-article.json").read_text(encoding="utf-8")
            self.assertNotIn("must-not-be-written", stored_text)
            self.assertNotIn("api_key", stored_text)
            result = library.delete(entry["id"])
            self.assertTrue(result["recoverable"])
            self.assertEqual(library.refresh(force=True), [])
            self.assertTrue((root / result["trash_path"]).exists())


class NormalizationTests(unittest.TestCase):
    def test_ssl_context_loads_system_ca_bundle(self):
        context = _ssl_context()
        self.assertGreater(context.cert_store_stats().get("x509_ca", 0), 0)

    def test_high_capacity_output_settings(self):
        config = normalize_api_config(
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "large-model",
                "api_mode": "responses",
                "max_tokens": 384000,
                "model_max_tokens": 384000,
                "context_window": 1000000,
                "timeout_seconds": 3600,
            }
        )
        self.assertEqual(config["max_tokens"], 384000)
        self.assertEqual(config["model_max_tokens"], 384000)
        self.assertEqual(config["context_window"], 1000000)
        self.assertEqual(config["timeout_seconds"], 3600)

    def test_output_request_is_capped_by_model_limit(self):
        config = normalize_api_config(
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "capped-model",
                "max_tokens": 500000,
                "model_max_tokens": 128000,
                "context_window": 200000,
                "timeout_seconds": 5000,
            }
        )
        self.assertEqual(config["max_tokens"], 128000)
        self.assertEqual(config["model_max_tokens"], 128000)
        self.assertEqual(config["timeout_seconds"], 3600)

    def test_provider_rejected_output_limit_is_retried_lower(self):
        calls = []

        def fake_post(url, api_key, body, timeout, ca_file=""):
            calls.append(dict(body))
            if len(calls) == 1:
                raise ModelError(
                    "模型接口返回错误（HTTP 400）",
                    400,
                    '{"error":{"message":"max_tokens is too large; maximum is 32768 tokens"}}',
                )
            return {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ]
            }

        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "large-model",
            "api_mode": "chat",
            "max_tokens": 100000,
            "model_max_tokens": 384000,
            "context_window": 1000000,
            "timeout_seconds": 600,
        }
        with patch("workbench.llm.transport._post_json", side_effect=fake_post):
            result = call_model(config, [{"role": "user", "content": "test"}])
        self.assertEqual(result["text"], "OK")
        self.assertEqual(result["calls"], 2)
        self.assertEqual(calls[0]["max_tokens"], 100000)
        self.assertEqual(calls[1]["max_tokens"], 32768)

    def test_call_model_parses_provider_usage(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "usage-model",
            "api_mode": "chat",
            "max_tokens": 1000,
            "timeout_seconds": 30,
        }
        response = {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "valid response"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168},
        }
        with patch("workbench.llm.transport._post_json", return_value=response):
            result = call_model(config, [{"role": "user", "content": "test"}])
        self.assertEqual(result["usage"]["input_tokens"], 123)
        self.assertEqual(result["usage"]["output_tokens"], 45)
        self.assertTrue(result["usage"]["usage_reported"])
        self.assertFalse(result["usage"]["estimated"])

    def test_call_model_supports_missing_usage(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "no-usage-model",
            "api_mode": "chat",
            "max_tokens": 1000,
            "timeout_seconds": 30,
        }
        response = {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "response without usage"},
                    "finish_reason": "stop",
                }
            ]
        }
        with patch("workbench.llm.transport._post_json", return_value=response):
            result = call_model(config, [{"role": "user", "content": "test"}])
        self.assertGreater(result["usage"]["total_tokens"], 0)
        self.assertTrue(result["usage"]["estimated"])

    def test_extracts_fenced_json(self):
        parsed = extract_json_object('```json\n{"meta":{"title_en":"x"},"paragraphs":[]}\n```')
        self.assertEqual(parsed["meta"]["title_en"], "x")

    def test_normalizes_choice_and_aliases(self):
        data = sample_study()
        data["paragraphs"][0]["vocab"] = [
            {
                "term": "change direction",
                "kind": "expression",
                "tier": "core",
                "meaning": "改变方向",
                "writing_alt": "take a different turn",
                "spoken_alt": "go another way",
            }
        ]
        data["exercises"] = [
            {
                "type": "multiple_choice",
                "prompt_cn": "选择正确含义。",
                "options": ["方向", "速度", "数量"],
                "answer_index": 1,
            }
        ]
        normalized, _warnings = normalize_study(data)
        self.assertEqual(normalized["paragraphs"][0]["vocab"][0]["kind"], "phrase")
        self.assertEqual(normalized["paragraphs"][0]["vocab"][0]["tier"], "must_master")
        self.assertEqual(normalized["exercises"][0]["type"], "choice")
        # Numeric answer_index is one-based: 1 means the first option. Local
        # answer-letter balancing may move that option to any letter, so check
        # that the answer still points at the first option's content and that
        # the ambiguous numeric aliases are gone.
        answer = normalized["exercises"][0]["answer"]
        options = normalized["exercises"][0]["options"]
        self.assertIn(answer, {"A", "B", "C"})
        self.assertEqual(options[ord(answer) - ord("A")], "方向")
        self.assertNotIn("answer_index", normalized["exercises"][0])
        self.assertNotIn("correct", normalized["exercises"][0])

    def test_analyze_article_with_mocked_model(self):
        raw = json.dumps(sample_study(), ensure_ascii=False)
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
            "api_mode": "chat",
            "max_tokens": 1000,
            "timeout_seconds": 30,
        }
        article = "This is a complete sentence. " * 20
        with patch("workbench.llm.analyze.call_model", return_value=raw):
            data, warnings, public_config = analyze_article(article, config)
        self.assertEqual(data["meta"]["title_en"], "A test article")
        self.assertIsInstance(warnings, list)
        self.assertEqual(public_config["model"], "fake-model")

    def test_analyze_article_retries_unparseable_response(self):
        raw = json.dumps(sample_study(), ensure_ascii=False)
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
            "api_mode": "chat",
            "max_tokens": 1000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        article = "This is a complete sentence. " * 20
        with patch("workbench.llm.analyze.call_model", side_effect=["We need to produce JSON only.", raw]) as mocked:
            data, _warnings, public_config = analyze_article(article, config)
        self.assertEqual(data["meta"]["title_en"], "A test article")
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(public_config["calls"], 2)
        self.assertGreater(public_config["usage"]["total_tokens"], 0)

    def test_failure_keeps_both_raw_model_responses(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
            "api_mode": "chat",
            "max_tokens": 1000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        article = "This is a complete sentence. " * 20
        with patch("workbench.llm.analyze.call_model", side_effect=["first invalid response", "second invalid response"]):
            with self.assertRaises(ModelError) as caught:
                analyze_article(article, config)
        self.assertIn("first invalid response", caught.exception.details)
        self.assertIn("second invalid response", caught.exception.details)

    def test_complete_fallback_chain_preserves_each_model_raw_response(self):
        configs = [
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "primary",
                "model": "primary-model",
                "max_tokens": 1000,
                "timeout_seconds": 30,
                "auto_repair_json": False,
            },
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "backup",
                "model": "backup-model",
                "max_tokens": 1000,
                "timeout_seconds": 30,
                "auto_repair_json": False,
            },
        ]
        article = "This is a complete sentence. " * 20
        with patch("workbench.llm.analyze.call_model", side_effect=["primary raw failure", "backup raw failure"]):
            with self.assertRaises(ModelError) as caught:
                analyze_article(article, configs)
        self.assertIn("primary raw failure", caught.exception.details)
        self.assertIn("backup raw failure", caught.exception.details)
        self.assertEqual(len(caught.exception.model_attempts), 2)
        self.assertEqual(caught.exception.model_attempts[-1]["model"], "backup-model")

    def test_choice_answer_patch_only_changes_answer_field(self):
        broken = sample_study()
        broken["exercises"] = [
            {
                "type": "choice",
                "prompt_cn": "选择正确含义。",
                "options": ["方向", "速度", "数量"],
                "answer": "D",
            }
        ]
        patch_response = json.dumps(
            {"patches": [{"op": "replace", "path": "/exercises/0/answer", "value": "B"}]}
        )
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "repair-model",
            "max_tokens": 1000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        article = "This is a complete sentence. " * 20
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[json.dumps(broken, ensure_ascii=False), patch_response],
        ):
            data, _warnings, meta = analyze_article(article, config)
        self.assertEqual(data["exercises"][0]["answer"], "B")
        self.assertEqual(meta["repaired_fields"], ["/exercises/0/answer"])
        self.assertEqual(meta["repair_diffs"][0]["before"], "D")

    def test_timeout_falls_back_to_next_model(self):
        configs = [
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "primary-secret",
                "model": "primary-model",
                "api_mode": "chat",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            },
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "backup-secret",
                "model": "backup-model",
                "api_mode": "chat",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            },
        ]
        article = "This is a complete sentence. " * 20
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[
                ModelError("模拟超时", 504, kind="timeout"),
                json.dumps(sample_study(), ensure_ascii=False),
            ],
        ):
            data, warnings, meta = analyze_article(article, configs)
        self.assertEqual(data["meta"]["title_en"], "A test article")
        self.assertEqual(meta["model"], "backup-model")
        self.assertEqual(meta["attempt_count"], 2)
        self.assertEqual(meta["model_attempts"][0]["error_type"], "timeout")
        self.assertTrue(meta["model_attempts"][1]["success"])
        self.assertTrue(any("自动切换" in warning for warning in warnings))

    def test_auth_failure_does_not_consume_backup(self):
        configs = [
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "primary",
                "model": "primary-model",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            },
            {
                "base_url": "https://example.invalid/v1",
                "api_key": "backup",
                "model": "backup-model",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            },
        ]
        article = "This is a complete sentence. " * 20
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[
                ModelError("认证失败", 401, kind="auth"),
                json.dumps(sample_study(), ensure_ascii=False),
            ],
        ) as mocked:
            with self.assertRaises(ModelError) as caught:
                analyze_article(article, configs)
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(caught.exception.kind, "auth")
        self.assertEqual(len(caught.exception.model_attempts), 1)
        self.assertIn("停止自动降级", str(caught.exception))

    def test_missing_translation_is_repaired_with_local_patch(self):
        broken = sample_study()
        broken["paragraphs"][0]["cn"] = ""
        original_en = broken["paragraphs"][0]["en"]
        patch_response = json.dumps(
            {
                "patches": [
                    {
                        "op": "replace",
                        "path": "/paragraphs/0/cn",
                        "value": "只补上这一段译文。",
                    }
                ]
            },
            ensure_ascii=False,
        )
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "repair-model",
            "max_tokens": 1000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        article = "This is a complete sentence. " * 20
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[json.dumps(broken, ensure_ascii=False), patch_response],
        ):
            data, _warnings, meta = analyze_article(article, config)
        self.assertEqual(data["paragraphs"][0]["cn"], "只补上这一段译文。")
        self.assertEqual(data["paragraphs"][0]["en"], original_en)
        self.assertEqual(meta["repaired_fields"], ["/paragraphs/0/cn"])
        self.assertEqual(meta["calls"], 2)
        self.assertEqual(meta["repairs"][0]["model"], "repair-model")
        self.assertGreater(meta["repairs"][0]["usage"]["total_tokens"], 0)

    def test_invalid_local_patch_never_overwrites_study(self):
        broken = sample_study()
        broken["paragraphs"][0]["cn"] = ""
        original = json.dumps(broken, ensure_ascii=False, sort_keys=True)
        bad_patch = json.dumps(
            {
                "patches": [
                    {
                        "op": "replace",
                        "path": "/paragraphs/0/en",
                        "value": "This must never replace the source.",
                    }
                ]
            }
        )
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "repair-model",
            "max_tokens": 1000,
            "timeout_seconds": 30,
            "auto_repair_json": True,
        }
        article = "This is a complete sentence. " * 20
        with patch(
            "workbench.llm.analyze.call_model",
            side_effect=[
                json.dumps(broken, ensure_ascii=False),
                bad_patch,
                bad_patch,
            ],
        ):
            with self.assertRaises(ModelError) as caught:
                analyze_article(article, config)
        self.assertIn("受保护的英文原文", caught.exception.details)
        self.assertEqual(json.dumps(broken, ensure_ascii=False, sort_keys=True), original)

    def test_estimate_scales_with_article_length(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "estimate-model",
            "max_tokens": 16000,
            "input_price_per_million": 2,
            "output_price_per_million": 8,
            "currency": "USD",
        }
        short = estimate_article_request("Sentence with useful analysis. " * 12, [config])
        long = estimate_article_request("Sentence with useful analysis. " * 160, [config])
        self.assertGreater(long["estimated_input_tokens"], short["estimated_input_tokens"])
        self.assertGreater(long["currencies"]["USD"]["maximum"], 0)
        self.assertLessEqual(
            long["estimated_output_tokens_min"],
            long["estimated_output_tokens_max"],
        )


class BackgroundJobTests(unittest.TestCase):
    def test_background_job_completes_and_does_not_expose_api_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            manager = AnalysisJobManager()
            api_config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "must-not-leak",
                "model": "fake-model",
                "api_mode": "chat",
                "max_tokens": 1000,
                "timeout_seconds": 30,
                "ca_file": "",
                "auto_repair_json": True,
            }
            with patch(
                "workbench.jobs.analysis.analyze_article",
                return_value=(sample_study(), [], {"model": "fake-model", "api_mode": "chat"}),
            ):
                submitted = manager.submit(
                    article_text="A sufficiently long article. " * 10,
                    title_hint="Background test",
                    source_hint="",
                    focus="",
                    exercise_count=12,
                    api_config=api_config,
                    library=library,
                )
                deadline = time.time() + 2
                job = submitted
                while time.time() < deadline:
                    job = manager.get(submitted["id"]) or submitted
                    if job["status"] in {"completed", "failed"}:
                        break
                    time.sleep(0.02)
            self.assertEqual(job["status"], "completed")
            self.assertIsNotNone(job["article"])
            self.assertNotIn("must-not-leak", json.dumps(manager.list(), ensure_ascii=False))
            self.assertEqual(manager.clear_finished(), 1)
            self.assertEqual(manager.list(), [])

    def test_finished_job_persistence_contains_usage_but_not_api_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            jobs_path = root / "data" / "jobs" / "jobs.json"
            ledger = UsageLedger(root / "data" / "usage" / "ledger.json")
            library = StudyLibrary(root, study_dir, [study_dir])
            manager = AnalysisJobManager(persist_path=jobs_path, usage_ledger=ledger)
            api_config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "must-never-persist",
                "model": "persisted-model",
                "api_mode": "chat",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            }
            meta = {
                "model": "persisted-model",
                "api_mode": "chat",
                "model_chain": [
                    {
                        "model": "persisted-model",
                        "api_mode": "chat",
                        "currency": "USD",
                    }
                ],
                "model_attempts": [
                    {
                        "model": "persisted-model",
                        "success": True,
                        "usage": {
                            "input_tokens": 100,
                            "output_tokens": 50,
                            "total_tokens": 150,
                        },
                    }
                ],
                "attempt_count": 1,
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "total_tokens": 150,
                    "usage_reported": True,
                },
                "calls": 1,
                "estimated_cost": 0.01,
                "currency": "USD",
            }
            with patch("workbench.jobs.analysis.analyze_article", return_value=(sample_study(), [], meta)):
                submitted = manager.submit(
                    article_text="A sufficiently long article. " * 10,
                    title_hint="Persisted job",
                    source_hint="",
                    focus="",
                    exercise_count=12,
                    api_config=api_config,
                    library=library,
                )
                deadline = time.time() + 2
                while time.time() < deadline:
                    job = manager.get(submitted["id"])
                    if job and job["status"] == "completed":
                        break
                    time.sleep(0.02)
            persisted = jobs_path.read_text(encoding="utf-8")
            self.assertNotIn("must-never-persist", persisted)
            self.assertIn('"total_tokens": 150', persisted)
            stored = json.loads(persisted)
            self.assertEqual(stored["jobs"][0]["status"], "completed")
            stored_article, _entry = library.read(stored["jobs"][0]["article"]["id"])
            self.assertEqual(stored_article["_workspace"]["model"], "persisted-model")
            self.assertEqual(stored_article["_workspace"]["attempt_count"], 1)
            self.assertEqual(
                stored_article["_workspace"]["model_attempts"][0]["model"],
                "persisted-model",
            )
            usage = ledger.summary()
            self.assertEqual(usage["today_calls"], 1)
            self.assertEqual(usage["today_tokens"], 150)
            gc.collect()
            # Let the background worker flush its final job snapshot before
            # TemporaryDirectory deletes the folder on Windows.
            time.sleep(0.2)

    def test_repair_review_requires_confirmation_before_save(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = StudyLibrary(root, root / "data" / "studies", [root / "data" / "studies"])
            manager = AnalysisJobManager()
            api_config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "review-secret",
                "model": "review-model",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            }
            meta = {
                "model": "review-model",
                "api_mode": "chat",
                "model_chain": [{"model": "review-model", "api_mode": "chat"}],
                "model_attempts": [{"model": "review-model", "success": True}],
                "attempt_count": 1,
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20},
                "calls": 2,
                "estimated_cost": 0,
                "currency": "USD",
                "review_repairs": True,
                "repaired_fields": ["/paragraphs/0/cn"],
                "repair_diffs": [
                    {"path": "/paragraphs/0/cn", "before": "", "after": "修复译文"}
                ],
            }
            with patch("workbench.jobs.analysis.analyze_article", return_value=(sample_study(), [], meta)):
                submitted = manager.submit(
                    article_text="A sufficiently long article. " * 10,
                    title_hint="Review test",
                    source_hint="",
                    focus="",
                    exercise_count=14,
                    api_config=api_config,
                    library=library,
                )
                deadline = time.time() + 2
                job = submitted
                while time.time() < deadline:
                    job = manager.get(submitted["id"]) or submitted
                    if job["status"] == "needs_review":
                        break
                    time.sleep(0.02)
            self.assertEqual(job["status"], "needs_review")
            self.assertEqual(library.list_entries(), [])
            completed = manager.resolve_repair(job["id"], accept=True)
            self.assertEqual(completed["status"], "completed")
            self.assertIsNotNone(completed["article"])
            self.assertEqual(len(library.list_entries()), 1)

    def test_job_with_saved_raw_input_can_be_retried_after_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = StudyLibrary(root, root / "data" / "studies", [root / "data" / "studies"])
            jobs_path = root / "data" / "jobs" / "jobs.json"
            first = AnalysisJobManager(persist_path=jobs_path)
            api_config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "secret",
                "model": "saved-model",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            }
            with patch(
                "workbench.jobs.analysis.analyze_article",
                side_effect=ModelError("模拟重启前失败", 502, kind="server"),
            ):
                submitted = first.submit(
                    article_text="This saved article stays available after restart. " * 8,
                    title_hint="Recoverable",
                    source_hint="",
                    focus="",
                    exercise_count=14,
                    api_config=api_config,
                    library=library,
                    save_raw_input=True,
                )
                deadline = time.time() + 2
                while time.time() < deadline:
                    if (first.get(submitted["id"]) or {}).get("status") == "failed":
                        break
                    time.sleep(0.02)
            restored = AnalysisJobManager(persist_path=jobs_path)
            loaded = restored.get(submitted["id"])
            self.assertEqual(loaded["status"], "failed")
            self.assertTrue(loaded["raw_input_saved"])
            meta = {
                "model": "saved-model",
                "api_mode": "chat",
                "model_chain": [{"model": "saved-model", "api_mode": "chat"}],
                "model_attempts": [{"model": "saved-model", "success": True}],
                "attempt_count": 1,
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20},
                "calls": 1,
                "estimated_cost": 0,
                "currency": "USD",
            }
            with patch("workbench.jobs.analysis.analyze_article", return_value=(sample_study(), [], meta)):
                retried = restored.retry(
                    submitted["id"],
                    api_config=api_config,
                    library=library,
                )
                deadline = time.time() + 2
                while time.time() < deadline:
                    result = restored.get(retried["id"])
                    if result and result["status"] == "completed":
                        break
                    time.sleep(0.02)
            self.assertEqual(result["status"], "completed")
            self.assertNotIn("secret", jobs_path.read_text(encoding="utf-8"))
            gc.collect()
            # Let the background worker flush its final job snapshot before
            # TemporaryDirectory deletes the folder on Windows.
            time.sleep(0.2)

    def test_legacy_exam_jobs_are_dropped_when_persisted_jobs_load(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            jobs_path = root / "data" / "jobs" / "jobs.json"
            jobs_path.parent.mkdir(parents=True)
            jobs_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "jobs": [
                            {
                                "id": "exam-legacy-session",
                                "batch_id": "",
                                "status": "completed",
                                "stage": "本地题库已就绪",
                                "progress": 100,
                                "title_hint": "能力测试出题（quick）",
                                "created_at": "2026-12-01T00:00:00+00:00",
                                "article": None,
                            },
                            {
                                "id": "analysis-legacy",
                                "batch_id": "",
                                "status": "completed",
                                "stage": "已完成",
                                "progress": 100,
                                "title_hint": "旧的分析任务",
                                "created_at": "2026-12-02T00:00:00+00:00",
                                "article": None,
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            manager = AnalysisJobManager(persist_path=jobs_path)
            self.assertEqual(
                [job["id"] for job in manager.list()], ["analysis-legacy"]
            )
            self.assertIsNone(manager.get("exam-legacy-session"))


class BatchTests(unittest.TestCase):
    def test_batch_isolates_single_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            jobs = AnalysisJobManager()
            batches = BatchManager(jobs, root / "data" / "batches")
            config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "batch-model",
                "api_mode": "chat",
                "max_tokens": 1000,
                "timeout_seconds": 30,
            }
            meta = {
                "model": "batch-model",
                "api_mode": "chat",
                "model_chain": [{"model": "batch-model", "api_mode": "chat"}],
                "model_attempts": [{"model": "batch-model", "success": True}],
                "attempt_count": 1,
                "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
                "calls": 1,
                "estimated_cost": 0,
                "currency": "USD",
            }
            articles = [
                {"text": "First complete batch article sentence. " * 8, "title_hint": "Batch one"},
                {"text": "Second complete batch article sentence. " * 8, "title_hint": "Batch two"},
                {"text": "Third complete batch article sentence. " * 8, "title_hint": "Batch three"},
            ]
            with patch(
                "workbench.jobs.analysis.analyze_article",
                side_effect=[
                    (sample_study(), [], meta),
                    ModelError("模拟第二篇限流", 429, kind="rate_limit"),
                    (sample_study(), [], meta),
                ],
            ):
                batch = batches.create(
                    articles=articles,
                    api_chain=config,
                    options={"fallback_limit": 0, "max_attempts": 1},
                    library=library,
                )
                deadline = time.time() + 5
                while time.time() < deadline:
                    batch = batches.get(batch["id"])
                    if batch["status"] in {"completed", "partial", "failed"}:
                        break
                    time.sleep(0.03)
            statuses = [child["status"] for child in batch["children"]]
            self.assertEqual(statuses, ["completed", "failed", "completed"])
            self.assertEqual(batch["status"], "partial")
            self.assertEqual(batch["summary"]["completed"], 2)
            self.assertEqual(len(library.list_entries()), 2)
            for entry in library.list_entries():
                article_data, _ = library.read(entry["id"])
                self.assertEqual(article_data["_workspace"]["batch_id"], batch["id"])
            persisted = (root / "data" / "batches" / f"{batch['id']}.json").read_text(encoding="utf-8")
            self.assertNotIn("fake", persisted)


class LearningStatsTests(unittest.TestCase):
    def test_cross_article_vocabulary_aggregates_and_tracks_mastery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            first = sample_study()
            second = sample_study()
            second["meta"]["title_en"] = "Second test article"
            first["paragraphs"][0]["vocab"] = [
                {
                    "term": "make a concession",
                    "tier": "writing_upgrade",
                    "meaning": "作出让步",
                    "pos": "phrase",
                    "writing_alt": {
                        "expr": "concede a point",
                        "usage": "用于正式论证。",
                        "example": "The minister conceded a point.",
                    },
                }
            ]
            second["paragraphs"][0]["vocab"] = [
                {
                    "term": "Make a   concession",
                    "tier": "must_master",
                    "meaning": "妥协",
                    "pos": "phrase",
                    "spoken_alt": {
                        "expr": "give a little",
                        "usage": "用于较轻松的口语讨论。",
                        "example": "We can give a little on this point.",
                    },
                }
            ]
            first_entry = library.save(first, filename_hint="first.json")
            library.save(second, filename_hint="second.json")
            stats = library.learning_stats(
                {
                    "articles": {
                        first_entry["id"]: {
                            "reading": 80,
                            "practice": 1,
                            "activityDates": ["2026-12-07"],
                            "practiceAttempts": [
                                {"id": "ex-1", "type": "choice", "correct": True},
                                {
                                    "id": "ex-2",
                                    "type": "recall",
                                    "correct": False,
                                    "prompt": "Retell the concession in your own words.",
                                },
                            ],
                        }
                    },
                    "mastered_terms": ["make a concession"],
                }
            )
            target = next(item for item in stats["vocabulary"] if item["term"] == "make a concession")
            self.assertEqual(target["article_count"], 2)
            self.assertEqual(target["writing_alternatives"][0]["expr"], "concede a point")
            self.assertEqual(target["spoken_alternatives"][0]["expr"], "give a little")
            self.assertEqual(stats["summary"]["vocab_mastered"], 1)
            self.assertEqual(stats["summary"]["vocab_total"], 1)
            self.assertEqual(stats["practice_types"][0]["accuracy"], 100.0)
            self.assertEqual(
                stats["repeated_mistakes"][0]["prompt"],
                "Retell the concession in your own words.",
            )


if __name__ == "__main__":
    unittest.main()
