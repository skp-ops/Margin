from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.library.store import (
    StudyLibrary,
    legacy_study_storage_key,
    stable_study_storage_key,
)


def sample_study(title: str = "Identity test article") -> dict:
    return {
        "meta": {
            "title_en": title,
            "title_cn": "身份测试文章",
            "source": "Test Journal / 2026-12-08",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing",
            "background": "身份注册表测试。",
            "reading_question": "如何保持文章身份稳定？",
            "argument_map": [{"label": "问题", "text": "路径变化。"}],
        },
        "paragraphs": [
            {
                "index": 1,
                "topic": "身份",
                "reading_note": "测试稳定 UID。",
                "en": (
                    "A stable article identity should survive a file rename "
                    "and a directory move without disconnecting learning history."
                ),
                "cn": "稳定的文章身份应能在文件改名和目录移动后保留学习历史。",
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


def write_study(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


class ArticleIdentityTests(unittest.TestCase):
    def test_legacy_file_gets_registry_uid_without_rewriting_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            path = study_dir / "legacy.json"
            original = sample_study()
            write_study(path, original)
            original_text = path.read_text(encoding="utf-8")

            library = StudyLibrary(root, study_dir, [study_dir])
            entry = library.refresh(force=True)[0]
            self.assertTrue(entry["article_uid"].startswith("art_"))
            self.assertNotEqual(entry["id"], entry["article_uid"])
            self.assertEqual(entry["workspace_schema_version"], 1)
            self.assertEqual(path.read_text(encoding="utf-8"), original_text)
            self.assertTrue(library.registry_path.is_file())

            reloaded = StudyLibrary(root, study_dir, [study_dir])
            second = reloaded.refresh(force=True)[0]
            self.assertEqual(second["article_uid"], entry["article_uid"])
            self.assertEqual(second["id"], entry["id"])
            self.assertEqual(reloaded.identity_health()["unique_uid_count"], 1)

    def test_rename_and_move_keep_uid_canonical_id_and_old_aliases(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            original_path = study_dir / "before.json"
            write_study(original_path, sample_study())
            library = StudyLibrary(root, study_dir, [study_dir])
            original = library.refresh(force=True)[0]
            old_path_id = original["id"]
            article_uid = original["article_uid"]

            moved_path = study_dir / "archive" / "after-rename.json"
            moved_path.parent.mkdir(parents=True)
            shutil.move(str(original_path), str(moved_path))
            moved = library.refresh(force=True)[0]
            self.assertEqual(moved["id"], original["id"])
            self.assertEqual(moved["article_uid"], article_uid)
            self.assertEqual(moved["relative_path"], "data/studies/archive/after-rename.json")
            self.assertEqual(moved["identity_match"], "moved_by_content")
            self.assertIn(
                old_path_id,
                moved["aliases"],
            )

            self.assertEqual(library.get_entry(old_path_id)["id"], original["id"])
            self.assertEqual(library.get_entry(article_uid)["id"], original["id"])
            new_path_id = hashlib.sha256(
                moved["relative_path"].encode("utf-8")
            ).hexdigest()[:20]
            self.assertEqual(library.get_entry(new_path_id)["id"], original["id"])
            _data, loaded = library.read(article_uid)
            self.assertEqual(loaded["relative_path"], moved["relative_path"])

    def test_editing_same_path_keeps_uid_and_accumulates_content_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            path = study_dir / "article.json"
            write_study(path, sample_study("Original title"))
            library = StudyLibrary(root, study_dir, [study_dir])
            first = library.refresh(force=True)[0]

            edited = sample_study("Revised title")
            edited["paragraphs"][0]["en"] += " This paragraph was intentionally revised."
            write_study(path, edited)
            second = library.refresh(force=True)[0]
            self.assertEqual(second["article_uid"], first["article_uid"])
            self.assertEqual(second["id"], first["id"])
            self.assertNotEqual(second["content_hash"], first["content_hash"])
            self.assertIn(first["content_hash"], second["content_hashes"])
            self.assertEqual(
                set(second["title_aliases"]),
                {"Original title", "Revised title"},
            )
            self.assertIn(
                legacy_study_storage_key({"meta": {"title_en": "Original title"}}),
                second["legacy_storage_keys"],
            )
            self.assertTrue(
                stable_study_storage_key(second["article_uid"]).startswith(
                    "periodical_study_v2_art_"
                )
            )

    def test_saved_article_persists_uid_and_independent_duplicate_gets_new_uid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            first = library.save(sample_study(), filename_hint="first.json")
            first_data, _ = library.read(first["id"])
            self.assertEqual(first_data["_workspace"]["schema_version"], 2)
            self.assertEqual(
                first_data["_workspace"]["article_uid"],
                first["article_uid"],
            )
            self.assertTrue(
                first_data["_workspace"]["content_hash"].startswith("sha256:")
            )

            duplicate = library.save(sample_study(), filename_hint="copy.json")
            self.assertNotEqual(duplicate["article_uid"], first["article_uid"])
            self.assertEqual(duplicate["duplicate_of_uid"], first["article_uid"])
            report = library.find_duplicates(sample_study())
            self.assertEqual(report["duplicate_count"], 2)
            self.assertEqual(
                {item["article_uid"] for item in report["duplicates"]},
                {first["article_uid"], duplicate["article_uid"]},
            )

            reloaded = StudyLibrary(root, study_dir, [study_dir])
            entries = reloaded.refresh(force=True)
            self.assertEqual(len({entry["article_uid"] for entry in entries}), 2)
            self.assertEqual(len({entry["id"] for entry in entries}), 2)

    def test_two_identical_files_created_before_first_scan_remain_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            write_study(study_dir / "one.json", sample_study())
            write_study(study_dir / "two.json", sample_study())
            library = StudyLibrary(root, study_dir, [study_dir])
            entries = library.refresh(force=True)
            self.assertEqual(len(entries), 2)
            self.assertEqual(len({entry["article_uid"] for entry in entries}), 2)
            self.assertEqual(len([entry for entry in entries if entry["duplicate_of_uid"]]), 1)


if __name__ == "__main__":
    unittest.main()
