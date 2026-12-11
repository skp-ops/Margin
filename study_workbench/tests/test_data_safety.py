from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.platform.data_safety import DataSafetyError, DataSafetyManager  # noqa: E402
from workbench.library.store import StudyLibrary  # noqa: E402
from workbench.core.persistence import StateStorageError, atomic_write_json, recover_json_file


def sample_study(title: str = "Data safety article") -> dict:
    return {
        "meta": {
            "title_en": title,
            "title_cn": "数据安全测试",
            "source": "Safety Journal / 2026-12-08",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing",
            "background": "测试备份与恢复。",
            "reading_question": "如何保护学习数据？",
            "argument_map": [{"label": "问题", "text": "文件损坏。"}],
        },
        "paragraphs": [
            {
                "index": 1,
                "topic": "备份",
                "reading_note": "测试。",
                "en": "A durable local backup protects learning progress from accidental corruption.",
                "cn": "持久备份可以保护学习进度免受意外损坏。",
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


class JsonSafetyTests(unittest.TestCase):
    def test_writes_rotate_backups_and_refuse_to_overwrite_corruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            atomic_write_json(path, {"version": 1, "value": "first"})
            atomic_write_json(path, {"version": 1, "value": "second"})
            backup = Path(str(path) + ".bak.1")
            self.assertTrue(backup.is_file())
            self.assertEqual(json.loads(backup.read_text())["value"], "first")

            path.write_text("{ not valid json", encoding="utf-8")
            with self.assertRaises(StateStorageError):
                atomic_write_json(path, {"version": 1, "value": "third"})
            self.assertEqual(path.read_text(encoding="utf-8"), "{ not valid json")
            corrupt_copies = list(path.parent.glob("state.json.corrupt-*"))
            self.assertEqual(len(corrupt_copies), 1)

            recovered, diagnostic = recover_json_file(
                path,
                {"version": 1, "value": "default"},
                lambda value: isinstance(value, dict),
            )
            self.assertEqual(diagnostic["status"], "recovered")
            self.assertEqual(recovered["value"], "first")
            self.assertTrue(path.is_file())
            atomic_write_json(path, {"version": 1, "value": "repaired"})
            self.assertEqual(json.loads(path.read_text())["value"], "repaired")

    def test_snapshot_preview_and_restore_are_checksum_verified(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            learning = root / "data" / "learning"
            learning.mkdir(parents=True)
            notebook = learning / "notebook.json"
            atomic_write_json(
                notebook,
                {"version": 1, "items": {"word": {"term": "word"}}, "patterns": {}},
            )
            jobs = root / "data" / "jobs" / "jobs.json"
            jobs.parent.mkdir(parents=True)
            atomic_write_json(jobs, {"version": 1, "jobs": []})
            manager = DataSafetyManager(root)
            snapshot = manager.create_snapshot(
                label="test",
                include_articles=False,
            )
            self.assertGreaterEqual(snapshot["file_count"], 1)
            self.assertFalse(
                any(item["path"].startswith("data/jobs/") for item in snapshot["files"])
            )

            atomic_write_json(
                notebook,
                {"version": 1, "items": {}, "patterns": {}},
            )
            preview = manager.preview_restore(snapshot["id"])
            self.assertEqual(preview["counts"]["overwrite"], 1)
            with self.assertRaises(DataSafetyError):
                manager.restore(
                    snapshot_id=snapshot["id"],
                    token=preview["token"],
                    confirmation="",
                )
            restored = manager.restore(
                snapshot_id=snapshot["id"],
                token=preview["token"],
                confirmation="RESTORE",
            )
            self.assertEqual(restored["restored"], 1)
            self.assertTrue(restored["pre_restore_snapshot"])
            stored = json.loads(notebook.read_text(encoding="utf-8"))
            self.assertIn("word", stored["items"])

            latest = manager.latest_snapshot()
            self.assertEqual(latest["id"], restored["pre_restore_snapshot"])
            with self.assertRaises(DataSafetyError):
                manager.delete_snapshot(latest["id"], confirmation="")
            deleted = manager.delete_snapshot(
                latest["id"],
                confirmation="DELETE",
            )
            self.assertTrue(deleted["deleted"])
            self.assertEqual(deleted["remaining"], 1)
            self.assertEqual(manager.latest_snapshot()["id"], snapshot["id"])
            self.assertFalse(
                (manager.snapshot_root / latest["id"]).exists()
            )
            log_path = manager.backup_root / ".deletion_log.json"
            log = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(log["records"][0]["snapshot_id"], latest["id"])

    def test_diagnostics_reports_corrupt_copies_and_read_only_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            learning = root / "data" / "learning"
            learning.mkdir(parents=True)
            state = learning / "profile.json"
            state.write_text("{ broken", encoding="utf-8")
            recover_json_file(state, {}, lambda value: isinstance(value, dict))
            manager = DataSafetyManager(root)
            diagnostics = manager.diagnostics()
            self.assertFalse(diagnostics["ok"])
            self.assertEqual(len(diagnostics["corrupt_copies"]), 1)
            self.assertEqual(len(diagnostics["read_only_files"]), 1)


class TrashLifecycleTests(unittest.TestCase):
    def test_delete_list_restore_keeps_identity_and_handles_collision(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            entry = library.save(sample_study(), filename_hint="trash-test.json")
            deleted = library.delete(entry["id"])
            self.assertTrue(deleted["trash_id"])
            trashed = library.list_trash()
            self.assertEqual(len(trashed), 1)
            self.assertEqual(trashed[0]["article_uid"], entry["article_uid"])

            original_path = study_dir / "trash-test.json"
            original_path.write_text(
                json.dumps(sample_study("Collision"), ensure_ascii=False),
                encoding="utf-8",
            )
            restored = library.restore_trash(deleted["trash_id"])
            self.assertEqual(restored["article"]["article_uid"], entry["article_uid"])
            self.assertNotEqual(restored["article"]["relative_path"], deleted["article"]["relative_path"])
            self.assertEqual(library.list_trash(), [])

    def test_permanent_delete_keeps_a_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            study_dir = root / "data" / "studies"
            library = StudyLibrary(root, study_dir, [study_dir])
            entry = library.save(sample_study(), filename_hint="delete-test.json")
            deleted = library.delete(entry["id"])
            result = library.permanently_delete_trash(deleted["trash_id"])
            self.assertTrue(result["deleted_permanently"])
            self.assertEqual(result["receipt"]["article_uid"], entry["article_uid"])
            self.assertEqual(library.list_trash(), [])
            stored = json.loads(library.trash_deletion_log_path.read_text(encoding="utf-8"))
            self.assertEqual(stored["records"][0]["sha256"], result["receipt"]["sha256"])


class SnapshotRetentionTests(unittest.TestCase):
    def _manager(self, root: Path, daily_retention=3, total_retention=6):
        return DataSafetyManager(
            root,
            data_root=root / "data",
            daily_retention=daily_retention,
            total_retention=total_retention,
        )

    def _fake_snapshot(self, manager: DataSafetyManager, name: str, label: str):
        directory = manager.snapshot_root / name
        directory.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            directory / "manifest.json",
            {
                "version": 1,
                "id": name,
                "label": label,
                "created_at": f"2026-12-0{name[-1]}T00:00:00+00:00",
                "include_articles": False,
                "file_count": 1,
                "total_bytes": 10,
                "files": [],
            },
        )

    def test_daily_and_total_retention_prune_oldest_snapshots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = self._manager(root, daily_retention=3, total_retention=6)
            for index in range(1, 9):
                self._fake_snapshot(
                    manager,
                    f"2026120{index}T000000Z-daily-abcde{index}",
                    "daily",
                )
            for index in range(1, 4):
                self._fake_snapshot(
                    manager,
                    f"2026112{index}T000000Z-manual-abcde{index}",
                    "manual",
                )
            result = manager.prune_snapshots()
            self.assertEqual(result["policy"]["daily_keep"], 3)
            self.assertEqual(result["policy"]["total_keep"], 6)
            remaining = {
                path.name for path in manager._snapshot_dirs_newest_first()
            }
            self.assertEqual(len(remaining), 6)
            self.assertIn("20261208T000000Z-daily-abcde8", remaining)
            self.assertNotIn("20261201T000000Z-daily-abcde1", remaining)
            daily_left = sum(1 for name in remaining if "-daily-" in name)
            self.assertLessEqual(daily_left, 3)

    def test_create_snapshot_applies_policy_and_reports_it_in_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = self._manager(root, daily_retention=2, total_retention=4)
            for label in ("daily", "manual", "daily", "daily", "manual", "manual"):
                manager.create_snapshot(label=label, include_articles=False)
            snapshots = manager.list_snapshots(limit=50)
            self.assertEqual(len(snapshots), 4)
            diagnostics = manager.diagnostics()
            self.assertEqual(
                diagnostics["snapshot_policy"]["daily_keep"],
                2,
            )


if __name__ == "__main__":
    unittest.main()
