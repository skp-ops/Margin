"""Bug-localization unit tests for the periodical study workbench.

Every test in this file pins down the *correct* expected behavior for one
already-located bug. While a bug was open the test was decorated with
``unittest.expectedFailure``; the decorators have been removed after the
production fixes, so the full suite must stay green.

Run with:
    python3 -m unittest discover -s study_workbench/tests -v
"""

from __future__ import annotations

import json
import gzip
import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from assessment import AssessmentManager  # noqa: E402
from dictionary_lookup import find_headword  # noqa: E402
from library import StudyLibrary  # noqa: E402
from llm import _normalize_exercise  # noqa: E402
from notebook import Notebook  # noqa: E402
from validation import _valid_choice_answer  # noqa: E402


def _sample_study() -> dict:
    return {
        "meta": {
            "title_en": "A test article",
            "title_cn": "测试文章",
            "source": "Test Journal / 2026-12-08",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing / Tests",
            "background": "测试用背景。",
            "reading_question": "文章如何推进论证？",
            "argument_map": [{"label": "现象", "text": "先提出现象。"}],
        },
        "paragraphs": [
            {
                "index": 1,
                "topic": "现象",
                "reading_note": "注意转折。",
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


def _exam_question(qid: str, qtype: str, difficulty: float = 0.0) -> dict:
    return {
        "id": qid,
        "type": qtype,
        "difficulty": difficulty,
        "discrimination": 1.0,
        "prompt_cn": "选择最合适的选项。",
        "prompt_en": "A short English stem for the question.",
        "options": ["first", "second", "third", "fourth"],
        "answer": "B",
        "explanation": "解析。",
        "skills": ["test"],
        "judge": "auto",
        "source": "article",
        "source_article_id": None,
    }


class LibraryBugTests(unittest.TestCase):
    def test_invalid_json_count_reports_broken_files(self):
        """BUG-1: library.stats()["invalid_json_count"] is always 0.

        Root cause: ``library.stats()`` looks for the substring
        "JSONDecodeError" inside ``str(exc)``, but the string form of a
        ``json.JSONDecodeError`` is just the parse message (e.g. "Expecting
        value: line 1 column 1"), which never contains the class name.
        """
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "studies"
            study_dir.mkdir()
            (study_dir / "broken.json").write_text("{ not valid json", encoding="utf-8")
            (study_dir / "ok.json").write_text(
                json.dumps(_sample_study(), ensure_ascii=False),
                encoding="utf-8",
            )
            library = StudyLibrary(root, study_dir, [study_dir])
            library.refresh(force=True)
            self.assertEqual(library.stats()["invalid_json_count"], 1)

    def test_malformed_workspace_numbers_do_not_break_library_refresh(self):
        """BUG-5: hand-edited ``_workspace`` numbers crash the whole scan.

        ``library._entry_from_path`` calls ``int()`` / ``float()`` directly on
        ``attempt_count`` / ``estimated_cost``. One malformed file makes
        ``refresh()`` raise ValueError, which turns ``GET /api/articles`` into
        an HTTP 500 for the entire library.
        """
        data = _sample_study()
        data["_workspace"] = {
            "attempt_count": "not-a-number",
            "estimated_cost": "abc",
            "calls": "xyz",
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "studies"
            study_dir.mkdir()
            (study_dir / "bad-workspace.json").write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )
            library = StudyLibrary(root, study_dir, [study_dir])
            try:
                entries = library.refresh(force=True)
            except Exception as exc:  # pragma: no cover - expected while bug exists
                self.fail(f"refresh() crashed on malformed _workspace: {exc!r}")
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["estimated_cost"], 0.0)


class NormalizationBugTests(unittest.TestCase):
    def test_one_based_answer_index_maps_to_option_a(self):
        """BUG-2a: ``answer_index: 1`` (one-based) normalizes to "B" instead of "A".

        ``_normalize_choice_answer`` only accepts zero-based indices, while the
        validator ``_valid_choice_answer`` explicitly accepts both 0-based and
        1-based values, so a model emitting the documented one-based form gets
        silently shifted by one letter.
        """
        exercise = {
            "type": "choice",
            "prompt_cn": "选择。",
            "options": ["one", "two", "three", "four"],
            "answer_index": 1,
        }
        normalized = _normalize_exercise(exercise, 1)
        self.assertEqual(normalized["answer"], "A")

    def test_one_based_answer_index_top_of_range_stays_valid(self):
        """BUG-2b: ``answer_index: 4`` on 4 options must map to "D", not crash.

        The validator accepts ``answer_index == len(options)`` as one-based,
        but the normalizer rejects it with "选择题答案缺失或超出选项范围".
        """
        self.assertTrue(
            _valid_choice_answer(4, ["one", "two", "three", "four"]),
            "validator should accept one-based index 4",
        )
        exercise = {
            "type": "choice",
            "prompt_cn": "选择。",
            "options": ["one", "two", "three", "four"],
            "answer_index": 4,
        }
        normalized = _normalize_exercise(exercise, 1)
        self.assertEqual(normalized["answer"], "D")


class AssessmentBugTests(unittest.TestCase):
    def test_article_challenge_does_not_leak_the_answer_key(self):
        """BUG-6: session_view() returns the whole ``article_questions`` list,
        including ``answer`` and per-option ``correct`` flags, for article
        challenges. The learner can read every remaining answer from the API
        payload before answering."""
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            questions = [
                _exam_question(f"q{i}", "choice" if i % 2 == 0 else "cloze")
                for i in range(8)
            ]
            view = manager.start(
                "article",
                exam_article={
                    "article_id": "a",
                    "article_title": "T",
                    "questions": questions,
                },
            )
            self.assertNotIn("article_questions", view)

    def test_article_challenge_prefers_unpracticed_types(self):
        """The fixed article-challenge selector varies question types."""
        with tempfile.TemporaryDirectory() as temporary:
            manager = AssessmentManager(Path(temporary))
            questions = [
                _exam_question(f"q{i}", "choice" if i < 4 else "cloze")
                for i in range(8)
            ]
            manager.start(
                "article",
                exam_article={
                    "article_id": "a",
                    "article_title": "T",
                    "questions": questions,
                },
            )
            manager._session["answered"] = [
                {"question_id": "none", "question_type": "choice"}
                for _ in range(8)
            ]
            manager._session["current_question_id"] = ""
            view = manager.next()
            self.assertEqual((view.get("current") or {}).get("type"), "cloze")


class DictionaryLookupTests(unittest.TestCase):
    def test_find_headword_returns_chinese_gloss_and_example(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "dict.json.gz"
            entries = [
                {
                    "w": "postpone",
                    "s": "",
                    "d": [
                        {
                            "p": "VERB 动词",
                            "c": "推迟；延期",
                            "e": "to delay something",
                            "x": [{"en": "We postponed the meeting.", "cn": "我们推迟了会议。"}],
                        }
                    ],
                },
                {"w": "empty", "s": "", "d": []},
            ]
            with gzip.open(path, "wt", encoding="utf-8") as handle:
                handle.write(json.dumps(entries, ensure_ascii=False))
            found = find_headword(path, "postpone")
            self.assertEqual(found["meaning"], "推迟；延期")
            self.assertEqual(found["pos"], "VERB 动词")
            self.assertIn("postponed", found["example_en"])
            self.assertEqual(found["example_cn"], "我们推迟了会议。")
            self.assertIsNone(find_headword(path, "missing-word"))


class NotebookBugTests(unittest.TestCase):
    def test_due_items_sort_first(self):
        """BUG-4: ``Notebook.items()`` never puts due items first.

        The sort key reads top-level ``item["next_review_at"]``, but the field
        lives inside ``item["srs"]["next_review_at"]``, so every row compares
        equal and the result is plain alphabetical order by term.
        """
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as temporary:
            notebook = Notebook(Path(temporary))
            notebook.add_item({"term": "zeta due now"})
            notebook.add_item({"term": "alpha due later"})
            far_future = (
                datetime.now(timezone.utc) + timedelta(days=9)
            ).replace(microsecond=0).isoformat()
            notebook._data["items"][
                notebook._find_item("alpha due later")
            ]["srs"]["next_review_at"] = far_future
            order = [item["term"] for item in notebook.items()]
            self.assertEqual(order[0], "zeta due now")


if __name__ == "__main__":
    unittest.main()
