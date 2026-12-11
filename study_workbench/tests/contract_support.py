"""Shared isolated HTTP harness for forward-looking feature contracts.

These tests deliberately start at the public HTTP boundary. That keeps pending
requirements executable when their implementation moves from one module to
another, while the ``IsolatedWorkbench`` fixture prevents tests from touching
the user's real articles or learning state.
"""

from __future__ import annotations

import gc
import json
import gzip
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import workbench.notes.annotations as annotations  # noqa: E402
import workbench.library.index as article_index  # noqa: E402
import workbench.jobs.batches as batches  # noqa: E402
import workbench.platform.data_safety as data_safety  # noqa: E402
import workbench.library.difficulty as difficulty  # noqa: E402
import workbench.library.exporter as html_export  # noqa: E402
import workbench.library.importer as import_service  # noqa: E402
import workbench.jobs.analysis as jobs  # noqa: E402
import workbench.learner.state as learning_state  # noqa: E402
import workbench.library.store as library  # noqa: E402
import workbench.notes.notebook as notebook  # noqa: E402
import workbench.core.persistence as persistence  # noqa: E402
import workbench.qa.service as qa_service  # noqa: E402
import workbench.learner.profile as profile  # noqa: E402
import workbench.search.index as search_index  # noqa: E402
import server as workbench_server  # noqa: E402
import workbench.learner.stats as stats  # noqa: E402
import workbench.learner.plan as study_plan  # noqa: E402
import workbench.learner.weekly as weekly_guidance  # noqa: E402


def frontend_source() -> str:
    paths = [APP_DIR / "web" / "index.html", APP_DIR / "web" / "app.js"]
    paths.append(APP_DIR / "web" / "styles.css")
    for folder in ("bootstrap", "core", "features", "ui"):
        paths.extend(sorted((APP_DIR / "web" / folder).glob("*.js")))
    paths.extend(sorted((APP_DIR / "web" / "styles").glob("*.css")))
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def study_payload(title: str = "Contract article") -> dict:
    """Return a valid article with stable text for annotation and search tests."""

    return {
        "meta": {
            "title_en": title,
            "title_cn": "契约测试文章",
            "source": "Contract Journal / 2026-12-08",
            "difficulty": "外刊进阶 / C1",
            "category": "Testing / Contracts",
            "background": "用于验证后续需求的最小文章。",
            "reading_question": "作者如何区分政策目标与实际效果？",
            "argument_map": [
                {
                    "label": "论点",
                    "text": "The policy was designed to mitigate a visible risk.",
                }
            ],
        },
        "paragraphs": [
            {
                "index": 1,
                "topic": "政策目标",
                "reading_note": "注意目标与结果之间的转折。",
                "en": (
                    "The policy was designed to mitigate a visible risk. "
                    "A careful reader notices how the argument changes direction."
                ),
                "cn": "这项政策旨在缓解一种明显的风险。细心的读者会注意到论证如何改变方向。",
                "vocab": [
                    {
                        "term": "mitigate",
                        "meaning": "缓解",
                        "pos": "v.",
                    }
                ],
                "short_sentences": [
                    {
                        "pattern": "was designed to __X__",
                        "meaning": "旨在做某事",
                    }
                ],
                "grammar": [],
                "exercises": [
                    {
                        "type": "choice",
                        "prompt_cn": "政策的初始目标是什么？",
                        "prompt_en": "What was the policy designed to do?",
                        "options": ["mitigate risk", "increase risk", "hide risk"],
                        "answer_index": 1,
                        "explanation": "首句明确说明 policy was designed to mitigate a risk。",
                    }
                ],
                "c2e_practice": [],
            }
        ],
        "exercises": [],
        "vocab_summary": {"notes": "", "extra_items": []},
    }


@dataclass(frozen=True)
class HttpResult:
    status: int
    payload: Any
    headers: dict[str, str]
    content_type: str
    raw: bytes

    @property
    def text(self) -> str:
        return self.raw.decode("utf-8", errors="replace")


class IsolatedWorkbench:
    """Run the real workbench handler against a disposable workspace."""

    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.study_dir = self.root / "data" / "studies"
        self.study_dir.mkdir(parents=True)
        self._originals: dict[str, Any] = {}
        self.httpd: workbench_server.WorkbenchServer | None = None
        self.thread: threading.Thread | None = None
        self.base = ""
        self.client_headers: dict[str, str] = {}
        self.article_id = ""
        self.article_uid = ""

    def __enter__(self) -> "IsolatedWorkbench":
        names = (
            "LIBRARY",
            "WORKSPACE_SETTINGS",
            "USAGE_LEDGER",
            "JOBS",
            "BATCHES",
            "PROFILE",
            "DIFFICULTY",
            "ARTICLE_INDEX",
            "SEARCH_INDEX",
            "NOTEBOOK",
            "ANNOTATIONS",
            "STATS",
            "LEARNING_STATE",
            "DATA_SAFETY",
            "IMPORT_SERVICE",
            "DICTIONARY_REGISTRY",
            "HTML_EXPORT",
            "PLAN",
            "WEEKLY",
            "QA",
        )
        self._originals = {
            name: getattr(workbench_server, name)
            for name in names
        }

        usage = persistence.UsageLedger(self.root / "usage" / "ledger.json")
        job_manager = jobs.AnalysisJobManager(
            keep_finished=5,
            persist_path=self.root / "jobs" / "jobs.json",
            usage_ledger=usage,
        )
        workbench_server.LIBRARY = library.StudyLibrary(
            self.root,
            self.study_dir,
            [self.study_dir],
        )
        workbench_server.WORKSPACE_SETTINGS = {
            "library_dir": str(self.study_dir),
        }
        workbench_server.USAGE_LEDGER = usage
        workbench_server.JOBS = job_manager
        workbench_server.BATCHES = batches.BatchManager(
            job_manager,
            self.root / "batches",
        )
        workbench_server.PROFILE = profile.LearnerProfile(self.root)
        workbench_server.DIFFICULTY = difficulty.DifficultyIndex(self.root)
        workbench_server.ARTICLE_INDEX = article_index.ArticleIndex(self.root)
        workbench_server.SEARCH_INDEX = search_index.SearchIndex(self.root)
        workbench_server.NOTEBOOK = notebook.Notebook(self.root)
        workbench_server.ANNOTATIONS = annotations.AnnotationManager(self.root)
        workbench_server.STATS = stats.StatsAggregator(self.root)
        workbench_server.LEARNING_STATE = learning_state.LearningStateStore(self.root)
        workbench_server.DATA_SAFETY = data_safety.DataSafetyManager(
            self.root,
            data_root=self.root,
        )
        workbench_server.IMPORT_SERVICE = import_service.ImportService(self.root)
        builtin_gz = self.root / "data" / "dictionary-cache" / "contract-builtin.json.gz"
        builtin_gz.parent.mkdir(parents=True, exist_ok=True)
        builtin_entries = [
            {
                "w": word,
                "s": "",
                "d": [
                    {
                        "p": "noun",
                        "c": "契约词条",
                        "e": f"A contract entry for {word}.",
                    }
                ],
            }
            for word in (
                "mitigate",
                "policy",
                "risk",
                "notwithstanding",
                "ubiquitous",
                "incentive",
                "however",
                "evidence",
                "argument",
                "context",
                "public",
            )
        ]
        with gzip.open(builtin_gz, "wb") as handle:
            handle.write(
                json.dumps(builtin_entries, ensure_ascii=False).encode("utf-8")
            )
        workbench_server.DICTIONARY_REGISTRY = html_export.DictionaryRegistry(
            self.root,
            builtin_script=builtin_gz.with_suffix(".js"),
            builtin_index=builtin_gz,
        )
        workbench_server.HTML_EXPORT = html_export.HtmlExportService(
            self.root,
            workbench_server.DICTIONARY_REGISTRY,
            skill_dir=workbench_server.RENDERER.skill_dir,
        )
        workbench_server.PLAN = study_plan.TodayPlanManager(self.root)
        workbench_server.WEEKLY = weekly_guidance.WeeklyGuidance(self.root)
        workbench_server.QA = qa_service.QAService(
            self.root,
            usage_ledger=usage,
        )

        entry = workbench_server.LIBRARY.save(
            study_payload(),
            filename_hint="contract-article.json",
        )
        self.article_id = str(entry["id"])
        self.article_uid = str(entry["article_uid"])

        self.httpd = workbench_server.WorkbenchServer(
            ("127.0.0.1", 0),
            workbench_server.WorkbenchHandler,
        )
        port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            daemon=True,
        )
        self.thread.start()

        with urllib.request.urlopen(
            self.base + "/api/health",
            timeout=5,
        ) as response:
            cookie = response.headers.get("Set-Cookie", "").split(";", 1)[0]
        self.client_headers = {
            "Cookie": cookie,
            "X-Workbench-Client": "periodical-workbench-web",
        }
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        for name, value in self._originals.items():
            setattr(workbench_server, name, value)
        # SQLite connections are closed by CPython's cycle collector, which
        # may not have run by the time TemporaryDirectory tries to delete the
        # WAL sidecars on Windows.
        gc.collect()
        self.temporary.cleanup()

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> HttpResult:
        data = (
            json.dumps(body, ensure_ascii=False).encode("utf-8")
            if body is not None
            else None
        )
        request_headers = dict(self.client_headers)
        if data is not None:
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers=request_headers,
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                status = response.status
                raw = response.read()
                response_headers = dict(response.headers.items())
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            status = error.code
            raw = error.read()
            response_headers = dict(error.headers.items())
            content_type = error.headers.get("Content-Type", "")

        payload: Any = None
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
        return HttpResult(
            status=status,
            payload=payload,
            headers=response_headers,
            content_type=content_type,
            raw=raw,
        )


class PendingRequirementTestCase(unittest.TestCase):
    """Base class that gives each test method a fresh isolated service."""

    workbench: IsolatedWorkbench

    def setUp(self) -> None:
        self.workbench = IsolatedWorkbench().__enter__()

    def tearDown(self) -> None:
        self.workbench.__exit__(None, None, None)

    @staticmethod
    def assert_status(result: HttpResult, expected: int | tuple[int, ...]) -> None:
        allowed = expected if isinstance(expected, tuple) else (expected,)
        if result.status not in allowed:
            raise AssertionError(
                f"expected HTTP {allowed}, got {result.status}: {result.text[:500]}"
            )

    @staticmethod
    def assert_keys(payload: Any, *keys: str) -> None:
        if not isinstance(payload, dict):
            raise AssertionError(f"expected JSON object, got {type(payload).__name__}")
        missing = [key for key in keys if key not in payload]
        if missing:
            raise AssertionError(f"missing response keys: {missing}")
