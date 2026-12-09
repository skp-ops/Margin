from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from assessment import AssessmentManager  # noqa: E402
from llm import ModelError  # noqa: E402


def write_local_bank(root: Path, count: int = 48) -> None:
    questions = []
    for index in range(count):
        term = f"analysisword{index:03d}"
        correct = f"分析词 {index} 的核心释义"
        questions.append(
            {
                "id": f"dict_{index:03d}",
                "type": "choice",
                "difficulty": round(-0.8 + (index % 25) * 0.1, 2),
                "discrimination": 0.9 + (index % 3) * 0.05,
                "prompt_cn": f"英语单词“{term}”最可能的意思是？",
                "prompt_en": term,
                "options": [
                    {"id": "A", "text": correct, "correct": True},
                    {"id": "B", "text": f"干扰释义 B {index}", "correct": False},
                    {"id": "C", "text": f"干扰释义 C {index}", "correct": False},
                    {"id": "D", "text": f"干扰释义 D {index}", "correct": False},
                ],
                "answer": "A",
                "explanation": f"“{term}”的核心释义是“{correct}”。",
                "skills": ["vocabulary"],
            }
        )
    question_dir = root / "questions"
    question_dir.mkdir(parents=True)
    (question_dir / "dictionary.json").write_text(
        json.dumps(
            {
                "version": 1,
                "generated_at": "2026-12-08T00:00:00Z",
                "questions": questions,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


class LocalAssessmentBankTests(unittest.TestCase):
    def test_quick_exam_runs_without_model_and_records_calibration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_local_bank(root)
            manager = AssessmentManager(root)

            summary = manager.bank_summary()
            self.assertTrue(summary["available"])
            self.assertGreaterEqual(summary["variant_count"], 12)

            view = manager.start("quick", background=False)
            self.assertEqual(view["status"], "running")
            self.assertEqual(view["source_counts"]["local"], 12)
            self.assertEqual(view["current"]["source"], "local")
            self.assertIn(
                view["current"]["prompt_en"],
                view["current"]["prompt_cn"],
            )
            self.assertEqual(view["current"]["calibration_status"], "initial")

            view = manager.answer("A")
            self.assertTrue(view["last"]["record"]["counted"])
            archive = manager.archive()
            self.assertEqual(archive["total"], 1)
            archived = archive["items"][0]["question"]
            self.assertEqual(archived["source"], "local")
            self.assertEqual(archived["calibration_status"], "calibrating")
            self.assertTrue(archived["quality_checks"]["target_present"])
            self.assertTrue(archived["quality_checks"]["answer_unique"])

            stats = json.loads(
                (root / "questions" / "item_stats.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(stats["items"]), 1)
            row = next(iter(stats["items"].values()))
            self.assertEqual(row["exposure_count"], 1)

    def test_model_failure_falls_back_to_local_bank(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_local_bank(root)
            manager = AssessmentManager(root)
            config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "fake-model",
            }
            with patch(
                "assessment.call_model",
                side_effect=ModelError("network unavailable", status=503),
            ):
                view = manager.start(
                    "standard",
                    models=[config],
                    question_source="auto",
                    background=False,
                )
                self.assertEqual(view["status"], "generating")
                manager._run_generation(view["session_id"])
                view = manager.next()

            self.assertEqual(view["status"], "running")
            self.assertTrue(view["fallback_used"])
            self.assertEqual(view["source_counts"]["local"], 20)
            self.assertEqual(view["current"]["source"], "local")
            self.assertIn("本地题库", view["generation"]["stage"])

    def test_failed_model_generation_returns_a_terminal_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            config = {
                "base_url": "https://example.invalid/v1",
                "api_key": "fake",
                "model": "fake-model",
            }
            with patch(
                "assessment.call_model",
                side_effect=ModelError("network unavailable", status=503),
            ):
                view = manager.start(
                    "quick",
                    models=[config],
                    question_source="model",
                    background=False,
                )
                manager._run_generation(view["session_id"])
                terminal = manager.next()

            self.assertEqual(terminal["status"], "failed")
            self.assertIn("network unavailable", terminal["generation"]["error"])
            self.assertIsNone(terminal["current"])

    def test_exam_generation_stops_at_the_hard_call_limit(self):
        config = {
            "base_url": "https://example.invalid/v1",
            "api_key": "fake",
            "model": "fake-model",
        }
        calls = 0

        def fake_model(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            frames = (
                "In this set the writer considered the policy.",
                "The passage argues that the policy matters.",
                "A report explains why the policy changed.",
            )
            return {
                "text": json.dumps(
                    [
                        {
                            "type": "choice",
                            "difficulty": -0.5,
                            "discrimination": 1.0,
                            "prompt_cn": f"Choose answer {calls}.",
                            "prompt_en": f"{frames[(calls - 1) % 3]} Item {calls}.",
                            "options": ["policy", "holiday", "weather"],
                            "answer": "A",
                            "explanation": "policy 表示政策。",
                            "skills": ["vocabulary"],
                        }
                    ],
                    ensure_ascii=False,
                ),
                "calls": 1,
                "usage": {"total_tokens": 10},
            }

        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            with patch("assessment.call_model", side_effect=fake_model):
                view = manager.start(
                    "quick",
                    models=[config],
                    question_source="model",
                    max_generation_calls=3,
                    allow_generation_repair=False,
                    background=False,
                )
                manager._run_generation(view["session_id"])
                terminal = manager.next()
        self.assertLessEqual(calls, 3)
        self.assertEqual(terminal["status"], "failed")
        self.assertIn("硬上限", terminal["generation"]["error"])

    def test_quality_gate_rejects_ambiguous_duplicate_and_repeated_items(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))

            def item(number: int, **changes):
                value = {
                    "type": "choice",
                    "difficulty": 0.0,
                    "discrimination": 1.0,
                    "prompt_cn": "选择最合适的选项。",
                    "prompt_en": f"The policy affects group {number}.",
                    "options": ["policy", "holiday", "weather", "music"],
                    "answer": "A",
                    "explanation": "policy 表示政策。",
                    "skills": ["vocabulary"],
                }
                value.update(changes)
                return value

            raw_items = [
                item(1),
                item(2),
                item(3),
                item(
                    4,
                    options=["policy", "policy", "weather", "music"],
                ),
                item(
                    5,
                    options=[
                        {"id": "A", "text": "policy", "correct": True},
                        {"id": "B", "text": "holiday", "correct": True},
                        {"id": "C", "text": "weather", "correct": False},
                        {"id": "D", "text": "music", "correct": False},
                    ],
                ),
                item(6, difficulty=1.8),
                item(1),
            ]
            report: dict = {}
            accepted = manager._normalize_batch(
                raw_items,
                -1.0,
                1.0,
                "quality",
                quality_report=report,
            )

            self.assertEqual(len(accepted), 2)
            self.assertGreater(report["rejected"], 0)
            self.assertIn("template_repeated", report["reasons"])
            self.assertIn("option_duplicate", report["reasons"])
            self.assertIn("difficulty_out_of_range", report["reasons"])
            self.assertIn("prompt_duplicate", report["reasons"])
            for question in accepted:
                self.assertEqual(
                    sum(1 for option in question["options"] if option["correct"]),
                    1,
                )
                self.assertEqual(
                    len({option["text"] for option in question["options"]}),
                    len(question["options"]),
                )

    def test_seed_question_must_contain_the_seed_in_the_prompt(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            base = {
                "type": "choice",
                "difficulty": 0.0,
                "discrimination": 1.0,
                "prompt_cn": "选择最合适的选项。",
                "options": ["policy", "holiday", "weather", "music"],
                "answer": "A",
                "explanation": "policy 表示政策。",
                "skills": ["vocabulary"],
            }
            accepted = manager._normalize_batch(
                [
                    {**base, "prompt_en": "The decision changed quickly."},
                    {**base, "prompt_en": "The policy changed quickly."},
                ],
                -1.0,
                1.0,
                "seed",
                seed_words=[{"term": "policy", "meaning": "政策", "difficulty": 0.0}],
            )
            self.assertEqual(len(accepted), 1)
            self.assertEqual(accepted[0]["dictionary_seed"], "policy")


if __name__ == "__main__":
    unittest.main()
