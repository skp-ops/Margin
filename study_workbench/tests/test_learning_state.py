from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.learner.state import LearningStateError, LearningStateStore  # noqa: E402


class LearningStateStoreTests(unittest.TestCase):
    def test_progress_survives_restart_and_stale_revision_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = LearningStateStore(root)
            first = store.patch_article(
                "art-7f7a2c5e",
                {
                    "reading_percent": 63,
                    "active_paragraph": 5,
                    "practice_done": 2,
                    "practice_total": 10,
                    "vocab_mastered": 3,
                    "client_revision": 0,
                    "occurred_at": "2026-12-08T08:15:30Z",
                },
            )
            self.assertEqual(first["progress"]["revision"], 1)

            with self.assertRaises(LearningStateError) as raised:
                store.patch_article(
                    "art-7f7a2c5e",
                    {
                        "reading_percent": 90,
                        "client_revision": 0,
                        "occurred_at": "2026-12-08T08:16:30Z",
                    },
                )
            self.assertEqual(raised.exception.status, 409)
            self.assertEqual(
                raised.exception.details["current"]["reading_percent"],
                63,
            )

            reloaded = LearningStateStore(root)
            progress = reloaded.bootstrap()["progress"]["art-7f7a2c5e"]
            self.assertEqual(progress["reading"], 63)
            self.assertEqual(progress["activeParagraph"], 5)
            self.assertEqual(progress["practice"], 2)
            self.assertEqual(progress["vocab"], 3)
            self.assertEqual(progress["revision"], 1)

    def test_attempt_and_activity_events_are_idempotent_and_use_local_day(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = LearningStateStore(Path(temporary))
            attempt = {
                "op_id": "attempt-event-1",
                "article_uid": "art-1",
                "exercise_id": "p3-ex2",
                "exercise_type": "choice",
                "correct": False,
                "prompt": "What does the writer imply?",
                "occurred_at": "2026-12-07T16:30:00Z",
                "timezone": "Asia/Shanghai",
                "source": "workbench",
            }
            first = store.record_attempt(attempt)
            second = store.record_attempt(attempt)
            self.assertFalse(first["duplicate"])
            self.assertTrue(second["duplicate"])
            self.assertEqual(second["event"]["local_date"], "2026-12-08")

            activity = {
                "op_id": "activity-event-1",
                "event_type": "reading_session",
                "article_uid": "art-1",
                "payload": {"paragraphs": 3},
                "occurred_at": "2026-12-07T15:59:00Z",
                "timezone": "Asia/Shanghai",
            }
            self.assertFalse(store.record_activity(activity)["duplicate"])
            self.assertTrue(store.record_activity(activity)["duplicate"])

            bootstrap = store.bootstrap(article_uid="art-1")
            self.assertEqual(len(bootstrap["recent_attempts"]), 1)
            self.assertEqual(len(bootstrap["recent_activity"]), 1)
            self.assertEqual(
                bootstrap["recent_attempts"][0]["exercise_id"],
                "p3-ex2",
            )
            self.assertEqual(
                bootstrap["progress"]["art-1"]["wrongExerciseIds"],
                ["p3-ex2"],
            )
            self.assertIn(
                "2026-12-08",
                bootstrap["progress"]["art-1"]["activityDates"],
            )

    def test_wrong_attempt_query_uses_only_each_exercises_latest_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = LearningStateStore(Path(temporary))
            base = {
                "article_uid": "art-wrong",
                "exercise_id": "exercise-1",
                "exercise_type": "choice",
                "timezone": "Asia/Shanghai",
            }
            store.record_attempt(
                {
                    **base,
                    "op_id": "wrong-1",
                    "correct": False,
                    "prompt": "What does mitigate mean?",
                    "occurred_at": "2026-12-08T08:00:00Z",
                }
            )
            store.record_attempt(
                {
                    **base,
                    "op_id": "correct-later",
                    "correct": True,
                    "prompt": "What does mitigate mean?",
                    "occurred_at": "2026-12-08T08:01:00Z",
                }
            )
            self.assertEqual(store.wrong_attempts(), [])

            store.record_attempt(
                {
                    **base,
                    "op_id": "wrong-latest",
                    "correct": False,
                    "prompt": "What does mitigate mean in the policy paragraph?",
                    "occurred_at": "2026-12-08T08:02:00Z",
                }
            )
            rows = store.wrong_attempts()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["op_id"], "wrong-latest")
            self.assertIn("mitigate", rows[0]["prompt"])

    def test_sync_receipt_prevents_duplicate_progress_application(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = LearningStateStore(Path(temporary))
            operation = {
                "op_id": "sync-progress-1",
                "type": "article_progress",
                "payload": {
                    "article_uid": "art-1",
                    "reading_percent": 35,
                    "practice_done": 1,
                    "client_revision": 0,
                    "occurred_at": "2026-12-08T08:00:00Z",
                },
            }
            first = store.sync([operation])
            second = store.sync([operation])
            self.assertTrue(first["ok"])
            self.assertTrue(second["ok"])
            self.assertFalse(first["results"][0]["duplicate"])
            self.assertTrue(second["results"][0]["duplicate"])
            progress = store.bootstrap()["progress"]["art-1"]
            self.assertEqual(progress["revision"], 1)
            self.assertEqual(progress["reading"], 35)

    def test_local_storage_migration_is_idempotent_and_preserves_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = LearningStateStore(Path(temporary))
            payload = {
                "progress": {
                    "articles": {
                        "art-1": {
                            "reading": 72,
                            "practice": 3,
                            "practiceTotal": 12,
                            "vocab": 2,
                            "activeParagraph": 4,
                            "lastStudiedAt": "2026-12-07T16:30:00Z",
                            "activityDates": ["2026-12-06", "2026-12-08"],
                            "wrongExerciseIds": ["legacy-wrong"],
                            "practiceAttempts": [
                                {
                                    "id": "ex-1",
                                    "type": "choice",
                                    "correct": True,
                                    "prompt": "First",
                                    "at": "2026-12-07T16:20:00Z",
                                },
                                {
                                    "id": "ex-2",
                                    "type": "recall",
                                    "correct": False,
                                    "prompt": "Second",
                                    "at": "2026-12-07T16:30:00Z",
                                },
                            ],
                        }
                    },
                    "mastered_terms": ["make a concession", "set out"],
                },
                "timezone": "Asia/Shanghai",
            }
            first = store.migrate_local(payload)
            second = store.migrate_local(payload)
            self.assertTrue(first["source_preserved"])
            self.assertGreaterEqual(first["attempts_added"], 3)
            self.assertEqual(second["attempts_added"], 0)
            self.assertEqual(
                second["attempts_already_present"],
                first["attempts_added"],
            )

            bootstrap = store.bootstrap()
            progress = bootstrap["progress"]["art-1"]
            self.assertEqual(progress["reading"], 72)
            self.assertEqual(progress["practice"], 3)
            self.assertEqual(progress["vocab"], 2)
            self.assertIn("ex-2", progress["wrongExerciseIds"])
            self.assertIn("legacy-wrong", progress["wrongExerciseIds"])
            self.assertEqual(
                set(bootstrap["mastered_terms"]),
                {"make a concession", "set out"},
            )
            self.assertIn("2026-12-06", progress["activityDates"])
            self.assertIn("2026-12-08", progress["activityDates"])

    def test_learning_payload_merges_fallback_without_regressing_server(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = LearningStateStore(Path(temporary))
            store.patch_article(
                "art-1",
                {
                    "reading_percent": 80,
                    "practice_done": 5,
                    "client_revision": 0,
                    "occurred_at": "2026-12-08T08:00:00Z",
                },
            )
            payload = store.learning_payload(
                {
                    "articles": {
                        "art-1": {
                            "reading": 40,
                            "practice": 7,
                            "lastStudiedAt": "2026-12-08T09:00:00Z",
                        },
                        "art-2": {"reading": 12, "practice": 1},
                    },
                    "mastered_terms": ["new phrase"],
                }
            )
            self.assertEqual(payload["articles"]["art-1"]["reading"], 80)
            self.assertEqual(payload["articles"]["art-1"]["practice"], 7)
            self.assertEqual(payload["articles"]["art-2"]["reading"], 12)
            self.assertIn("new phrase", payload["mastered_terms"])


if __name__ == "__main__":
    unittest.main()
