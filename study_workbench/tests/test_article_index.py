from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from article_index import ArticleIndex  # noqa: E402
from library import StudyLibrary  # noqa: E402


def study_payload(index: int, body: str | None = None) -> dict:
    text = body or (
        f"Article {index} explains how evidence, argument and context interact "
        "when readers evaluate a complex public policy."
    )
    return {
        "meta": {
            "title_en": f"Article {index}",
            "title_cn": f"文章 {index}",
            "source": f"Journal {index % 5} / 2026-12-08",
            "difficulty": "外刊进阶 / C1",
            "category": "Policy",
            "argument_map": [{"label": "claim", "text": text}],
        },
        "paragraphs": [
            {
                "index": 1,
                "en": text,
                "cn": "译文",
                "vocab": [],
                "grammar": [],
                "short_sentences": [],
                "exercises": [],
                "c2e_practice": [],
            }
        ],
        "exercises": [],
        "vocab_summary": {"notes": "", "extra_items": []},
    }


def index_entry(index: int, *, uid: str = "", modified: str = "") -> dict:
    score = 600.0 + index * 3
    return {
        "id": f"id-{index}",
        "article_uid": uid or f"art_{index:024d}",
        "relative_path": f"data/studies/article-{index}.json",
        "title": f"Article {index}",
        "title_en": f"Article {index}",
        "title_cn": f"文章 {index}",
        "source": f"Journal {index % 5}",
        "publisher": f"Journal {index % 5}",
        "category": "Policy",
        "word_count": 500 + index,
        "paragraph_count": 5,
        "vocab_count": 12,
        "exercise_count": 14,
        "exercise_types": {"choice": 14},
        "analysis_depth": "standard",
        "content_hash": f"sha256:content-{index}",
        "file_mtime_ns": index,
        "file_size": 1000 + index,
        "modified_at": modified or f"2026-12-08T{index % 24:02d}:00:00+00:00",
        "created_at": "2026-12-08T00:00:00+00:00",
        "duplicate_of_uid": "",
        "_difficulty": {
            "score": score,
            "recommended_rank": {
                "key": "silver",
                "index": 3,
                "full_name": "白银 III",
            },
            "lexical": 1000.0,
            "syntax": 1000.0,
            "abstraction": 1000.0,
            "idiom": 1000.0,
            "structure": 1000.0,
            "model_prior": 1000.0,
            "features": {"word_count": 500 + index},
            "computed_at": "2026-12-08T00:00:00+00:00",
        },
    }


class ArticleIndexTests(unittest.TestCase):
    def test_incremental_library_only_parses_changed_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            study_dir.mkdir(parents=True)
            paths = []
            for index in range(3):
                path = study_dir / f"article-{index}.json"
                path.write_text(
                    json.dumps(study_payload(index), ensure_ascii=False),
                    encoding="utf-8",
                )
                paths.append(path)
            library = StudyLibrary(root, study_dir, [study_dir])
            with patch.object(
                library,
                "_entry_from_path",
                wraps=library._entry_from_path,
            ) as parser:
                library.refresh()
                self.assertEqual(parser.call_count, 3)
                parser.reset_mock()
                library.refresh()
                self.assertEqual(parser.call_count, 0)
                time.sleep(0.01)
                paths[1].write_text(
                    json.dumps(
                        study_payload(1, "Changed body with a new argument and evidence."),
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                library.refresh()
                self.assertEqual(parser.call_count, 1)

    def test_query_filter_sort_cursor_and_rebuild_after_corruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            index = ArticleIndex(root)
            entries = [index_entry(number) for number in range(40)]
            records = index.sync(entries)
            self.assertEqual(len(records), 40)
            page, cursor = index.query(
                query="Article",
                source="Journal 2",
                sort="difficulty",
                limit=5,
            )
            self.assertEqual(len(page), 5)
            self.assertIsNotNone(cursor)
            self.assertTrue(
                all("Journal 2" in row["source"] for row in page)
            )
            scores = [
                row["difficulty_data"]["score"]
                for row in page
            ]
            self.assertEqual(scores, sorted(scores, reverse=True))

            index.path.write_text("{broken", encoding="utf-8")
            rebuilt = ArticleIndex(root)
            rebuilt.sync(entries[:3])
            self.assertEqual(len(rebuilt.records()), 3)
            self.assertTrue(index.path.is_file())
            self.assertTrue(list((root / "index").glob("*.corrupt-*")))

    def test_move_modify_and_delete_invalidate_index_in_one_scan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            study_dir.mkdir(parents=True)
            moved_from = study_dir / "before.json"
            moved_to = study_dir / "renamed.json"
            moved_from.write_text(
                json.dumps(study_payload(1), ensure_ascii=False),
                encoding="utf-8",
            )
            library = StudyLibrary(root, study_dir, [study_dir])
            index = ArticleIndex(root)
            first = index.sync(library.refresh())[0]
            uid = first["article_uid"]
            old_hash = first["content_hash"]

            moved_from.rename(moved_to)
            moved = index.sync(library.refresh())[0]
            self.assertEqual(moved["article_uid"], uid)
            self.assertTrue(moved["relative_path"].endswith("renamed.json"))
            self.assertEqual(moved["content_hash"], old_hash)

            time.sleep(0.01)
            moved_to.write_text(
                json.dumps(
                    study_payload(
                        1,
                        "This revised article introduces significantly more abstract "
                        "institutional vocabulary and a substantially longer argument.",
                    ),
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            changed = index.sync(library.refresh())[0]
            self.assertEqual(changed["article_uid"], uid)
            self.assertNotEqual(changed["content_hash"], old_hash)

            moved_to.unlink()
            self.assertEqual(library.refresh(), [])
            self.assertEqual(index.sync([]), [])

    def test_500_article_index_p95_stays_under_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            index = ArticleIndex(Path(temporary))
            index.sync([index_entry(number) for number in range(500)])
            list_times = []
            aggregate_times = []
            for _ in range(20):
                started = time.perf_counter()
                index.query(limit=50, sort="recent")
                list_times.append(time.perf_counter() - started)

                started = time.perf_counter()
                rows = index.records()
                _summary = {
                    "articles": len(rows),
                    "words": sum(row.get("word_count", 0) for row in rows),
                    "recommended": sorted(
                        rows,
                        key=lambda row: abs(
                            row["difficulty_data"]["score"] - 1500
                        ),
                    )[:4],
                }
                aggregate_times.append(time.perf_counter() - started)

            list_p95 = sorted(list_times)[18]
            aggregate_p95 = sorted(aggregate_times)[18]
            self.assertLess(list_p95, 0.5)
            self.assertLess(aggregate_p95, 0.3)


if __name__ == "__main__":
    unittest.main()
