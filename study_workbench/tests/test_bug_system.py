"""System tests for the periodical study workbench.

These tests exercise the real HTTP layer (``server.WorkbenchHandler`` /
``WorkbenchServer``) end to end. To keep the user's real data untouched, all
stateful module globals (library, notebook, profile, stats, assessment, jobs,
batches, usage ledger) are temporarily replaced with instances rooted in a
temporary directory and restored after the test class finishes.

Like ``test_bug_localization.py``, tests that exposed a known bug used to be
decorated with ``unittest.expectedFailure``; the decorators were removed after
the production fixes.
"""

from __future__ import annotations

import json
import http.client
import math
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import server as workbench_server  # noqa: E402
from annotations import AnnotationManager  # noqa: E402
from assessment import AssessmentManager  # noqa: E402
from article_index import ArticleIndex  # noqa: E402
from batches import BatchManager  # noqa: E402
from data_safety import DataSafetyManager  # noqa: E402
from difficulty import DifficultyIndex  # noqa: E402
from jobs import AnalysisJobManager  # noqa: E402
from learning_state import LearningStateStore  # noqa: E402
from library import StudyLibrary, stable_study_storage_key  # noqa: E402
from notebook import Notebook  # noqa: E402
from persistence import UsageLedger  # noqa: E402
from qa_service import QAService  # noqa: E402
from rank import LearnerProfile  # noqa: E402
from search_index import SearchIndex  # noqa: E402
from stats import StatsAggregator  # noqa: E402
from study_plan import TodayPlanManager  # noqa: E402


def _study_payload() -> dict:
    return {
        "meta": {
            "title_en": "A system test article",
            "title_cn": "系统测试文章",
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


def _local_question_payload(count: int = 24) -> dict:
    questions = []
    for index in range(count):
        term = f"systemword{index:03d}"
        meaning = f"系统测试释义 {index}"
        questions.append(
            {
                "id": f"system_dict_{index:03d}",
                "type": "choice",
                "difficulty": round(-0.6 + (index % 20) * 0.1, 2),
                "discrimination": 0.95,
                "prompt_cn": f"英语单词“{term}”最可能的意思是？",
                "prompt_en": term,
                "options": [
                    {"id": "A", "text": meaning, "correct": True},
                    {"id": "B", "text": f"干扰释义 B {index}", "correct": False},
                    {"id": "C", "text": f"干扰释义 C {index}", "correct": False},
                ],
                "answer": "A",
                "explanation": f"“{term}”的核心释义是“{meaning}”。",
                "skills": ["vocabulary"],
            }
        )
    return {
        "version": 1,
        "generated_at": "2026-12-08T00:00:00Z",
        "questions": questions,
    }


class _StubOpenAIHandler(BaseHTTPRequestHandler):
    """Returns one study JSON or one exam question depending on the prompt."""

    calls = 0

    def log_message(self, fmt, *args):  # pragma: no cover - silence
        pass

    def do_POST(self) -> None:
        type(self).calls += 1
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        system = ""
        messages = body.get("messages") or body.get("input") or []
        if messages:
            first = messages[0]
            system = first.get("content") if isinstance(first, dict) else str(first)
        if "English assessment author" in str(system):
            import re as regex_module

            user_content = ""
            for message in messages:
                if isinstance(message, dict):
                    user_content += str(message.get("content") or "")
            match = regex_module.search(r"恰好 (\d+) 道题", str(user_content))
            count = int(match.group(1)) if match else 5
            band_match = regex_module.search(
                r"\[(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)\]",
                str(user_content),
            )
            difficulty = (
                round(
                    (float(band_match.group(1)) + float(band_match.group(2))) / 2,
                    2,
                )
                if band_match
                else -0.5
            )
            batch_token = uuid.uuid4().hex[:8]
            prompt_cn_frames = (
                "选择最合适的选项。",
                "请根据上下文选出最佳答案。",
                "判断下面哪一项最符合句意。",
            )
            prompt_en_frames = (
                "Batch {token} item {index}: she decided to ___ the meeting.",
                "In batch {token}, question {index}: they chose to ___ the plan.",
                "Reading set {token}, item {index}: we need to ___ the deadline.",
            )
            questions = [
                {
                    "type": "choice" if index % 2 == 0 else "cloze",
                    "difficulty": difficulty,
                    "discrimination": 1.0,
                    "prompt_cn": prompt_cn_frames[index % len(prompt_cn_frames)],
                    "prompt_en": prompt_en_frames[index % len(prompt_en_frames)].format(
                        token=batch_token,
                        index=index,
                    ),
                    "options": ["postpone", "cancel", "hold", "attend"],
                    "answer": "A",
                    "explanation": "postpone 表示“推迟”。",
                    "skills": ["vocabulary"],
                }
                for index in range(count)
            ]
            content = json.dumps(questions)
        else:
            study = {
                "meta": {
                    "title_en": "Stub article",
                    "title_cn": "桩文章",
                    "source": "Stub / 2026-12-08",
                    "difficulty": "外刊进阶 / C1",
                    "category": "Testing",
                    "background": "b",
                    "reading_question": "q",
                    "argument_map": [{"label": "l", "text": "t"}],
                },
                "paragraphs": [
                    {
                        "index": 1,
                        "topic": "t",
                        "reading_note": "r",
                        "en": (
                            "A careful reader notices how the argument changes "
                            "direction and then tracks both the claim and the "
                            "pressure placed on that claim."
                        ),
                        "cn": "c",
                        "vocab": [],
                        "short_sentences": [],
                        "grammar": [],
                        "exercises": [
                            {
                                "type": "choice",
                                "prompt_cn": "选择。",
                                "prompt_en": "stem",
                                "options": ["one", "two", "three", "four"],
                                "answer_index": 1,
                                "explanation": "x",
                            }
                        ],
                        "c2e_practice": [],
                    }
                ],
                "exercises": [],
                "vocab_summary": {"notes": "", "extra_items": []},
            }
            content = json.dumps(study)
        payload = json.dumps(
            {
                "id": "stub",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class WorkbenchSystemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        root = Path(cls.temporary.name)
        cls.root = root
        study_dir = root / "data" / "studies"
        study_dir.mkdir(parents=True)

        cls._originals = {
            name: getattr(workbench_server, name)
            for name in (
                "LIBRARY",
                "WORKSPACE_SETTINGS",
                "USAGE_LEDGER",
                "JOBS",
                "BATCHES",
                "ASSESSMENT",
                "PROFILE",
                "DIFFICULTY",
                "ARTICLE_INDEX",
                "SEARCH_INDEX",
                "NOTEBOOK",
                "ANNOTATIONS",
                "STATS",
                "LEARNING_STATE",
                "DATA_SAFETY",
                "PLAN",
                "QA",
            )
        }
        cls._usage = UsageLedger(root / "usage" / "ledger.json")
        cls._jobs = AnalysisJobManager(
            keep_finished=5,
            persist_path=root / "jobs" / "jobs.json",
            usage_ledger=cls._usage,
        )
        workbench_server.LIBRARY = StudyLibrary(root, study_dir, [study_dir])
        workbench_server.WORKSPACE_SETTINGS = {
            "library_dir": str(study_dir),
        }
        workbench_server.USAGE_LEDGER = cls._usage
        workbench_server.JOBS = cls._jobs
        workbench_server.BATCHES = BatchManager(cls._jobs, root / "batches")
        workbench_server.ASSESSMENT = AssessmentManager(
            root,
            usage_ledger=cls._usage,
            on_generation_update=workbench_server._exam_generation_update,
        )
        workbench_server.PROFILE = LearnerProfile(root)
        workbench_server.DIFFICULTY = DifficultyIndex(root)
        workbench_server.ARTICLE_INDEX = ArticleIndex(root)
        workbench_server.SEARCH_INDEX = SearchIndex(root)
        workbench_server.NOTEBOOK = Notebook(root)
        workbench_server.ANNOTATIONS = AnnotationManager(root)
        workbench_server.STATS = StatsAggregator(root)
        workbench_server.LEARNING_STATE = LearningStateStore(root)
        workbench_server.DATA_SAFETY = DataSafetyManager(root, data_root=root)
        workbench_server.PLAN = TodayPlanManager(root)
        workbench_server.QA = QAService(root, usage_ledger=cls._usage)

        cls.httpd = workbench_server.WorkbenchServer(
            ("127.0.0.1", 0),
            workbench_server.WorkbenchHandler,
        )
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        with urllib.request.urlopen(
            cls.base + "/api/health",
            timeout=5,
        ) as response:
            set_cookie = response.headers.get("Set-Cookie", "")
        cls.session_cookie = set_cookie.split(";", 1)[0]
        cls.client_headers = {
            "Cookie": cls.session_cookie,
            "X-Workbench-Client": "periodical-workbench-web",
        }
        cls.stub_httpd = HTTPServer(("127.0.0.1", 0), _StubOpenAIHandler)
        cls.stub_port = cls.stub_httpd.server_address[1]
        cls.stub_thread = threading.Thread(target=cls.stub_httpd.serve_forever, daemon=True)
        cls.stub_thread.start()

    def setUp(self) -> None:
        # Each system test starts from an empty article library so a file left
        # behind by one scenario cannot pollute another.
        study_dir = Path(workbench_server.WORKSPACE_SETTINGS["library_dir"])
        for path in study_dir.rglob("*.json"):
            path.unlink()
        state_path = self.root / "learning" / "workbench.db"
        for path in (
            state_path,
            state_path.with_name(state_path.name + "-wal"),
            state_path.with_name(state_path.name + "-shm"),
            self.root / "data" / "index" / "article_registry.json",
        ):
            if path.exists():
                path.unlink()
        for folder in (
            self.root / "data" / "trash",
            self.root / "backups",
        ):
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True, exist_ok=True)
        for folder in (
            self.root / "learning",
            self.root / "index",
            self.root / "usage",
        ):
            folder.mkdir(parents=True, exist_ok=True)
            for path in folder.iterdir():
                if path.is_file():
                    path.unlink()
        question_dir = self.root / "questions"
        if question_dir.exists():
            shutil.rmtree(question_dir)
        workbench_server.LIBRARY = StudyLibrary(
            self.root,
            study_dir,
            [study_dir],
        )
        usage = UsageLedger(self.root / "usage" / "ledger.json")
        workbench_server.USAGE_LEDGER = usage
        workbench_server.JOBS._usage_ledger = usage
        workbench_server.ASSESSMENT = AssessmentManager(
            self.root,
            usage_ledger=usage,
            on_generation_update=workbench_server._exam_generation_update,
        )
        workbench_server.PROFILE = LearnerProfile(self.root)
        workbench_server.DIFFICULTY = DifficultyIndex(self.root)
        workbench_server.ARTICLE_INDEX = ArticleIndex(self.root)
        workbench_server.SEARCH_INDEX = SearchIndex(self.root)
        workbench_server.NOTEBOOK = Notebook(self.root)
        workbench_server.ANNOTATIONS = AnnotationManager(self.root)
        workbench_server.STATS = StatsAggregator(self.root)
        workbench_server.LEARNING_STATE = LearningStateStore(self.root)
        workbench_server.DATA_SAFETY = DataSafetyManager(
            self.root,
            data_root=self.root,
        )
        workbench_server.PLAN = TodayPlanManager(self.root)
        workbench_server.QA = QAService(self.root, usage_ledger=usage)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls.stub_httpd.shutdown()
        cls.stub_httpd.server_close()
        cls.stub_thread.join(timeout=5)
        for name, value in cls._originals.items():
            setattr(workbench_server, name, value)
        cls.temporary.cleanup()

    def request(self, method: str, path: str, body=None):
        data = (
            json.dumps(body, ensure_ascii=False).encode("utf-8")
            if body is not None
            else None
        )
        headers = {"Content-Type": "application/json"} if data is not None else {}
        headers.update(self.client_headers)
        request = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"raw": raw.decode("utf-8", errors="replace")}
        return status, payload

    def test_article_lifecycle_over_http(self):
        status, payload = self.request(
            "POST", "/api/articles", {"data": _study_payload(), "filename": "lifecycle.json"}
        )
        self.assertEqual(status, 201)
        article_id = payload["article"]["id"]
        status, payload = self.request("GET", "/api/articles")
        self.assertEqual(status, 200)
        article = next(
            item for item in payload["articles"] if item["id"] == article_id
        )
        self.assertGreater(article.get("difficulty_score", 0), 0)
        self.assertTrue(article.get("recommended_rank"))
        status, payload = self.request("GET", f"/api/articles/{article_id}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["meta"]["title_en"], "A system test article")
        self.assertTrue(payload["article"]["article_uid"].startswith("art_"))
        self.assertEqual(payload["data"]["_workspace"]["schema_version"], 2)
        status, payload = self.request("DELETE", f"/api/articles/{article_id}")
        self.assertEqual(status, 200)
        status, payload = self.request("GET", "/api/articles")
        self.assertEqual(payload["articles"], [])

    def test_vocabulary_catalog_exposes_article_words_without_saving_them(self):
        data = _study_payload()
        data["paragraphs"][0]["vocab"].extend(
            [
            {
                "term": "mitigate",
                "meaning": "缓解",
                "pos": "verb",
                "tier": "must_master",
            },
            {
                "term": "make room for",
                "meaning": "为……腾出空间",
                "pos": "phrase",
                "tier": "writing_upgrade",
            },
            ]
        )
        status, _payload = self.request(
            "POST",
            "/api/articles",
            {"data": data, "filename": "catalog-article.json"},
        )
        self.assertEqual(status, 201)

        status, catalog = self.request("GET", "/api/vocabulary/catalog")
        self.assertEqual(status, 200)
        terms = {item["term"] for item in catalog["items"]}
        self.assertIn("mitigate", terms)
        self.assertIn("make room for", terms)
        self.assertEqual(catalog["total"], len(catalog["items"]))

        status, notebook = self.request("GET", "/api/notebook/items")
        self.assertEqual(status, 200)
        self.assertEqual(notebook["items"], [])

    def test_article_identity_survives_http_rename_and_resolves_uid_alias(self):
        status, payload = self.request(
            "POST",
            "/api/articles",
            {"data": _study_payload(), "filename": "identity-before.json"},
        )
        self.assertEqual(status, 201)
        article = payload["article"]
        article_id = article["id"]
        article_uid = article["article_uid"]
        self.assertTrue(article_uid.startswith("art_"))

        status, difficulty_before = self.request(
            "GET",
            f"/api/difficulty/{article_id}",
        )
        self.assertEqual(status, 200)
        status, synced = self.request(
            "POST",
            "/api/state/sync",
            {
                "operations": [
                    {
                        "op_id": "identity-progress-before-move",
                        "type": "article_progress",
                        "payload": {
                            "article_uid": article_id,
                            "reading_percent": 47,
                            "practice_done": 1,
                            "practice_total": 1,
                            "client_revision": 0,
                            "occurred_at": "2026-12-08T09:00:00Z",
                        },
                    },
                    {
                        "op_id": "identity-attempt-before-move",
                        "type": "attempt",
                        "payload": {
                            "article_uid": article_id,
                            "exercise_id": "identity-ex-1",
                            "exercise_type": "choice",
                            "correct": False,
                            "prompt": "Identity-aware question",
                            "occurred_at": "2026-12-08T09:01:00Z",
                            "timezone": "Asia/Shanghai",
                        },
                    },
                ]
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(synced["ok"])
        status, _notebook = self.request(
            "POST",
            "/api/notebook/items",
            {
                "term": "identity context",
                "meaning": "身份上下文",
                "context": {"article_id": article_id, "paragraph": 1},
            },
        )
        self.assertEqual(status, 201)

        study_dir = Path(workbench_server.WORKSPACE_SETTINGS["library_dir"])
        original = study_dir / "identity-before.json"
        moved = study_dir / "nested" / "identity-after.json"
        moved.parent.mkdir(parents=True, exist_ok=True)
        original.rename(moved)

        status, payload = self.request("GET", "/api/articles")
        self.assertEqual(status, 200)
        current = next(item for item in payload["articles"] if item["id"] == article_id)
        self.assertEqual(current["article_uid"], article_uid)
        self.assertEqual(
            current["relative_path"],
            "data/studies/nested/identity-after.json",
        )

        for alias in (article_id, article_uid):
            status, payload = self.request("GET", f"/api/articles/{alias}")
            self.assertEqual(status, 200)
            self.assertEqual(payload["article"]["id"], article_id)
            self.assertEqual(payload["article"]["article_uid"], article_uid)

        status, state = self.request(
            "GET",
            f"/api/state/bootstrap?article_uid={article_id}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(state["progress"][article_id]["reading"], 47)
        self.assertEqual(
            state["progress"][article_id]["wrongExerciseIds"],
            ["identity-ex-1"],
        )
        status, difficulty_after = self.request(
            "GET",
            f"/api/difficulty/{article_uid}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            difficulty_after["difficulty"]["score"],
            difficulty_before["difficulty"]["score"],
        )
        status, notebook = self.request("GET", "/api/notebook/items")
        self.assertEqual(status, 200)
        self.assertTrue(
            any(
                context.get("article_id") == article_id
                for item in notebook["items"]
                for context in item.get("contexts", [])
            )
        )

        status, study_page = self.request(
            "GET",
            f"/api/articles/{article_uid}/study",
        )
        self.assertEqual(status, 200)
        stable_key = stable_study_storage_key(article_uid)
        self.assertIn(f'"storageKey":"{stable_key}"', study_page["raw"])
        self.assertIn(
            "periodical_study_v2_A_system_test_article",
            study_page["raw"],
        )

    def test_duplicate_check_returns_existing_identity_over_http(self):
        status, first = self.request(
            "POST",
            "/api/articles",
            {"data": _study_payload(), "filename": "duplicate-one.json"},
        )
        self.assertEqual(status, 201)
        status, duplicate = self.request(
            "POST",
            "/api/articles/duplicate-check",
            {"data": _study_payload()},
        )
        self.assertEqual(status, 200)
        self.assertEqual(duplicate["duplicate_count"], 1)
        self.assertEqual(
            duplicate["duplicates"][0]["article_uid"],
            first["article"]["article_uid"],
        )

    def test_data_snapshot_preview_restore_and_health_over_http(self):
        status, article = self.request(
            "POST",
            "/api/articles",
            {"data": _study_payload(), "filename": "snapshot-article.json"},
        )
        self.assertEqual(status, 201)
        status, _before = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "before snapshot", "meaning": "快照前添加"},
        )
        self.assertEqual(status, 201)
        status, created = self.request(
            "POST",
            "/api/data/snapshot",
            {"label": "http-test", "include_articles": False},
        )
        self.assertEqual(status, 201)
        snapshot_id = created["snapshot"]["id"]
        self.assertGreater(created["snapshot"]["file_count"], 0)

        status, _item = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "after snapshot", "meaning": "快照后添加"},
        )
        self.assertEqual(status, 201)
        status, snapshots = self.request("GET", "/api/data/snapshots")
        self.assertEqual(status, 200)
        self.assertTrue(
            any(item["id"] == snapshot_id for item in snapshots["snapshots"])
        )
        status, preview = self.request(
            "POST",
            "/api/data/restore/preview",
            {"snapshot_id": snapshot_id},
        )
        self.assertEqual(status, 200)
        self.assertGreaterEqual(preview["counts"]["overwrite"], 1)
        status, restored = self.request(
            "POST",
            "/api/data/restore",
            {
                "snapshot_id": snapshot_id,
                "token": preview["token"],
                "confirmation": "RESTORE",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(restored["reloaded"])
        status, notebook = self.request("GET", "/api/notebook/items")
        self.assertEqual(status, 200)
        self.assertFalse(
            any(item.get("term") == "after snapshot" for item in notebook["items"])
        )
        status, health = self.request("GET", "/api/health/data")
        self.assertEqual(status, 200)
        self.assertIn("latest_snapshot", health)
        self.assertIn("article_identity", health)

        status, disposable = self.request(
            "POST",
            "/api/data/snapshot",
            {"label": "delete-me", "include_articles": False},
        )
        self.assertEqual(status, 201)
        disposable_id = disposable["snapshot"]["id"]
        status, _refused = self.request(
            "POST",
            f"/api/data/snapshots/{disposable_id}/delete",
            {"confirmation": "no"},
        )
        self.assertEqual(status, 400)
        status, deleted = self.request(
            "POST",
            f"/api/data/snapshots/{disposable_id}/delete",
            {"confirmation": "DELETE"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])
        status, snapshots = self.request("GET", "/api/data/snapshots")
        self.assertFalse(
            any(item["id"] == disposable_id for item in snapshots["snapshots"])
        )

    def test_trash_restore_and_permanent_delete_over_http(self):
        status, payload = self.request(
            "POST",
            "/api/articles",
            {"data": _study_payload(), "filename": "trash-http.json"},
        )
        self.assertEqual(status, 201)
        article = payload["article"]
        status, deleted = self.request(
            "DELETE",
            f"/api/articles/{article['id']}",
        )
        self.assertEqual(status, 200)
        trash_id = deleted["trash_id"]
        status, trash = self.request("GET", "/api/trash")
        self.assertEqual(status, 200)
        self.assertEqual(trash["count"], 1)
        self.assertEqual(trash["items"][0]["article_uid"], article["article_uid"])

        status, restored = self.request(
            "POST",
            f"/api/trash/{trash_id}/restore",
            {},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            restored["article"]["article_uid"],
            article["article_uid"],
        )

        status, deleted = self.request(
            "DELETE",
            f"/api/articles/{article['id']}",
        )
        self.assertEqual(status, 200)
        trash_id = deleted["trash_id"]
        status, refused = self.request(
            "POST",
            f"/api/trash/{trash_id}/delete",
            {"confirmation": "no"},
        )
        self.assertEqual(status, 400)
        status, receipt = self.request(
            "POST",
            f"/api/trash/{trash_id}/delete",
            {"confirmation": "DELETE"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(receipt["deleted_permanently"])
        self.assertEqual(receipt["receipt"]["article_uid"], article["article_uid"])

    def test_corrupt_state_is_preserved_and_reported_over_http(self):
        profile_path = workbench_server.PROFILE.path
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        profile_path.write_text("{ definitely broken", encoding="utf-8")
        status, payload = self.request(
            "POST",
            "/api/rank/evidence",
            {"practice_done": 1, "practice_correct": 1},
        )
        self.assertEqual(status, 409)
        self.assertIn("禁止覆盖", payload["error"])
        self.assertEqual(profile_path.read_text(encoding="utf-8"), "{ definitely broken")
        self.assertTrue(list(profile_path.parent.glob("profile.json.corrupt-*")))
        status, health = self.request("GET", "/api/health/data")
        self.assertEqual(status, 200)
        self.assertTrue(health["read_only_files"])

    def test_invalid_json_count_over_http(self):
        study_dir = Path(workbench_server.WORKSPACE_SETTINGS["library_dir"])
        (study_dir / "broken.json").write_text("{ not valid", encoding="utf-8")
        status, payload = self.request("GET", "/api/articles")
        self.assertEqual(status, 200)
        self.assertEqual(payload["stats"]["invalid_json_count"], 1)

    def test_learning_state_sync_bootstrap_and_revision_conflict_over_http(self):
        operations = [
            {
                "op_id": "http-progress-1",
                "type": "article_progress",
                "payload": {
                    "article_uid": "art-http-state",
                    "reading_percent": 58,
                    "active_paragraph": 4,
                    "practice_done": 2,
                    "practice_total": 9,
                    "vocab_mastered": 3,
                    "client_revision": 0,
                    "occurred_at": "2026-12-08T08:00:00Z",
                    "last_studied_at": "2026-12-08T08:00:00Z",
                },
            },
            {
                "op_id": "http-attempt-1",
                "type": "attempt",
                "payload": {
                    "article_uid": "art-http-state",
                    "exercise_id": "p4-ex2",
                    "exercise_type": "choice",
                    "correct": False,
                    "prompt": "Why does the author qualify the claim?",
                    "occurred_at": "2026-12-07T16:30:00Z",
                    "timezone": "Asia/Shanghai",
                    "source": "system-test",
                },
            },
        ]
        status, payload = self.request(
            "POST",
            "/api/state/sync",
            {"operations": operations},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["accepted"], 2)

        status, duplicate = self.request(
            "POST",
            "/api/state/sync",
            {"operations": operations},
        )
        self.assertEqual(status, 200)
        self.assertTrue(all(row["duplicate"] for row in duplicate["results"]))

        status, state = self.request(
            "GET",
            "/api/state/bootstrap?article_uid=art-http-state",
        )
        self.assertEqual(status, 200)
        progress = state["progress"]["art-http-state"]
        self.assertEqual(progress["reading"], 58)
        self.assertEqual(progress["practice"], 2)
        self.assertEqual(progress["wrongExerciseIds"], ["p4-ex2"])
        self.assertEqual(state["recent_attempts"][0]["local_date"], "2026-12-08")

        status, conflict = self.request(
            "PATCH",
            "/api/state/articles/art-http-state",
            {
                "reading_percent": 90,
                "client_revision": 0,
                "occurred_at": "2026-12-08T09:00:00Z",
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["details"]["reason"], "revision_conflict")
        self.assertEqual(
            conflict["details"]["current"]["reading_percent"],
            58,
        )

        status, updated = self.request(
            "PATCH",
            "/api/state/articles/art-http-state",
            {
                "reading_percent": 76,
                "active_paragraph": 6,
                "client_revision": 1,
                "occurred_at": "2026-12-08T09:10:00Z",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["progress"]["revision"], 2)
        self.assertEqual(updated["progress"]["reading_percent"], 76)

    def test_local_migration_and_learning_stats_use_server_state_over_http(self):
        status, payload = self.request(
            "POST",
            "/api/articles",
            {"data": _study_payload(), "filename": "state-stats.json"},
        )
        self.assertEqual(status, 201)
        article_id = payload["article"]["id"]
        status, migrated = self.request(
            "POST",
            "/api/state/migrate-local",
            {
                "progress": {
                    "articles": {
                        article_id: {
                            "reading": 88,
                            "practice": 1,
                            "practiceTotal": 2,
                            "vocab": 1,
                            "lastStudiedAt": "2026-12-07T16:30:00Z",
                            "activityDates": ["2026-12-08"],
                            "practiceAttempts": [
                                {
                                    "id": "migration-ex-1",
                                    "type": "choice",
                                    "correct": False,
                                    "prompt": "Migration question",
                                    "at": "2026-12-07T16:30:00Z",
                                }
                            ],
                        }
                    },
                    "mastered_terms": [],
                },
                "timezone": "Asia/Shanghai",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(migrated["source_preserved"])

        status, stats = self.request("GET", "/api/learning-stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats["stats"]["summary"]["learned_article_count"], 1)
        self.assertEqual(stats["stats"]["summary"]["reading_average"], 88.0)
        self.assertEqual(stats["stats"]["summary"]["articles_with_wrong_answers"], 1)

    def test_malformed_workspace_does_not_500_the_library(self):
        data = _study_payload()
        data["_workspace"] = {"attempt_count": "not-a-number", "estimated_cost": "abc"}
        status, _payload = self.request(
            "POST", "/api/articles", {"data": data, "filename": "bad-workspace.json"}
        )
        self.assertEqual(status, 201)
        status, payload = self.request("GET", "/api/articles")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(payload["articles"]), 1)

    def test_notebook_and_export_over_http(self):
        status, _payload = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "spell out", "meaning": "详细说明", "context": {"article_id": "a"}},
        )
        self.assertEqual(status, 201)
        status, _payload = self.request(
            "POST", "/api/notebook/review", {"term": "spell out", "quality": 4}
        )
        self.assertEqual(status, 200)
        status, content = self.request("GET", "/api/notebook/export?format=tsv")
        self.assertEqual(status, 200)
        self.assertIn("spell out", content["raw"])

    def test_one_based_answer_index_over_http(self):
        article_text = (
            "A careful reader notices how the argument changes direction and "
            "then tracks both the claim and the pressure placed on that claim. "
            "Good reading therefore tracks the whole move rather than a single fact."
        )
        body = {
            "models": [
                {
                    "base_url": f"http://127.0.0.1:{self.stub_port}/v1",
                    "api_key": "test-key",
                    "model": "stub-model",
                    "api_mode": "chat",
                }
            ],
            "article": {
                "text": article_text,
                "title_hint": "Stub",
                "source_hint": "Stub",
            },
            "options": {
                "fallback_limit": 0,
                "max_attempts": 1,
                "exercise_count": 10,
                "analysis_depth": "standard",
            },
        }
        status, payload = self.request("POST", "/api/analyze", body)
        self.assertEqual(status, 201)
        article_id = payload["article"]["id"]
        status, payload = self.request("GET", f"/api/articles/{article_id}")
        self.assertEqual(status, 200)
        exercise = payload["data"]["paragraphs"][0]["exercises"][0]
        self.assertEqual(exercise["answer"], "A")

    def test_assessment_quick_flow_over_http(self):
        models = [
            {
                "base_url": f"http://127.0.0.1:{self.stub_port}/v1",
                "api_key": "test-key",
                "model": "exam-model",
                "api_mode": "chat",
            }
        ]
        status, payload = self.request(
            "POST",
            "/api/assessment/start",
            {"kind": "quick", "models": models},
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload.get("status"), "generating")
        exam_session_id = payload.get("session_id")
        deadline = 15
        while payload.get("status") != "running" and deadline > 0:
            import time as time_module

            time_module.sleep(0.3)
            deadline -= 1
            status, payload = self.request("GET", "/api/assessment/next")
        self.assertEqual(payload.get("status"), "running")
        self.assertIsNotNone(payload.get("current"))
        status, payload = self.request("GET", "/api/analyze-jobs")
        self.assertEqual(status, 200)
        exam_jobs = [
            job
            for job in payload.get("jobs", [])
            if job.get("id") == f"exam-{exam_session_id}"
        ]
        self.assertEqual(len(exam_jobs), 1)
        self.assertEqual(exam_jobs[0]["status"], "completed")
        status, payload = self.request("POST", "/api/assessment/answer", {"answer": "A"})
        self.assertEqual(status, 200)
        self.assertIn("last", payload)
        status, payload = self.request("GET", "/api/assessment/result")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(payload["result"]["counted"], 1)
        status, payload = self.request("GET", "/api/usage")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(payload["usage"]["today_calls"], 1)

    def test_assessment_local_bank_runs_quick_exam_without_model(self):
        question_dir = self.root / "questions"
        question_dir.mkdir(parents=True)
        (question_dir / "dictionary.json").write_text(
            json.dumps(_local_question_payload(), ensure_ascii=False),
            encoding="utf-8",
        )
        workbench_server.ASSESSMENT = AssessmentManager(
            self.root,
            usage_ledger=workbench_server.USAGE_LEDGER,
            on_generation_update=workbench_server._exam_generation_update,
        )
        status, bank = self.request("GET", "/api/assessment/bank")
        self.assertEqual(status, 200)
        self.assertTrue(bank["available"])
        self.assertGreaterEqual(bank["variant_count"], 12)

        status, payload = self.request(
            "POST",
            "/api/assessment/start",
            {"kind": "quick", "question_source": "local"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["status"], "running")
        self.assertEqual(payload["source_counts"]["local"], 12)
        self.assertEqual(payload["current"]["source"], "local")
        self.assertTrue(payload["current"]["quality_checks"]["answer_unique"])

        status, answered = self.request(
            "POST",
            "/api/assessment/answer",
            {"answer": "A"},
        )
        self.assertEqual(status, 200)
        self.assertIn("last", answered)
        self.assertTrue((question_dir / "item_stats.json").is_file())

    def test_assessment_start_reports_missing_local_bank_without_model(self):
        status, payload = self.request(
            "POST", "/api/assessment/start", {"kind": "standard"}
        )
        self.assertEqual(status, 409)
        self.assertIn("本地题库", payload["error"])

    def test_assessment_final_answer_applies_rank_and_archive_exports(self):
        models = [
            {
                "base_url": f"http://127.0.0.1:{self.stub_port}/v1",
                "api_key": "test-key",
                "model": "exam-model",
                "api_mode": "chat",
            }
        ]
        self.request("POST", "/api/assessment/abandon", {})
        self.request("POST", "/api/assessment/archive/clear", {})
        status, payload = self.request(
            "POST",
            "/api/assessment/start",
            {"kind": "quick", "models": models},
        )
        self.assertEqual(status, 201)
        session_id = payload["session_id"]
        import time as time_module

        deadline = 15
        while payload.get("status") != "running" and deadline > 0:
            time_module.sleep(0.3)
            deadline -= 1
            status, payload = self.request("GET", "/api/assessment/next")
        self.assertEqual(payload.get("status"), "running")

        final = None
        for index in range(12):
            status, final = self.request(
                "POST", "/api/assessment/answer", {"answer": "A"}
            )
            self.assertEqual(status, 200)
            if index < 11:
                status, _next = self.request("GET", "/api/assessment/next")
                self.assertEqual(status, 200)
        self.assertEqual(final.get("status"), "finished")
        self.assertIsNotNone(final.get("rank_update"))
        self.assertEqual(final["profile"]["last_exam_kind"], "quick")
        self.assertEqual(final["profile"]["history"][0]["session_id"], session_id)

        status, repeat = self.request("POST", "/api/assessment/finish", {})
        self.assertEqual(status, 200)
        self.assertTrue(repeat["rank_update"].get("already_applied"))
        session_records = [
            record
            for record in repeat["profile"]["history"]
            if record.get("session_id") == session_id
        ]
        self.assertEqual(len(session_records), 1)

        status, all_archive = self.request("GET", "/api/assessment/archive")
        self.assertEqual(status, 200)
        self.assertEqual(all_archive["total"], 12)
        target_difficulty = all_archive["items"][0]["question"]["difficulty"]
        status, archive = self.request(
            "GET",
            f"/api/assessment/archive?difficulty_min={target_difficulty}&difficulty_max={target_difficulty}",
        )
        self.assertEqual(status, 200)
        self.assertGreater(archive["total"], 0)
        for row in archive["items"]:
            self.assertEqual(row["question"]["difficulty"], target_difficulty)

        status, exported_json = self.request(
            "GET",
            f"/api/assessment/archive/export?format=json&difficulty_min={target_difficulty}&difficulty_max={target_difficulty}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(exported_json["count"], archive["total"])

        status, exported_csv = self.request(
            "GET",
            f"/api/assessment/archive/export?format=csv&difficulty_min={target_difficulty}&difficulty_max={target_difficulty}",
        )
        self.assertEqual(status, 200)
        self.assertIn("英文题干", exported_csv["raw"])

        question_id = all_archive["items"][0]["question"]["id"]
        status, deleted = self.request(
            "POST",
            "/api/assessment/archive/delete",
            {"question_ids": [question_id]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(deleted["result"]["deleted"], 1)
        status, cleared = self.request(
            "POST",
            "/api/assessment/archive/clear",
            {},
        )
        self.assertEqual(status, 200)
        self.assertGreater(cleared["result"]["deleted"], 0)
        status, empty_archive = self.request("GET", "/api/assessment/archive")
        self.assertEqual(status, 200)
        self.assertEqual(empty_archive["total"], 0)

    def test_notebook_collect_from_text_uses_dictionary(self):
        import gzip as gzip_module
        import tempfile as tempfile_module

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
            }
        ]
        with tempfile_module.TemporaryDirectory() as temporary:
            index_path = Path(temporary) / "dict.json.gz"
            with gzip_module.open(index_path, "wt", encoding="utf-8") as handle:
                handle.write(json.dumps(entries, ensure_ascii=False))
            original = workbench_server._dictionary_index_path
            workbench_server._dictionary_index_path = lambda: index_path
            try:
                status, payload = self.request(
                    "POST",
                    "/api/notebook/items/from-text",
                    {
                        "term": "postpone",
                        "context": {"article_id": "a", "paragraph": 2},
                    },
                )
            finally:
                workbench_server._dictionary_index_path = original
        self.assertEqual(status, 201)
        self.assertEqual(payload["item"]["meaning"], "推迟；延期")
        self.assertIn("postponed", payload["item"]["custom_example"])

        status, payload = self.request(
            "POST",
            "/api/notebook/items/from-text",
            {"term": "not-in-the-dictionary", "context": {}},
        )
        self.assertEqual(status, 409)

    def test_notebook_and_patterns_batch_delete(self):
        status, _payload = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "batch one"},
        )
        self.assertEqual(status, 201)
        status, _payload = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "batch two"},
        )
        self.assertEqual(status, 201)
        status, payload = self.request(
            "POST",
            "/api/notebook/items/remove-batch",
            {"terms": ["batch one", "batch two", "missing"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["removed"], 2)

        status, _payload = self.request(
            "POST",
            "/api/notebook/patterns",
            {"pattern": "Such is __X__ that __Y__"},
        )
        self.assertEqual(status, 201)
        status, payload = self.request(
            "GET", "/api/notebook/patterns"
        )
        self.assertEqual(status, 200)
        pattern_ids = [pattern["id"] for pattern in payload["patterns"]]
        status, payload = self.request(
            "POST",
            "/api/notebook/patterns/remove-batch",
            {"ids": pattern_ids},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["removed"], len(pattern_ids))

    def test_notebook_items_inherit_article_writing_and_spoken_alternatives(self):
        data = _study_payload()
        data["paragraphs"][0]["vocab"] = [
            {
                "term": "mitigate",
                "meaning": "缓解",
                "writing_alt": {
                    "expr": "temper the impact",
                    "usage": "用于正式写作。",
                    "example": "The measures tempered the impact.",
                },
                "spoken_alt": {
                    "expr": "take the edge off",
                    "usage": "用于口语表达。",
                    "example": "The aid took the edge off the rise.",
                },
            }
        ]
        saved = self.request(
            "POST",
            "/api/articles",
            {"data": data, "filename": "notebook-alternatives.json"},
        )
        self.assertEqual(saved[0], 201)
        collected = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "mitigate", "meaning": "缓解"},
        )
        self.assertEqual(collected[0], 201)
        status, payload = self.request("GET", "/api/notebook/items")
        self.assertEqual(status, 200)
        item = next(row for row in payload["items"] if row["term"] == "mitigate")
        self.assertEqual(item["writing_alt"]["expr"], "temper the impact")
        self.assertEqual(item["spoken_alt"]["expr"], "take the edge off")
        self.assertEqual(
            item["writing_alternatives"][0]["expr"],
            "temper the impact",
        )

    def test_health_config_and_dashboard_over_http(self):
        status, payload = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        status, payload = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(payload["app"], "Periodical Study Workbench")
        self.assertRegex(payload.get("code_fingerprint", ""), r"^[0-9a-f]{64}$")
        self.assertNotIn("include_legacy", payload)
        self.assertEqual(len(payload.get("scan_roots", [])), 1)
        status, _payload = self.request("GET", "/api/dashboard/overview")
        self.assertEqual(status, 200)

    def test_500_article_index_query_and_dashboard_performance(self):
        study_dir = Path(workbench_server.WORKSPACE_SETTINGS["library_dir"])
        for index in range(500):
            payload = _study_payload()
            payload["meta"]["title_en"] = f"Indexed Article {index:03d}"
            payload["meta"]["title_cn"] = f"索引文章 {index:03d}"
            payload["meta"]["source"] = f"Index Journal {index % 7} / 2026-12-08"
            payload["meta"]["category"] = f"Category {index % 9}"
            (study_dir / f"indexed-{index:03d}.json").write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )

        status, payload = self.request(
            "GET",
            "/api/articles?q=Indexed&source=Index%20Journal%203&sort=title&limit=50",
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 500)
        self.assertEqual(len(payload["articles"]), 50)
        self.assertIsNotNone(payload["next_cursor"])
        cursor = payload["next_cursor"]
        status, second_page = self.request(
            "GET",
            f"/api/articles?q=Indexed&sort=title&limit=10&cursor={cursor}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(second_page["articles"]), 10)

        status, unread = self.request(
            "GET",
            "/api/articles?status=unread&limit=20",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(unread["articles"]), 20)
        self.assertTrue(
            all(article["reading_status"] == "unread" for article in unread["articles"])
        )

        self.request("GET", "/api/articles?limit=50")
        self.request("GET", "/api/dashboard/overview")
        list_times = []
        dashboard_times = []
        for _ in range(20):
            started = time.perf_counter()
            status, _payload = self.request("GET", "/api/articles?limit=50")
            self.assertEqual(status, 200)
            list_times.append(time.perf_counter() - started)

            started = time.perf_counter()
            status, _payload = self.request("GET", "/api/dashboard/overview")
            self.assertEqual(status, 200)
            dashboard_times.append(time.perf_counter() - started)

        def p95(values):
            return sorted(values)[max(0, math.ceil(len(values) * 0.95) - 1)]

        self.assertLess(p95(list_times), 0.5)
        self.assertLess(p95(dashboard_times), 0.3)

    def test_local_request_guard_rejects_bad_host_origin_and_csrf(self):
        request = urllib.request.Request(
            self.base + "/api/health",
            headers={"Host": "attacker.example"},
        )
        with self.assertRaises(urllib.error.HTTPError) as host_error:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(host_error.exception.code, 403)

        request = urllib.request.Request(
            self.base + "/api/health",
            headers={"Origin": "https://attacker.example"},
        )
        with self.assertRaises(urllib.error.HTTPError) as origin_error:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(origin_error.exception.code, 403)

        before_calls = _StubOpenAIHandler.calls
        request = urllib.request.Request(
            self.base + "/api/test",
            data=json.dumps(
                {
                    "api": {
                        "base_url": f"http://127.0.0.1:{self.stub_port}/v1",
                        "api_key": "must-not-be-used",
                        "model": "stub-model",
                        "api_mode": "chat",
                    }
                }
            ).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as csrf_error:
            urllib.request.urlopen(request, timeout=5)
        self.assertIn(csrf_error.exception.code, {401, 403})
        self.assertEqual(_StubOpenAIHandler.calls, before_calls)

    def test_security_headers_and_request_size_limit(self):
        with urllib.request.urlopen(
            self.base + "/api/config",
            timeout=5,
        ) as response:
            csp = response.headers.get("Content-Security-Policy", "")
            self.assertIn("default-src 'self'", csp)
            self.assertEqual(
                response.headers.get("Cross-Origin-Resource-Policy"),
                "same-origin",
            )
            self.assertIn(
                "camera=()",
                response.headers.get("Permissions-Policy", ""),
            )
            self.assertIn(
                "HttpOnly",
                response.headers.get("Set-Cookie", ""),
            )

        port = int(urllib.parse.urlsplit(self.base).port)
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.putrequest(
            "POST",
            "/api/articles",
            skip_host=True,
            skip_accept_encoding=True,
        )
        connection.putheader("Host", f"127.0.0.1:{port}")
        connection.putheader("Content-Type", "application/json")
        connection.putheader(
            "Content-Length",
            str(workbench_server.MAX_REQUEST_BYTES + 1),
        )
        for key, value in self.client_headers.items():
            connection.putheader(key, value)
        connection.endheaders()
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        connection.close()
        self.assertEqual(response.status, 413)
        self.assertIn("30 MB", payload["error"])

    def test_keychain_reference_never_returns_secret_in_http_metadata(self):
        class FakeSecretStore:
            available = True
            service = "test.keychain"

            def __init__(self):
                self.secrets = {}

            def store(self, account, secret):
                self.secrets[str(account)] = str(secret)
                return {
                    "stored": True,
                    "account": str(account),
                    "service": self.service,
                }

            def get(self, account):
                return self.secrets.get(str(account), "")

            def status(self, account):
                return {
                    "available": True,
                    "stored": bool(self.secrets.get(str(account))),
                    "account": str(account),
                    "service": self.service,
                }

            def delete(self, account):
                existed = bool(self.secrets.pop(str(account), ""))
                return {
                    "deleted": existed,
                    "account": str(account),
                    "service": self.service,
                }

        fake = FakeSecretStore()
        with patch.object(workbench_server, "SECRET_STORE", fake):
            status, payload = self.request(
                "POST",
                "/api/secrets/keychain",
                {"model_id": "model-safe", "api_key": "sk-keychain-test"},
            )
            self.assertEqual(status, 201)
            self.assertNotIn("sk-keychain-test", json.dumps(payload))
            status, payload = self.request(
                "GET",
                "/api/secrets/keychain/status?model_id=model-safe",
            )
            self.assertEqual(status, 200)
            self.assertTrue(payload["stored"])
            self.assertNotIn("sk-keychain-test", json.dumps(payload))
            hydrated = workbench_server._hydrate_request_models(
                {
                    "models": [
                        {
                            "base_url": "https://example.invalid/v1",
                            "model": "safe-model",
                            "keychain_account": "model-safe",
                        }
                    ]
                }
            )
            self.assertEqual(
                hydrated["models"][0]["api_key"],
                "sk-keychain-test",
            )

    def test_today_plan_new_user_and_preference_rebuild_over_http(self):
        status, payload = self.request(
            "GET",
            "/api/plan/today?date=2026-12-09&timezone=Asia%2FShanghai",
        )
        self.assertEqual(status, 200)
        plan = payload["plan"]
        self.assertEqual(plan["task_count"], 1)
        self.assertEqual(plan["tasks"][0]["kind"], "first_article")
        session_id = plan["session_id"]

        status, repeated = self.request(
            "POST",
            "/api/plan/sessions",
            {"date": "2026-12-09", "timezone": "Asia/Shanghai"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(repeated["plan"]["session_id"], session_id)
        self.assertEqual(repeated["plan"]["task_count"], 1)

        status, updated = self.request(
            "PATCH",
            "/api/plan/preferences",
            {
                "daily_minutes": 35,
                "goal": "input",
                "rebuild_today": True,
                "date": "2026-12-09",
                "timezone": "Asia/Shanghai",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["preferences"]["daily_minutes"], 35)
        self.assertEqual(updated["preferences"]["goal"], "input")
        self.assertEqual(updated["plan"]["target_minutes"], 35)
        self.assertEqual(updated["plan"]["task_count"], 1)

    def test_today_plan_combo_completion_is_idempotent_over_http(self):
        status, article = self.request(
            "POST",
            "/api/articles",
            {"data": _study_payload(), "filename": "plan-article.json"},
        )
        self.assertEqual(status, 201)
        article_id = article["article"]["id"]
        status, _item = self.request(
            "POST",
            "/api/notebook/items",
            {"term": "plan due word", "meaning": "今日计划复习"},
        )
        self.assertEqual(status, 201)
        status, synced = self.request(
            "POST",
            "/api/state/sync",
            {
                "operations": [
                    {
                        "op_id": "plan-progress",
                        "type": "article_progress",
                        "payload": {
                            "article_uid": article_id,
                            "reading_percent": 35,
                            "practice_done": 1,
                            "practice_total": 1,
                            "client_revision": 0,
                            "occurred_at": "2026-12-09T08:00:00Z",
                        },
                    },
                    {
                        "op_id": "plan-attempt",
                        "type": "attempt",
                        "payload": {
                            "article_uid": article_id,
                            "exercise_id": "plan-ex-1",
                            "exercise_type": "choice",
                            "correct": False,
                            "prompt": "Why does the claim need qualification?",
                            "occurred_at": "2026-12-09T08:01:00Z",
                            "timezone": "Asia/Shanghai",
                        },
                    },
                ]
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(synced["ok"])

        status, payload = self.request(
            "GET",
            "/api/plan/today?date=2026-12-09&timezone=Asia%2FShanghai",
        )
        self.assertEqual(status, 200)
        plan = payload["plan"]
        kinds = {task["kind"] for task in plan["tasks"]}
        self.assertIn("vocab_review", kinds)
        self.assertTrue({"reading", "weak_practice"} & kinds)
        self.assertLessEqual(
            plan["estimated_minutes"],
            plan["target_minutes"] + 3,
        )

        status, started = self.request(
            "POST",
            f"/api/plan/sessions/{plan['session_id']}/start",
            {},
        )
        self.assertEqual(status, 200)
        self.assertEqual(started["plan"]["status"], "active")

        completed_count = 0
        completed = None
        for task in plan["tasks"]:
            status, completed = self.request(
                "POST",
                (
                    f"/api/plan/sessions/{plan['session_id']}"
                    f"/tasks/{task['id']}/complete"
                ),
                {"actual_minutes": task["estimated_minutes"]},
            )
            self.assertEqual(status, 200)
            self.assertFalse(completed["already_completed"])
            completed_count += 1
        final_plan = completed["plan"]
        self.assertEqual(final_plan["status"], "completed")
        self.assertEqual(final_plan["completed_tasks"], completed_count)
        activity = workbench_server.STATS._days["2026-12-09"]
        self.assertEqual(activity["plan_tasks_completed"], completed_count)
        self.assertLessEqual(abs(final_plan["session_deviation"]), 0.2)

        last_task = plan["tasks"][-1]
        status, repeated = self.request(
            "POST",
            (
                f"/api/plan/sessions/{plan['session_id']}"
                f"/tasks/{last_task['id']}/complete"
            ),
            {"actual_minutes": 99},
        )
        self.assertEqual(status, 200)
        self.assertTrue(repeated["already_completed"])
        self.assertEqual(
            workbench_server.STATS._days["2026-12-09"]["plan_tasks_completed"],
            completed_count,
        )


if __name__ == "__main__":
    unittest.main()
