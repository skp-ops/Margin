from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from search_index import SearchIndex  # noqa: E402


def article_data(index: int = 1, *, paragraph_count: int = 5) -> dict:
    paragraphs = []
    for number in range(1, paragraph_count + 1):
        paragraphs.append(
            {
                "index": number,
                "topic": f"Policy evidence {number}",
                "en": (
                    f"Policy evidence paragraph {number} explains how mitigation "
                    f"limits risk. Unique body phrase article{index}paragraph{number}."
                ),
                "cn": f"第 {number} 段说明政策证据与风险缓解。",
                "reading_note": "Notice the evidence and the turn.",
                "vocab": [
                    {
                        "term": "mitigate",
                        "meaning": "缓解",
                        "pos": "v.",
                    }
                ],
                "short_sentences": [
                    {
                        "pattern": "be designed to __X__",
                        "meaning": "旨在做某事",
                    }
                ],
                "grammar": [
                    {
                        "point": "be designed to __X__",
                        "quote": f"Policy evidence paragraph {number}",
                        "explanation": "说明目的。",
                    }
                ],
                "exercises": [
                    {
                        "type": "choice",
                        "prompt_en": "What does mitigate mean?",
                        "options": ["reduce", "expand", "ignore"],
                        "answer_index": 1,
                        "explanation": "mitigate means reduce.",
                    }
                ],
            }
        )
    return {
        "meta": {
            "title_en": f"Mitigation Policy Article {index}",
            "title_cn": f"缓解政策文章 {index}",
            "source": f"Policy Journal / 202{index}",
            "category": "Policy",
        },
        "paragraphs": paragraphs,
    }


def article_entry(index: int = 1, content_hash: str = "sha256:first") -> dict:
    return {
        "id": f"article-{index}",
        "article_uid": f"art_search_{index}",
        "relative_path": f"data/studies/article-{index}.json",
        "title": f"Mitigation Policy Article {index}",
        "title_en": f"Mitigation Policy Article {index}",
        "title_cn": f"缓解政策文章 {index}",
        "source": f"Policy Journal / 202{index}",
        "category": "Policy",
        "content_hash": content_hash,
        "file_mtime_ns": index,
        "file_size": 1000 + index,
        "modified_at": f"202{index}-12-08T08:00:00+00:00",
        "created_at": f"202{index}-12-08T07:00:00+00:00",
    }


def progress(reading: float = 35) -> dict:
    return {
        "art_search_1": {
            "article_uid": "art_search_1",
            "reading": reading,
            "practice": 1,
            "practiceTotal": 2,
        }
    }


class SearchIndexTests(unittest.TestCase):
    def test_incremental_article_index_reuses_unchanged_content(self):
        with tempfile.TemporaryDirectory() as temporary:
            index = SearchIndex(Path(temporary))
            loader = Mock(return_value=article_data())
            articles = [article_entry()]
            first = index.sync(
                articles,
                loader,
                progress=progress(),
            )
            self.assertGreater(first["documents"], 5)
            self.assertEqual(loader.call_count, 1)

            index.sync(
                articles,
                loader,
                progress=progress(60),
            )
            self.assertEqual(loader.call_count, 1)

            changed = [article_entry(content_hash="sha256:second")]
            index.sync(
                changed,
                loader,
                progress=progress(60),
            )
            self.assertEqual(loader.call_count, 2)
            result = index.search("article1paragraph1")
            self.assertGreaterEqual(result["total"], 1)
            removed = index.sync(
                [],
                loader,
                progress={},
            )
            self.assertEqual(removed["removed_articles"], 1)
            self.assertEqual(index.search("article1paragraph1")["total"], 0)

    def test_search_groups_rank_filters_and_caps_paragraph_snippets_per_article(self):
        with tempfile.TemporaryDirectory() as temporary:
            index = SearchIndex(Path(temporary))
            articles = [
                article_entry(1, "sha256:a"),
                article_entry(2, "sha256:b"),
            ]
            index.sync(
                articles,
                lambda entry: article_data(int(entry["id"].split("-")[-1])),
                progress={
                    **progress(100),
                    "art_search_2": {
                        "article_uid": "art_search_2",
                        "reading": 0,
                        "practice": 0,
                        "practiceTotal": 0,
                    },
                },
            )
            result = index.search("mitigate", limit=20)
            for group in (
                "articles",
                "paragraphs",
                "vocabulary",
                "patterns",
                "mistakes",
                "annotations",
            ):
                self.assertIn(group, result["groups"])
            self.assertGreaterEqual(len(result["groups"]["paragraphs"]), 4)
            self.assertLessEqual(
                len(
                    [
                        row
                        for row in result["groups"]["paragraphs"]
                        if row["article_uid"] == "art_search_1"
                    ]
                ),
                3,
            )
            self.assertEqual(result["groups"]["articles"][0]["article_uid"], "art_search_1")

            filtered = index.search(
                "mitigate",
                source="Policy Journal / 2022",
                year="2022",
                reading_status="unread",
            )
            self.assertTrue(filtered["results"])
            self.assertTrue(
                all(row["article_uid"] == "art_search_2" for row in filtered["results"])
            )

    def test_state_search_covers_notebook_patterns_annotations_and_mistakes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dictionary_path = root / "questions" / "dictionary.json"
            dictionary_path.parent.mkdir(parents=True)
            dictionary_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "questions": [
                            {
                                "id": "dictionary_mitigate",
                                "prompt_en": "mitigate",
                                "options": [
                                    {"id": "A", "text": "缓解；减轻", "correct": True},
                                    {"id": "B", "text": "扩大", "correct": False},
                                ],
                                "explanation": "mitigate 表示减轻风险或影响。",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            index = SearchIndex(root)
            index.sync(
                [article_entry()],
                lambda _entry: article_data(),
                progress=progress(),
                notebook_items=[
                    {
                        "term": "mitigate",
                        "lemma": "mitigate",
                        "meaning": "缓解",
                        "notes": "mitigate a risk",
                        "contexts": [
                            {
                                "article_id": "art_search_1",
                                "article_title": "Mitigation Policy Article 1",
                                "sentence": "The policy was designed to mitigate risk.",
                            }
                        ],
                    }
                ],
                patterns=[
                    {
                        "id": "pattern_mitigate",
                        "pattern": "be designed to __X__",
                        "source_article_id": "art_search_1",
                        "source_sentence": "The policy was designed to mitigate risk.",
                        "usage": "说明目的",
                    }
                ],
                annotations=[
                    {
                        "annotation_id": "ann_mitigate",
                        "article_uid": "art_search_1",
                        "paragraph_index": 0,
                        "quote": "Policy evidence paragraph 1",
                        "color": "evidence",
                        "color_label": "证据",
                        "note": "mitigate 在这里表示降低风险。",
                        "tags": ["mitigate", "policy"],
                    }
                ],
                wrong_attempts=[
                    {
                        "op_id": "attempt_mitigate",
                        "article_uid": "art_search_1",
                        "exercise_id": "exercise-1",
                        "exercise_type": "choice",
                        "prompt": "What does mitigate mean in this paragraph?",
                    }
                ],
            )
            result = index.search("mitigate")
            self.assertTrue(result["groups"]["vocabulary"])
            self.assertTrue(result["groups"]["patterns"])
            self.assertTrue(result["groups"]["annotations"])
            self.assertTrue(result["groups"]["mistakes"])
            self.assertTrue(
                any(
                    row["kind"] == "vocabulary"
                    and row["route"].startswith("#/notebook")
                    for row in result["results"]
                )
            )
            self.assertTrue(
                any(
                    row["kind"] == "annotation"
                    and row["article_uid"] == "art_search_1"
                    and row["route"].startswith("#/study/")
                    for row in result["results"]
                )
            )

    def test_suggestions_are_prefix_ranked_and_no_results_include_recovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            index = SearchIndex(Path(temporary))
            index.sync(
                [article_entry()],
                lambda _entry: article_data(),
                progress=progress(),
            )
            suggestions = index.suggest("miti")
            self.assertTrue(
                any(
                    row["text"].lower().startswith("miti")
                    for row in suggestions["suggestions"]
                )
            )
            empty = index.search("definitelymissingtoken")
            self.assertEqual(empty["total"], 0)
            self.assertTrue(empty["empty_recovery"]["clear_filters"])
            self.assertTrue(empty["empty_recovery"]["rebuild_index"])

    def test_corrupt_index_rebuilds_without_article_data_loss(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            index = SearchIndex(root)
            index.sync(
                [article_entry()],
                lambda _entry: article_data(),
                progress=progress(),
            )
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(index.path) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            index.path.write_bytes(b"not a sqlite database")
            rebuilt = SearchIndex(root)
            rebuilt.sync(
                [article_entry()],
                lambda _entry: article_data(),
                progress=progress(),
            )
            self.assertGreater(rebuilt.search("mitigate")["total"], 0)
            self.assertTrue(list((root / "index").glob("search.db.corrupt-*")))


if __name__ == "__main__":
    unittest.main()
