#!/usr/bin/env python3
"""Local web server for the Periodical multi-study workbench."""

from __future__ import annotations

import argparse
import csv
import errno
import hashlib
import html
import importlib.util
import io
import json
import mimetypes
import os
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from batches import BatchManager
from article_index import ArticleIndex
from assessment import AssessmentError, AssessmentManager, TEST_LENGTHS
from annotations import AnnotationError, AnnotationManager
from common import utc_date
from data_safety import DataSafetyError, DataSafetyManager
from dictionary_lookup import find_headword
from difficulty import DifficultyIndex
from notebook import Notebook, NotebookError
from library import (
    LibraryError,
    StudyLibrary,
    legacy_study_storage_key,
    stable_study_storage_key,
)
from jobs import AnalysisJobManager
from learning_state import LearningStateError, LearningStateStore
from llm import (
    ModelError,
    analyze_article,
    assign_exercise_paragraphs,
    estimate_article_request,
    normalize_model_chain,
    test_model,
)
from import_service import ImportService, ImportServiceError
from html_export import DictionaryRegistry, HtmlExportError, HtmlExportService
from persistence import StateStorageError, UsageLedger
from prompts import PROMPT_VERSION
from qa_service import QAService, QAServiceError
from rank import LearnerProfile, RankError
from ranks import RANK_LADDER
from search_index import SearchIndex, SearchIndexError
from security import (
    KeychainSecretStore,
    LocalRequestGuard,
    SecretStoreError,
    SecurityError,
    hydrate_model_secrets,
)
from stats import StatsAggregator
from study_plan import StudyPlanError, TodayPlanManager, build_plan_tasks
from weekly_guidance import WeeklyGuidance, WeeklyGuidanceError


APP_DIR = Path(__file__).resolve().parent
WORKSPACE_ROOT = APP_DIR.parent
WEB_ROOT = APP_DIR / "web"
STUDY_DIR = WORKSPACE_ROOT / "data" / "studies"
LEGACY_ARTICLES_DIR = WORKSPACE_ROOT / "2026_articles"
WORKSPACE_SETTINGS_FILE = WORKSPACE_ROOT / "data" / "workspace.json"
DATA_ROOT = WORKSPACE_ROOT / "data"


def _code_fingerprint() -> str:
    digest = hashlib.sha256()
    for path in sorted(APP_DIR.glob("*.py")):
        try:
            digest.update(path.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()


SERVER_CODE_FINGERPRINT = _code_fingerprint()
MAX_REQUEST_BYTES = 30 * 1024 * 1024
_LIBRARY_LOCK = threading.RLock()
_BUDGET_LOCK = threading.RLock()
_EXAM_APPLY_LOCK = threading.RLock()
REQUEST_GUARD = LocalRequestGuard()
SECRET_STORE = KeychainSecretStore()


def _locate_skill_dir() -> Path | None:
    candidates = []
    if os.environ.get("ENGLISH_STUDY_SKILL_DIR"):
        candidates.append(Path(os.environ["ENGLISH_STUDY_SKILL_DIR"]).expanduser())
    candidates.extend(
        [
            Path.home() / ".codex" / "skills" / "english-periodical-study",
            Path.home() / ".Codex" / "skills" / "english-periodical-study",
            APP_DIR / "skill" / "english-periodical-study",
        ]
    )
    for candidate in candidates:
        if (candidate / "scripts" / "generate_html.py").exists() and (candidate / "assets" / "study.js").exists():
            return candidate.resolve()
    return None


class SkillRenderer:
    """Reuse the installed periodical-study HTML renderer without writing HTML files."""

    def __init__(self) -> None:
        self.skill_dir = _locate_skill_dir()
        self._module: Any = None
        self._lock = threading.Lock()
        self.error = ""
        if not self.skill_dir:
            self.error = "未找到 english-periodical-study skill。"

    @property
    def dictionary_script(self) -> Path | None:
        if not self.skill_dir:
            return None
        candidates = [
            self.skill_dir / "dict" / "柯林斯高阶英汉词典.mdx.browser-index.js",
            self.skill_dir / "dict" / "collins.sqlite.browser-index.js",
        ]
        return next((path for path in candidates if path.exists()), None)

    def _load_module(self):
        if self._module is not None:
            return self._module
        if not self.skill_dir:
            raise RuntimeError(self.error)
        with self._lock:
            if self._module is not None:
                return self._module
            scripts_dir = str(self.skill_dir / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            source = self.skill_dir / "scripts" / "generate_html.py"
            spec = importlib.util.spec_from_file_location("periodical_generate_html", source)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"无法载入精读渲染器：{source}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            self._module = module
            return module

    def render(self, data: dict) -> str:
        module = self._load_module()
        dictionary = self.dictionary_script
        if dictionary:
            return module.build_html(
                data,
                dictionary_mode="external",
                dictionary_source_path=str(dictionary),
                dictionary_source_url="/api/dictionary.js",
            )
        return module.build_html(data, dictionary_mode="none")


def _library_scan_roots(library_dir: Path, include_legacy: bool) -> list[Path]:
    roots = [library_dir]
    if include_legacy and LEGACY_ARTICLES_DIR.exists() and LEGACY_ARTICLES_DIR not in roots:
        roots.append(LEGACY_ARTICLES_DIR)
    return roots


def _make_library(library_dir: Path, include_legacy: bool) -> StudyLibrary:
    return StudyLibrary(
        WORKSPACE_ROOT,
        library_dir,
        _library_scan_roots(library_dir, include_legacy),
    )


def _load_workspace_settings() -> dict:
    default = {
        "library_dir": str(STUDY_DIR),
        "include_legacy": True,
    }
    try:
        stored = json.loads(WORKSPACE_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return default
    if not isinstance(stored, dict):
        return default
    raw_path = str(stored.get("library_dir") or "").strip()
    if raw_path:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = WORKSPACE_ROOT / path
        path = path.resolve()
        if path.is_dir() and path != Path("/"):
            default["library_dir"] = str(path)
    default["include_legacy"] = bool(stored.get("include_legacy", True))
    return default


def _normalize_library_dir(raw_path: Any) -> Path:
    value = str(raw_path or "").strip()
    if not value:
        raise LibraryError("请填写文章库文件夹路径。", 400)
    path = Path(os.path.expandvars(value)).expanduser()
    if not path.is_absolute():
        raise LibraryError("文章库路径必须是绝对路径，或使用“选择文件夹”。", 400)
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise LibraryError("文章库文件夹不存在，请重新选择。", 400) from exc
    if not path.is_dir():
        raise LibraryError("文章库路径必须指向一个文件夹。", 400)
    if path == Path("/"):
        raise LibraryError("不能把整个磁盘根目录作为文章库。", 400)
    if not os.access(path, os.R_OK | os.X_OK):
        raise LibraryError("没有权限读取这个文章库文件夹。", 403)
    return path


_INITIAL_WORKSPACE_SETTINGS = _load_workspace_settings()
LIBRARY = _make_library(
    Path(_INITIAL_WORKSPACE_SETTINGS["library_dir"]),
    bool(_INITIAL_WORKSPACE_SETTINGS["include_legacy"]),
)
WORKSPACE_SETTINGS = _INITIAL_WORKSPACE_SETTINGS
RENDERER = SkillRenderer()


def _desktop_notification(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    script = (
        "on run argv\n"
        "display notification (item 2 of argv) with title (item 1 of argv)\n"
        "end run"
    )
    subprocess.run(
        ["osascript", "-e", script, title, message],
        check=False,
        capture_output=True,
        timeout=4,
    )


def _dictionary_index_path() -> Path | None:
    script = RENDERER.dictionary_script
    if not script:
        return None
    gz_candidate = Path(str(script)).with_suffix(".json.gz")
    return gz_candidate.resolve() if gz_candidate.is_file() else None


USAGE_LEDGER = UsageLedger(DATA_ROOT / "usage" / "ledger.json")
JOBS = AnalysisJobManager(
    notify_callback=_desktop_notification,
    persist_path=DATA_ROOT / "jobs" / "jobs.json",
    usage_ledger=USAGE_LEDGER,
)
BATCHES = BatchManager(JOBS, DATA_ROOT / "batches")


def _exam_generation_update(session: dict) -> None:
    """Mirror exam question generation into the shared job center."""
    job_id = f"exam-{session.get('session_id')}"
    generation = (
        session.get("generation")
        if isinstance(session.get("generation"), dict)
        else {}
    )
    status_map = {
        "generating": "running",
        "running": "completed",
        "finished": "completed",
        "failed": "failed",
        "abandoned": "canceled",
    }
    job_status = status_map.get(session.get("status"), "running")
    JOBS.update_external(
        job_id,
        status=job_status,
        stage=generation.get("stage") or str(session.get("status") or ""),
        progress=int(generation.get("progress") or 0),
        usage=generation.get("usage") or {},
        calls=int(generation.get("calls") or 0),
        estimated_cost=float(generation.get("estimated_cost") or 0),
        currency=generation.get("currency") or "USD",
        error=generation.get("error") or "",
        completed_at=session.get("completed_at") or "",
    )


def _track_exam_job(session: dict, kind: str) -> None:
    """Register an exam question-generation session in the job center."""
    if session.get("status") != "generating":
        return
    generation = session.get("generation") or {}
    JOBS.track(
        {
            "id": f"exam-{session['session_id']}",
            "batch_id": "",
            "status": "running",
            "stage": "正在生成题目",
            "progress": 1,
            "title_hint": f"能力测试出题（{kind}）",
            "analysis_depth": "standard",
            "model": generation.get("model") or "",
            "model_chain": [],
            "model_attempts": [],
            "attempt_count": 0,
            "usage": generation.get("usage") or {},
            "calls": 0,
            "estimated_cost": 0.0,
            "currency": generation.get("currency") or "USD",
            "created_at": session.get("started_at") or "",
            "started_at": session.get("started_at") or "",
            "completed_at": "",
            "error": "",
            "details": "",
            "warnings": [],
            "article": None,
        }
    )


ASSESSMENT = AssessmentManager(
    DATA_ROOT,
    usage_ledger=USAGE_LEDGER,
    on_generation_update=_exam_generation_update,
)
PROFILE = LearnerProfile(DATA_ROOT)
DIFFICULTY = DifficultyIndex(DATA_ROOT)
ARTICLE_INDEX = ArticleIndex(DATA_ROOT)
SEARCH_INDEX = SearchIndex(DATA_ROOT)
NOTEBOOK = Notebook(DATA_ROOT)
ANNOTATIONS = AnnotationManager(DATA_ROOT)
STATS = StatsAggregator(DATA_ROOT)
LEARNING_STATE = LearningStateStore(DATA_ROOT)
DATA_SAFETY = DataSafetyManager(WORKSPACE_ROOT)
IMPORT_SERVICE = ImportService(DATA_ROOT)
DICTIONARY_REGISTRY = DictionaryRegistry(
    DATA_ROOT,
    builtin_script=RENDERER.dictionary_script,
    builtin_index=_dictionary_index_path(),
)
HTML_EXPORT = HtmlExportService(
    DATA_ROOT,
    DICTIONARY_REGISTRY,
    skill_dir=RENDERER.skill_dir,
)
PLAN = TodayPlanManager(DATA_ROOT)
WEEKLY = WeeklyGuidance(DATA_ROOT)
QA = QAService(
    DATA_ROOT,
    usage_ledger=USAGE_LEDGER,
)


def _get_library() -> tuple[StudyLibrary, dict]:
    with _LIBRARY_LOCK:
        return LIBRARY, dict(WORKSPACE_SETTINGS)


def _synced_article_records(
    library: StudyLibrary,
    *,
    force: bool = False,
) -> list[dict]:
    """Refresh changed files once, then serve all reads from ArticleIndex."""
    library.refresh(force=force)
    records = ARTICLE_INDEX.sync(library.list_entries())
    DIFFICULTY.sync_cached(records)
    DIFFICULTY.prune(
        {
            str(record.get("id") or "")
            for record in records
            if record.get("id")
        }
    )
    return records


def _sync_search_index(library: StudyLibrary, *, force: bool = False) -> dict:
    records = _synced_article_records(library)
    progress = LEARNING_STATE.bootstrap(recent_limit=1)["progress"]
    return SEARCH_INDEX.sync(
        records,
        lambda entry: library.read(str(entry.get("id") or entry.get("article_uid")))[0],
        progress=progress,
        notebook_items=NOTEBOOK.items(),
        patterns=NOTEBOOK.patterns(),
        annotations=ANNOTATIONS.all(),
        assessment_mistakes=ASSESSMENT.mistakes(),
        wrong_attempts=LEARNING_STATE.wrong_attempts(),
        force=force,
    )


def _reload_persistent_state_services() -> None:
    """Rebind state services after restoring files from a snapshot."""
    global USAGE_LEDGER, ASSESSMENT, PROFILE, DIFFICULTY, ARTICLE_INDEX, SEARCH_INDEX
    global NOTEBOOK, ANNOTATIONS, STATS
    global LEARNING_STATE, PLAN, QA, IMPORT_SERVICE, WEEKLY
    global DICTIONARY_REGISTRY, HTML_EXPORT
    data_root = DATA_SAFETY.data_root
    USAGE_LEDGER = UsageLedger(data_root / "usage" / "ledger.json")
    JOBS._usage_ledger = USAGE_LEDGER
    ASSESSMENT = AssessmentManager(
        data_root,
        usage_ledger=USAGE_LEDGER,
        on_generation_update=_exam_generation_update,
    )
    PROFILE = LearnerProfile(data_root)
    DIFFICULTY = DifficultyIndex(data_root)
    ARTICLE_INDEX = ArticleIndex(data_root)
    SEARCH_INDEX = SearchIndex(data_root)
    NOTEBOOK = Notebook(data_root)
    ANNOTATIONS = AnnotationManager(data_root)
    STATS = StatsAggregator(data_root)
    LEARNING_STATE = LearningStateStore(data_root)
    PLAN = TodayPlanManager(data_root)
    IMPORT_SERVICE = ImportService(data_root)
    DICTIONARY_REGISTRY = DictionaryRegistry(
        data_root,
        builtin_script=RENDERER.dictionary_script,
        builtin_index=_dictionary_index_path(),
    )
    HTML_EXPORT = HtmlExportService(
        data_root,
        DICTIONARY_REGISTRY,
        skill_dir=RENDERER.skill_dir,
    )
    WEEKLY = WeeklyGuidance(data_root)
    QA = QAService(
        data_root,
        usage_ledger=USAGE_LEDGER,
    )


def _configure_library(raw_path: Any, include_legacy: bool) -> tuple[StudyLibrary, dict]:
    global LIBRARY, WORKSPACE_SETTINGS
    path = _normalize_library_dir(raw_path)
    with _LIBRARY_LOCK:
        candidate = _make_library(path, include_legacy)
        candidate.refresh(force=True)
        settings = {
            "library_dir": str(path),
            "include_legacy": bool(include_legacy),
        }
        WORKSPACE_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = WORKSPACE_SETTINGS_FILE.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, WORKSPACE_SETTINGS_FILE)
        LIBRARY = candidate
        WORKSPACE_SETTINGS = settings
    return candidate, settings


def _submission_chain(
    body: dict,
    options: dict,
) -> tuple[list[dict], dict]:
    raw_chain = body.get("models")
    if raw_chain is None:
        raw_chain = body.get("model_chain")
    if raw_chain is None:
        raw_chain = body.get("api")
    fallback_limit = options.get("fallback_limit", body.get("fallback_limit", 2))
    max_attempts = options.get("max_attempts", body.get("max_attempts", 3))
    chain = normalize_model_chain(
        raw_chain,
        fallback_limit=int(fallback_limit or 0),
        max_attempts=int(max_attempts or 1),
    )
    article = body.get("article") if isinstance(body.get("article"), dict) else {}
    analysis_depth = str(options.get("analysis_depth") or "standard")
    try:
        exercise_count = (
            int(options["exercise_count"])
            if options.get("exercise_count") is not None and str(options.get("exercise_count")) != ""
            else None
        )
    except (TypeError, ValueError):
        exercise_count = None
    estimate = estimate_article_request(
        str(article.get("text") or ""),
        chain,
        title_hint=str(article.get("title_hint") or ""),
        source_hint=str(article.get("source_hint") or ""),
        focus=str(options.get("focus") or ""),
        exercise_count=exercise_count,
        analysis_depth=analysis_depth,
        learner_description=str(options.get("learner_description") or ""),
        fallback_limit=int(fallback_limit or 0),
        max_attempts=int(max_attempts or 1),
    )
    return chain, estimate


def _hydrate_request_models(body: dict) -> dict:
    """Resolve Keychain references only in model-chain fields."""
    hydrated = dict(body)
    for key in ("api", "models", "model_chain"):
        if hydrated.get(key) is not None:
            hydrated[key] = hydrate_model_secrets(hydrated[key], SECRET_STORE)
    rows = hydrated.get("articles")
    if isinstance(rows, list):
        safe_rows = []
        for row in rows:
            if isinstance(row, dict) and row.get("api") is not None:
                safe_row = dict(row)
                safe_row["api"] = hydrate_model_secrets(row["api"], SECRET_STORE)
                safe_rows.append(safe_row)
            else:
                safe_rows.append(row)
        hydrated["articles"] = safe_rows
    return hydrated


def _enforce_budget(chain: list[dict], estimate: dict, options: dict, body: dict) -> None:
    if not chain:
        return
    confirmed = options.get("budget_confirmed", body.get("budget_confirmed")) is True
    violations = []
    currencies: dict[str, dict] = {}
    for currency, currency_estimate in (estimate.get("currencies") or {}).items():
        normalized_currency = str(currency or "USD").upper()
        worst_cost = float((currency_estimate or {}).get("maximum") or 0)
        configs = [
            config
            for config in chain
            if str(config.get("currency") or "USD").upper() == normalized_currency
        ]
        task_budgets = [
            float(config.get("task_budget") or options.get("task_budget") or 0)
            for config in configs
            if float(config.get("task_budget") or options.get("task_budget") or 0) > 0
        ]
        daily_budgets = [
            float(config.get("daily_budget") or options.get("daily_budget") or 0)
            for config in configs
            if float(config.get("daily_budget") or options.get("daily_budget") or 0) > 0
        ]
        task_budget = min(task_budgets) if task_budgets else 0
        daily_budget = min(daily_budgets) if daily_budgets else 0
        spent_today = USAGE_LEDGER.today_total(normalized_currency)
        currency_violations = []
        if task_budget > 0 and worst_cost > task_budget:
            currency_violations.append(
                {
                    "type": "task_budget",
                    "currency": normalized_currency,
                    "budget": task_budget,
                    "estimated_worst_case": worst_cost,
                }
            )
        if daily_budget > 0 and spent_today + worst_cost > daily_budget:
            currency_violations.append(
                {
                    "type": "daily_budget",
                    "currency": normalized_currency,
                    "budget": daily_budget,
                    "spent_today": spent_today,
                    "estimated_worst_case": worst_cost,
                }
            )
        if currency_violations:
            currencies[normalized_currency] = {
                "estimated_worst_case": round(worst_cost, 8),
                "spent_today": spent_today,
                "violations": currency_violations,
            }
            violations.extend(currency_violations)
    if violations and not confirmed:
        raise ModelError(
            "预计最坏费用超过预算限制，需要二次确认后才能提交。",
            409,
            json.dumps(
                {
                    "code": "budget_confirmation_required",
                    "currency": (
                        next(iter(currencies))
                        if len(currencies) == 1
                        else ""
                    ),
                    "currencies": currencies,
                    "violations": violations,
                    "estimate": estimate,
                },
                ensure_ascii=False,
            ),
            kind="budget",
        )


def _batch_budget_violations(
    estimated_rows: list[dict],
    estimate_chains: list[list[dict]],
    options: dict,
) -> tuple[dict[str, dict], list[dict]]:
    """Aggregate a batch by currency without implicit exchange rates."""
    batch_by_currency: dict[str, float] = {}
    budget_by_currency: dict[str, float] = {}
    for estimate, chain_rows in zip(estimated_rows, estimate_chains):
        for currency, values in (estimate.get("currencies") or {}).items():
            normalized_currency = str(currency or "USD").upper()
            batch_by_currency[normalized_currency] = round(
                batch_by_currency.get(normalized_currency, 0.0)
                + float((values or {}).get("maximum") or 0),
                8,
            )
        for config in chain_rows:
            normalized_currency = str(
                config.get("currency") or "USD"
            ).upper()
            configured_budget = float(
                config.get("daily_budget")
                or options.get("daily_budget")
                or 0
            )
            if configured_budget > 0:
                budget_by_currency[normalized_currency] = min(
                    budget_by_currency.get(
                        normalized_currency,
                        configured_budget,
                    ),
                    configured_budget,
                )
    violations = []
    currencies = {}
    for currency, batch_worst in batch_by_currency.items():
        daily_budget = budget_by_currency.get(currency, 0)
        spent_today = USAGE_LEDGER.today_total(currency)
        if daily_budget > 0 and spent_today + batch_worst > daily_budget:
            violation = {
                "type": "daily_budget",
                "currency": currency,
                "budget": daily_budget,
                "spent_today": spent_today,
                "estimated_worst_case": batch_worst,
            }
            violations.append(violation)
            currencies[currency] = {
                "estimated_worst_case": batch_worst,
                "spent_today": spent_today,
                "violations": [violation],
            }
    return currencies, violations


def _choose_directory() -> str | None:
    if sys.platform != "darwin":
        raise LibraryError("当前系统不支持原生文件夹选择，请直接填写绝对路径。", 400)
    try:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                'POSIX path of (choose folder with prompt "选择外刊精读文章库")',
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LibraryError(f"无法打开文件夹选择器：{exc}", 500) from exc
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def _choose_file() -> str | None:
    if sys.platform != "darwin":
        raise LibraryError("当前系统不支持原生文件选择。", 400)
    try:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                'POSIX path of (choose file with prompt "选择本地词典文件")',
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LibraryError(f"无法打开文件选择器：{exc}", 500) from exc
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _query_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _live_dictionary_search_result(term: str) -> dict | None:
    query = str(term or "").strip()
    if not query or len(query) > 80 or not query.replace(" ", "").isalpha():
        return None
    index_path = _dictionary_index_path()
    if not index_path:
        return None
    headword = find_headword(index_path, query)
    if not isinstance(headword, dict):
        return None
    canonical = str(headword.get("term") or query).strip()
    meaning = str(headword.get("meaning") or "").strip()
    if not canonical or not meaning:
        return None
    detail = " · ".join(
        value
        for value in (
            meaning,
            str(headword.get("pos") or "").strip(),
            str(headword.get("example_en") or "").strip(),
        )
        if value
    )
    return {
        "id": f"dictionary-live:{canonical.casefold()}",
        "kind": "vocabulary",
        "kind_label": "词汇",
        "title": canonical,
        "snippet": detail,
        "article_uid": "",
        "article_title": "",
        "source": "本地柯林斯词典",
        "year": "",
        "reading_status": "all",
        "paragraph_index": 0,
        "target_id": canonical,
        "route": "#/notebook",
        "match_rank": 3,
    }


def _article_exam_questions(data: dict, article_id: str, title: str) -> list[dict]:
    """Convert an article's auto-scorable exercises into exam questions."""
    questions: list[dict] = []

    def convert(exercise: dict) -> dict | None:
        if not isinstance(exercise, dict):
            return None
        qtype = str(exercise.get("type") or "")
        options = exercise.get("options") if isinstance(exercise.get("options"), list) else []
        answer = str(exercise.get("answer") or "").upper()
        if qtype not in {"choice", "cloze"} or len(options) not in {3, 4}:
            return None
        if answer not in {"A", "B", "C", "D"}:
            return None
        return {
            "id": f"q_art_{article_id}_{len(questions) + 1}",
            "type": qtype,
            "prompt_cn": str(exercise.get("prompt_cn") or ""),
            "prompt_en": str(exercise.get("prompt_en") or ""),
            "options": [
                {"id": "ABCD"[index], "text": str(option), "correct": "ABCD"[index] == answer}
                for index, option in enumerate(options)
            ],
            "answer": answer,
            "explanation": str(exercise.get("explanation") or ""),
            "skills": ["article", qtype],
            "judge": "auto",
            "source": "article",
            "source_article_id": article_id,
        }

    for paragraph in data.get("paragraphs") if isinstance(data.get("paragraphs"), list) else []:
        if not isinstance(paragraph, dict):
            continue
        for exercise in paragraph.get("exercises") or []:
            item = convert(exercise)
            if item:
                questions.append(item)
    for exercise in data.get("exercises") or []:
        item = convert(exercise)
        if item:
            questions.append(item)
    return questions


def _inject_notebook_collector(study_html: str, data: dict, article_id: str) -> str:
    """Add a collect-to-notebook button on every vocabulary card."""
    items = []
    patterns = []
    for paragraph in data.get("paragraphs") if isinstance(data.get("paragraphs"), list) else []:
        if not isinstance(paragraph, dict):
            continue
        for item in paragraph.get("vocab") or []:
            if not isinstance(item, dict) or not str(item.get("term") or "").strip():
                continue
            items.append(
                {
                    "term": str(item.get("term") or "").strip(),
                    "meaning": str(item.get("meaning") or "").strip(),
                    "pos": str(item.get("pos") or "").strip(),
                    "phonetic": str(item.get("phonetic") or "").strip(),
                    "tier": str(item.get("tier") or "must_master"),
                }
            )
        for item in paragraph.get("grammar") or []:
            if not isinstance(item, dict):
                continue
            pattern = str(item.get("point") or item.get("pattern") or "").strip()
            if not pattern:
                continue
            patterns.append(
                {
                    "pattern": pattern,
                    "quote": str(item.get("quote") or "").strip(),
                    "explanation": str(item.get("explanation") or "").strip(),
                }
            )
    if not items and not patterns:
        return study_html
    payload = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    patterns_payload = json.dumps(patterns, ensure_ascii=False).replace("</", "<\\/")
    script = f"""
<script>
(function () {{
  var items = {payload};
  var patterns = {patterns_payload};
  var attach = function () {{
    document.querySelectorAll('.reading-card, .analysis-card').forEach(function (card) {{
      card.setAttribute('aria-keyshortcuts', 'Alt+Shift+K');
      card.setAttribute('aria-description', '选中英文后按 Alt+Shift+K 打开收藏菜单。');
    }});
    document.querySelectorAll('.analysis-card[data-kind^="vocab-"]').forEach(function (card) {{
      if (card.getAttribute('data-collect-bound')) return;
      var termEl = card.querySelector('.analysis-term');
      if (!termEl) return;
      var term = (termEl.textContent || '').trim();
      var item = null;
      for (var i = 0; i < items.length; i++) {{ if (items[i].term === term) {{ item = items[i]; break; }} }}
      if (!item) return;
      var side = card.querySelector('.analysis-summary-side');
      if (!side) return;
      var paraLink = card.querySelector('.para-link');
      var paragraph = 0;
      if (paraLink) {{ paragraph = parseInt(String(paraLink.textContent).replace(/\\D/g, ''), 10) || 0; }}
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'collect-vocab-button';
      button.title = '收藏到词汇本';
      button.textContent = '☆ 收藏';
      button.addEventListener('click', function (event) {{
        event.preventDefault();
        event.stopPropagation();
        button.textContent = '★ 已收藏';
        button.classList.add('collected');
        window.parent.postMessage({{
          type: 'periodical-collect-vocab',
          payload: {{
            term: item.term,
            meaning: item.meaning,
            pos: item.pos,
            phonetic: item.phonetic,
            tier: item.tier,
            context: {{ article_id: '{article_id}', paragraph: paragraph }}
          }}
        }}, window.location.origin);
      }});
      side.appendChild(button);
      card.setAttribute('data-collect-bound', '1');
    }});
    document.querySelectorAll('.analysis-card.pattern-card').forEach(function (card) {{
      if (card.getAttribute('data-pattern-bound')) return;
      var titleEl = card.querySelector('.pattern-title');
      if (!titleEl) return;
      var title = (titleEl.textContent || '').trim();
      var patternItem = null;
      for (var i = 0; i < patterns.length; i++) {{ if (patterns[i].pattern === title) {{ patternItem = patterns[i]; break; }} }}
      if (!patternItem) return;
      var side = card.querySelector('.analysis-summary-side');
      if (!side) return;
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'collect-vocab-button';
      button.title = '收藏句型到句型收藏夹';
      button.textContent = '☆ 收藏句式';
      button.addEventListener('click', function (event) {{
        event.preventDefault();
        event.stopPropagation();
        button.textContent = '★ 已收藏';
        button.classList.add('collected');
        window.parent.postMessage({{
          type: 'periodical-collect-pattern',
          payload: {{
            pattern: patternItem.pattern,
            source_sentence: patternItem.quote,
            usage: patternItem.explanation,
            source_article_id: '{article_id}'
          }}
        }}, window.location.origin);
      }});
      side.appendChild(button);
      card.setAttribute('data-pattern-bound', '1');
    }});
  }};
  document.addEventListener('DOMContentLoaded', attach);
  attach();
  if (window.MutationObserver) {{
    var observer = new MutationObserver(attach);
    observer.observe(document.body, {{ childList: true, subtree: true }});
  }}
  var collectMenu = null;
  var collectReturnTarget = null;
  var closeCollectMenu = function () {{
    if (collectMenu) {{
      var hadFocus = collectMenu.contains(document.activeElement);
      collectMenu.remove();
      collectMenu = null;
      if (hadFocus && collectReturnTarget && collectReturnTarget.focus) {{
        collectReturnTarget.focus({{ preventScroll: true }});
      }}
      collectReturnTarget = null;
    }}
  }};
  document.addEventListener('contextmenu', function (event) {{
    var node = event.target && event.target.nodeType === 3
      ? event.target.parentElement
      : event.target;
    var card = node && node.closest
      ? (node.closest('.reading-card') || node.closest('.analysis-card'))
      : null;
    if (!card) {{ closeCollectMenu(); return; }}
    var selection = String(window.getSelection ? window.getSelection().toString() : '').trim();
    var text = selection;
    if (!text) {{
      var range = document.caretRangeFromPoint
        ? document.caretRangeFromPoint(event.clientX, event.clientY)
        : null;
      var textNode = range && range.startContainer;
      if (textNode && textNode.nodeType === 3) {{
        var offset = range.startOffset;
        var value = textNode.textContent || '';
        var start = offset;
        var end = offset;
        while (start > 0 && /[A-Za-z'’\\-]/.test(value[start - 1])) start--;
        while (end < value.length && /[A-Za-z'’\\-]/.test(value[end])) end++;
        text = value.slice(start, end).trim();
      }}
    }}
    text = String(text || '').replace(/\\s+/g, ' ').trim();
    if (text.length > 80 || !/^[A-Za-z][A-Za-z'’\\- ]*$/.test(text)) {{ closeCollectMenu(); return; }}
    event.preventDefault();
    event.stopPropagation();
    closeCollectMenu();
    var menu = document.createElement('div');
    menu.className = 'collect-menu';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', '收藏选中文本');
    menu.style.left = event.clientX + 'px';
    menu.style.top = event.clientY + 'px';
    var button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('role', 'menuitem');
    button.textContent = '收藏“' + text + '”到词汇本';
    button.addEventListener('click', function () {{
      var paraLink = card.querySelector('.para-link');
      var paragraph = 0;
      if (paraLink) paragraph = parseInt(String(paraLink.textContent).replace(/\\D/g, ''), 10) || 0;
      window.parent.postMessage({{
        type: 'periodical-collect-text',
        payload: {{
          text: text,
          paragraph: paragraph,
          context: {{ article_id: '{article_id}', paragraph: paragraph, sentence: text }}
        }}
      }}, window.location.origin);
      closeCollectMenu();
    }});
    menu.appendChild(button);
    document.body.appendChild(menu);
    collectMenu = menu;
    collectReturnTarget = card.querySelector('.para-link') || card;
    button.focus({{ preventScroll: true }});
  }});
  document.addEventListener('click', function (event) {{
    if (collectMenu && !collectMenu.contains(event.target)) closeCollectMenu();
  }});
  document.addEventListener('scroll', closeCollectMenu, true);
  document.addEventListener('keydown', function (event) {{
    if (event.key === 'Escape') {{
      closeCollectMenu();
      return;
    }}
    if (!(event.altKey && event.shiftKey && String(event.key).toLowerCase() === 'k')) return;
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !selection.rangeCount || !String(selection).trim()) return;
    var node = selection.anchorNode && selection.anchorNode.nodeType === 3
      ? selection.anchorNode.parentElement
      : selection.anchorNode;
    var card = node && node.closest
      ? (node.closest('.reading-card') || node.closest('.analysis-card'))
      : null;
    if (!card) return;
    var rect = selection.getRangeAt(0).getBoundingClientRect();
    event.preventDefault();
    card.dispatchEvent(new MouseEvent('contextmenu', {{
      bubbles: true,
      cancelable: true,
      clientX: Math.max(12, rect.left),
      clientY: Math.max(12, rect.bottom)
    }}));
  }});
}})();
</script>
<style>
.collect-vocab-button {{
  font: inherit; font-size: 11px; cursor: pointer; border: 1px solid #ddd9cf;
  background: #fcfbf7; color: #3e485d; border-radius: 8px; padding: 3px 8px;
}}
.collect-vocab-button.collected {{ background: #f6ead1; color: #7a5412; border-color: #e5d2a6; }}
.collect-menu {{
  position: fixed; z-index: 9999; min-width: 210px;
  background: #fcfbf7; border: 1px solid #ddd9cf; border-radius: 10px;
  box-shadow: 0 12px 30px rgba(13, 20, 34, 0.18); padding: 5px;
}}
.collect-menu button {{
  display: block; width: 100%; text-align: left; font: inherit; font-size: 12px;
  color: #182238; background: transparent; border: 0; border-radius: 7px;
  padding: 9px 11px; cursor: pointer;
}}
.collect-menu button:hover,
.collect-menu button:focus-visible {{
  background: #f0ece2;
  outline: 2px solid #2d6f61;
  outline-offset: -2px;
}}
.collect-vocab-button:focus-visible {{
  outline: 2px solid #2d6f61;
  outline-offset: 2px;
}}
</style>
"""
    if "</body>" in study_html:
        return study_html.replace("</body>", script + "</body>", 1)
    return study_html + script


def _inject_annotation_bridge(
    study_html: str,
    entry: dict,
) -> str:
    """Add selection capture and non-destructive range highlighting to study HTML."""

    article_id = json.dumps(
        str(entry.get("id") or ""),
        ensure_ascii=False,
    ).replace("</", "<\\/")
    article_uid = json.dumps(
        str(entry.get("article_uid") or entry.get("id") or ""),
        ensure_ascii=False,
    ).replace("</", "<\\/")
    template = r"""
<script>
(function () {
  var ARTICLE_ID = __ARTICLE_ID__;
  var ARTICLE_UID = __ARTICLE_UID__;
  var COLOR_LABELS = {
    argument: '论点',
    evidence: '证据',
    turn: '转折',
    question: '疑问'
  };
  var pendingSelection = null;
  var selectionTimer = null;

  var toolbar = document.createElement('div');
  toolbar.className = 'workbench-annotation-toolbar';
  toolbar.setAttribute('role', 'toolbar');
  toolbar.setAttribute('aria-label', '所选文本操作');
  toolbar.hidden = true;
  toolbar.innerHTML =
    '<button type="button" data-annotation-action="highlight">高亮</button>' +
    '<button type="button" data-annotation-action="note">写笔记</button>' +
    '<button type="button" data-annotation-action="vocab">加入词汇本</button>' +
    '<button type="button" data-annotation-action="ask">提问</button>';

  var status = document.createElement('div');
  status.className = 'workbench-annotation-status';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  document.body.appendChild(toolbar);
  document.body.appendChild(status);

  function switchToReadingView() {
    Array.prototype.slice.call(document.querySelectorAll('.main-tab')).forEach(function (tab) {
      tab.classList.toggle('active', tab.dataset.view === 'reading');
    });
    Array.prototype.slice.call(document.querySelectorAll('.view-panel')).forEach(function (panel) {
      panel.classList.toggle('active', panel.id === 'view-reading');
    });
  }

  function closeToolbar() {
    toolbar.hidden = true;
    pendingSelection = null;
  }

  function announce(message) {
    status.textContent = message;
    window.clearTimeout(status._timer);
    status._timer = window.setTimeout(function () {
      status.textContent = '';
    }, 3600);
  }

  function textContainer(node) {
    var element = node && node.nodeType === 3 ? node.parentElement : node;
    return element && element.closest
      ? element.closest('.english-text, .chinese-text')
      : null;
  }

  function annotationSelection() {
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !selection.rangeCount || selection.isCollapsed) return null;
    var range = selection.getRangeAt(0);
    var container = textContainer(range.commonAncestorContainer);
    if (!container) return null;
    if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) {
      return null;
    }
    var raw = String(range.toString() || '');
    var quote = raw.replace(/\s+/g, ' ').trim();
    if (!quote || quote.length > 4000) return null;
    var card = container.closest('.reading-card');
    if (!card) return null;
    var cards = Array.prototype.slice.call(document.querySelectorAll('.reading-card'));
    var paragraphIndex = cards.indexOf(card);
    if (paragraphIndex < 0) return null;
    var prefix = document.createRange();
    prefix.selectNodeContents(container);
    prefix.setEnd(range.startContainer, range.startOffset);
    var start = Math.max(0, prefix.toString().length);
    var fullOffset = String(container.textContent || '').indexOf(raw, start);
    if (fullOffset >= 0) start = fullOffset;
    var leading = raw.length - raw.replace(/^\s+/, '').length;
    start += leading;
    var end = start + raw.trim().length;
    return {
      article_id: ARTICLE_ID,
      article_uid: ARTICLE_UID,
      paragraph_index: paragraphIndex,
      quote: quote,
      start_offset: start,
      end_offset: Math.max(start, end),
      text_kind: container.classList.contains('chinese-text') ? 'cn' : 'en',
      rect: range.getBoundingClientRect()
    };
  }

  function positionToolbar(rect) {
    var margin = 10;
    var width = toolbar.offsetWidth || 330;
    var height = toolbar.offsetHeight || 40;
    var left = Math.min(
      window.innerWidth - width - margin,
      Math.max(margin, rect.left + rect.width / 2 - width / 2)
    );
    var top = rect.top - height - 8;
    if (top < margin) top = Math.min(window.innerHeight - height - margin, rect.bottom + 8);
    toolbar.style.left = left + 'px';
    toolbar.style.top = Math.max(margin, top) + 'px';
  }

  function showToolbar() {
    var next = annotationSelection();
    if (!next) {
      closeToolbar();
      return;
    }
    pendingSelection = next;
    toolbar.hidden = false;
    positionToolbar(next.rect);
  }

  function scheduleToolbar() {
    window.clearTimeout(selectionTimer);
    selectionTimer = window.setTimeout(showToolbar, 70);
  }

  function messagePayload() {
    if (!pendingSelection) return null;
    return {
      article_id: pendingSelection.article_id,
      article_uid: pendingSelection.article_uid,
      paragraph_index: pendingSelection.paragraph_index,
      quote: pendingSelection.quote,
      start_offset: pendingSelection.start_offset,
      end_offset: pendingSelection.end_offset,
      text_kind: pendingSelection.text_kind
    };
  }

  toolbar.addEventListener('mousedown', function (event) {
    event.preventDefault();
  });
  toolbar.addEventListener('click', function (event) {
    var button = event.target.closest('[data-annotation-action]');
    if (!button || button.getAttribute('aria-disabled') === 'true') return;
    var payload = messagePayload();
    if (!payload) return;
    var action = button.dataset.annotationAction;
    if (action === 'highlight' || action === 'note') {
      window.parent.postMessage({
        type: action === 'highlight'
          ? 'periodical-annotation-create'
          : 'periodical-annotation-draft',
        payload: {
          article_id: payload.article_id,
          article_uid: payload.article_uid,
          paragraph_index: payload.paragraph_index,
          quote: payload.quote,
          start_offset: payload.start_offset,
          end_offset: payload.end_offset,
          text_kind: payload.text_kind,
          color: 'argument'
        }
      }, window.location.origin);
      announce(action === 'highlight' ? '正在保存高亮…' : '已发送到批注抽屉。');
    } else if (action === 'vocab') {
      window.parent.postMessage({
        type: 'periodical-collect-text',
        payload: {
          text: payload.quote.slice(0, 160),
          context: {
            article_id: payload.article_id,
            paragraph: payload.paragraph_index + 1,
            sentence: payload.quote
          }
        }
      }, window.location.origin);
    } else if (action === 'ask') {
      window.parent.postMessage({
        type: 'periodical-qa-paragraph',
        payload: {
          article_id: payload.article_id,
          article_uid: payload.article_uid,
          paragraph_index: payload.paragraph_index,
          selection: {
            quote: payload.quote,
            text_kind: payload.text_kind,
            start_offset: payload.start_offset,
            end_offset: payload.end_offset
          }
        }
      }, window.location.origin);
    }
    closeToolbar();
  });

  function attachParagraphAskButtons() {
    var cards = Array.prototype.slice.call(document.querySelectorAll('.reading-card'));
    cards.forEach(function (card, paragraphIndex) {
      if (card.getAttribute('data-qa-bound')) return;
      var actions = card.querySelector('.paragraph-actions');
      if (!actions) return;
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'text-link workbench-ask-paragraph';
      button.textContent = '问这一段';
      button.setAttribute('aria-label', '向 AI 询问这一段');
      button.addEventListener('click', function (event) {
        event.preventDefault();
        event.stopPropagation();
        window.parent.postMessage({
          type: 'periodical-qa-paragraph',
          payload: {
            article_id: ARTICLE_ID,
            article_uid: ARTICLE_UID,
            paragraph_index: paragraphIndex
          }
        }, window.location.origin);
      });
      actions.appendChild(button);
      card.setAttribute('data-qa-bound', '1');
    });
  }

  function unwrapMarks() {
    document.querySelectorAll('mark[data-workbench-annotation-id]').forEach(function (mark) {
      var parent = mark.parentNode;
      while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
      parent.removeChild(mark);
      parent.normalize();
    });
  }

  function textNodes(container) {
    var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    return nodes;
  }

  function wrapRange(container, start, end, annotation) {
    if (start < 0 || end <= start) return false;
    var nodes = textNodes(container);
    var position = 0;
    var startNode = null;
    var startOffset = 0;
    var endNode = null;
    var endOffset = 0;
    for (var index = 0; index < nodes.length; index++) {
      var node = nodes[index];
      var next = position + node.data.length;
      if (!startNode && start >= position && start <= next) {
        startNode = node;
        startOffset = start - position;
      }
      if (end >= position && end <= next) {
        endNode = node;
        endOffset = end - position;
        break;
      }
      position = next;
    }
    if (!startNode || !endNode) return false;
    var range = document.createRange();
    range.setStart(startNode, startOffset);
    range.setEnd(endNode, endOffset);
    if (range.collapsed) return false;
    var mark = document.createElement('mark');
    mark.className = 'workbench-annotation-mark annotation-color-' + annotation.color;
    mark.dataset.workbenchAnnotationId = annotation.annotation_id;
    mark.dataset.workbenchAnnotationColor = annotation.color;
    mark.title = annotation.note
      ? COLOR_LABELS[annotation.color] + '：' + annotation.note
      : COLOR_LABELS[annotation.color] + '批注';
    mark.appendChild(range.extractContents());
    range.insertNode(mark);
    return true;
  }

  function renderAnnotations(annotations, visible) {
    unwrapMarks();
    if (!visible || !Array.isArray(annotations)) return;
    var cards = Array.prototype.slice.call(document.querySelectorAll('.reading-card'));
    annotations
      .filter(function (annotation) {
        return annotation && annotation.anchor_status !== 'needs_relocation';
      })
      .sort(function (left, right) {
        return Number(right.start_offset || 0) - Number(left.start_offset || 0);
      })
      .forEach(function (annotation) {
        var card = cards[Number(annotation.paragraph_index)];
        if (!card) return;
        var selector = annotation.text_kind === 'cn' ? '.chinese-text' : '.english-text';
        var container = card.querySelector(selector);
        if (!container) return;
        wrapRange(
          container,
          Number(annotation.start_offset || 0),
          Number(annotation.end_offset || 0),
          annotation
        );
      });
  }

  document.addEventListener('mouseup', scheduleToolbar);
  document.addEventListener('pointerdown', function () {
    window.parent.postMessage({
      type: 'periodical-dismiss-drawers',
      payload: {}
    }, window.location.origin);
  }, true);
  document.addEventListener('keyup', function (event) {
    if (event.shiftKey || event.key === 'Shift') scheduleToolbar();
  });
  document.addEventListener('scroll', closeToolbar, true);
  document.addEventListener('click', function (event) {
    var mark = event.target.closest && event.target.closest('mark[data-workbench-annotation-id]');
    if (mark) {
      window.parent.postMessage({
        type: 'periodical-annotation-select',
        payload: { annotation_id: mark.dataset.workbenchAnnotationId }
      }, window.location.origin);
      return;
    }
    if (!toolbar.hidden && !toolbar.contains(event.target)) closeToolbar();
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') closeToolbar();
  });
  window.addEventListener('resize', closeToolbar);
  window.addEventListener('message', function (event) {
    if (event.origin !== window.location.origin || event.source !== window.parent) return;
    var message = event.data;
    if (!message) return;
    if (message.type === 'periodical-annotations-render') {
      renderAnnotations(message.annotations, message.visible !== false);
      return;
    }
    if (message.type === 'periodical-focus-paragraph') {
      switchToReadingView();
      var cards = Array.prototype.slice.call(
        document.querySelectorAll('.reading-card')
      );
      var targetCard = cards[Math.max(0, Number(message.paragraph_index) || 0)];
      if (targetCard) {
        targetCard.scrollIntoView({
          block: 'center',
          behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
            ? 'auto'
            : 'smooth'
        });
        targetCard.classList.remove('focus-flash');
        window.requestAnimationFrame(function () { targetCard.classList.add('focus-flash'); });
      }
      return;
    }
    if (message.type === 'periodical-annotation-focus') {
      switchToReadingView();
      var marks = Array.prototype.slice.call(
        document.querySelectorAll('mark[data-workbench-annotation-id]')
      );
      var mark = marks.find(function (item) {
        return item.dataset.workbenchAnnotationId === message.annotation_id;
      });
      if (mark) {
        mark.scrollIntoView({
          block: 'center',
          behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
            ? 'auto'
            : 'smooth'
        });
        mark.classList.remove('is-focused');
        window.requestAnimationFrame(function () { mark.classList.add('is-focused'); });
      }
    }
  });
  attachParagraphAskButtons();
})();
</script>
<style>
.workbench-annotation-toolbar {
  position: fixed;
  z-index: 10050;
  display: flex;
  max-width: calc(100vw - 20px);
  flex-wrap: wrap;
  gap: 4px;
  padding: 5px;
  border: 1px solid var(--line-strong, #b8b2a5);
  border-radius: 11px;
  background: var(--surface-raised, #fffefa);
  box-shadow: 0 14px 36px rgba(16, 24, 38, 0.2);
}
.workbench-annotation-toolbar[hidden] { display: none; }
.workbench-annotation-toolbar button {
  min-height: 34px;
  padding: 0 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ink, #182238);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.workbench-annotation-toolbar button:hover { background: var(--surface-soft, #f1ede4); }
.workbench-annotation-toolbar button:focus-visible {
  background: var(--accent-soft, #f9e5df);
  color: var(--accent-dark, #8f3624);
  text-decoration: underline;
  text-underline-offset: 3px;
}
.workbench-annotation-toolbar button[aria-disabled="true"] { opacity: 0.45; cursor: not-allowed; }
.workbench-ask-paragraph {
  margin-left: auto;
  color: var(--teal, #176d63) !important;
}
.workbench-ask-paragraph:focus-visible {
  background: var(--teal-soft, #e7f3ef);
  text-decoration: underline;
}
.workbench-annotation-status {
  position: fixed;
  right: 16px;
  bottom: 16px;
  z-index: 10049;
  max-width: min(320px, calc(100vw - 32px));
  padding: 8px 12px;
  border: 1px solid var(--line, #ddd9cf);
  border-radius: 9px;
  background: var(--surface-raised, #fffefa);
  color: var(--ink-soft, #39445a);
  box-shadow: 0 8px 24px rgba(16, 24, 38, 0.14);
  font-size: 12px;
}
.workbench-annotation-status:empty { display: none; }
.workbench-annotation-mark {
  padding: 0.08em 0.12em;
  border-radius: 0.22em;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
  color: inherit;
  cursor: pointer;
  border-bottom: 2px solid currentColor;
}
.annotation-color-argument { background: rgba(194, 111, 46, 0.19); border-color: #a55a18; }
.annotation-color-evidence { background: rgba(45, 111, 97, 0.18); border-color: #2d6f61; }
.annotation-color-turn { background: rgba(59, 91, 155, 0.16); border-color: #3b5b9b; }
.annotation-color-question { background: rgba(145, 73, 145, 0.16); border-color: #914991; }
.workbench-annotation-mark:focus-visible {
  outline: none;
  background: var(--accent-soft, #f9e5df);
  text-decoration: underline;
}
.workbench-annotation-mark.is-focused {
  box-shadow: 0 0 0 3px color-mix(in srgb, currentColor 25%, transparent);
}
@media (prefers-reduced-motion: reduce) {
  .workbench-annotation-toolbar,
  .workbench-annotation-mark { transition: none !important; }
}
</style>
"""
    script = (
        template.replace("__ARTICLE_ID__", article_id)
        .replace("__ARTICLE_UID__", article_uid)
    )
    if "</body>" in study_html:
        return study_html.replace("</body>", script + "</body>", 1)
    return study_html + script


def _inject_stable_study_storage(
    study_html: str,
    data: dict,
    entry: dict,
) -> str:
    """Point the rendered study page at an article UID and migrate old keys."""
    article_uid = str(entry.get("article_uid") or entry.get("id") or "article")
    stable_key = stable_study_storage_key(article_uid)
    legacy_keys = list(
        dict.fromkeys(
            [
                legacy_study_storage_key(data),
                *(
                    entry.get("legacy_storage_keys")
                    if isinstance(entry.get("legacy_storage_keys"), list)
                    else []
                ),
            ]
        )
    )
    old_needle = '"storageKey":' + json.dumps(
        legacy_study_storage_key(data),
        ensure_ascii=False,
    )
    new_value = '"storageKey":' + json.dumps(stable_key, ensure_ascii=False)
    if old_needle in study_html:
        study_html = study_html.replace(old_needle, new_value, 1)

    script = (
        "<script>(()=>{"
        f"const target={json.dumps(stable_key)};"
        f"const candidates={json.dumps(legacy_keys)};"
        "try{if(!localStorage.getItem(target)){"
        "for(const key of candidates){const value=localStorage.getItem(key);"
        "if(value!==null){localStorage.setItem(target,value);break;}}"
        "}}catch(_){}})();</script>\n"
    )
    marker = '<script id="study-data"'
    if marker in study_html:
        study_html = study_html.replace(marker, script + marker, 1)
    return study_html


def _recommended_articles(
    library: StudyLibrary,
    limit: int = 4,
    *,
    entries: list[dict] | None = None,
) -> list[dict]:
    """Articles slightly above the learner's current rank block."""
    entries = entries if entries is not None else _synced_article_records(library)
    profile_rank = PROFILE.view()["rank"]
    profile_position = 0
    for index, (_key, _name, _low, _high) in enumerate(RANK_LADDER):
        if _key == profile_rank.get("key"):
            profile_position = index
            break
    scored = []
    for entry in entries:
        if entry.get("word_count", 0) < 120:
            continue
        difficulty = entry.get("difficulty_data") or {}
        recommended = difficulty.get("recommended_rank") or {}
        target_index = int(recommended.get("index") or 0)
        if target_index in {profile_position, profile_position + 1}:
            scored.append(
                {
                    "id": entry.get("id"),
                    "title": entry.get("title") or "",
                    "source": entry.get("source") or "",
                    "difficulty_score": difficulty.get("score"),
                    "recommended_rank": recommended.get("full_name"),
                    "word_count": entry.get("word_count") or 0,
                    "paragraph_count": entry.get("paragraph_count") or 0,
                    "analysis_depth": entry.get("analysis_depth") or "standard",
                }
            )
    target_score = float(PROFILE.score()) * 1.02
    scored.sort(
        key=lambda item: (
            abs(float(item.get("difficulty_score") or 0) - target_score),
            -(float(item.get("difficulty_score") or 0)),
        )
    )
    return scored[: max(0, int(limit))]


def _article_with_rank(entry: dict, library: StudyLibrary) -> dict:
    """Attach the cached article difficulty and recommended learner rank."""
    article_id = str(entry.get("id") or "")
    indexed = ARTICLE_INDEX.get(article_id) if article_id else None
    difficulty_candidates = [
        entry.get("difficulty_data"),
        indexed.get("difficulty_data") if isinstance(indexed, dict) else None,
        DIFFICULTY.get(article_id) if article_id else None,
    ]
    difficulty = next(
        (
            candidate
            for candidate in difficulty_candidates
            if isinstance(candidate, dict)
        ),
        None,
    )
    if (
        not difficulty
        or difficulty.get("modified_at") != entry.get("modified_at")
    ):
        try:
            data, _loaded = library.read(article_id)
            difficulty = DIFFICULTY.upsert(
                article_id,
                data,
                str(entry.get("modified_at") or ""),
            )
        except (LibraryError, OSError):
            difficulty = None
    result = dict(entry)
    result.pop("_progress_percent", None)
    result.pop("difficulty_data", None)
    recommended = (difficulty or {}).get("recommended_rank") or {}
    result.update(
        {
            "difficulty_score": round(float((difficulty or {}).get("score") or 0), 1),
            "recommended_rank": str(recommended.get("full_name") or ""),
            "recommended_rank_key": str(recommended.get("key") or ""),
            "recommended_rank_index": int(recommended.get("index") or 0),
            "recommended_depth_hint": str(
                (difficulty or {}).get("recommended_depth") or ""
            ),
        }
    )
    return result


def _apply_exam_result(result: dict) -> dict | None:
    """Apply one completed exam exactly once and return rank-change details."""
    with _EXAM_APPLY_LOCK:
        session = result.get("session") or {}
        session_id = str(session.get("session_id") or "")
        history = PROFILE.view().get("history") or []
        existing = next(
            (
                record
                for record in history
                if str(record.get("session_id") or "") == session_id
            ),
            None,
        )
        if existing:
            return {
                "already_applied": True,
                "events": [],
                "before_score": existing.get("before_score"),
                "after_score": existing.get("after_score"),
                "delta": existing.get("delta"),
                "experience": {
                    "accuracy": existing.get("accuracy"),
                    "difficulty_avg": existing.get("difficulty_avg"),
                },
                "profile": PROFILE.view(),
            }
        if result.get("counted", 0) < 8:
            return None
        rank_result = PROFILE.apply_exam(
            {
                "session_id": session_id,
                "kind": str(session.get("kind") or "standard"),
                "started_at": str(session.get("started_at") or ""),
                "questions": int(result.get("counted") or 0),
                "correct": int(result.get("correct") or 0),
                "score": float(result.get("score") or 0),
                "theta": float(result.get("theta") or 0),
                "uncertainty": float(result.get("uncertainty") or 1),
                "confident": bool(result.get("confident")),
                "answers": [
                    record
                    for record in (session.get("answered") or [])
                    if isinstance(record, dict)
                ],
            }
        )
        STATS.record_activity(
            {
                "exercises_done": int(result.get("counted") or 0),
                "exercises_correct": int(result.get("correct") or 0),
            }
        )
        return rank_result


def _backfill_finished_exam() -> None:
    """Recover a completed exam whose rank write was missed before restart."""
    try:
        result = ASSESSMENT.result()
    except AssessmentError:
        return
    session = result.get("session") or {}
    if session.get("status") == "finished":
        _apply_exam_result(result)


def _today_plan(
    *,
    local_date: Any = "",
    timezone_name: Any = "UTC",
    rebuild: bool = False,
) -> dict:
    preferences = PLAN.preferences()
    existing = PLAN.today(local_date)
    if existing and not rebuild:
        return {"plan": existing, "preferences": preferences}

    library, _ = _get_library()
    entries = _synced_article_records(library)
    articles = []
    for entry in entries:
        item = dict(entry)
        difficulty = entry.get("difficulty_data") or {}
        item["difficulty_score"] = float((difficulty or {}).get("score") or 0)
        articles.append(item)
    progress = LEARNING_STATE.bootstrap(recent_limit=1)["progress"]
    due_vocab, due_total = NOTEBOOK.review_queue(12)
    tasks = build_plan_tasks(
        articles=articles,
        progress=progress,
        due_vocab=due_vocab,
        due_vocab_total=due_total,
        patterns=NOTEBOOK.patterns(),
        target_minutes=int(preferences["daily_minutes"]),
        goal=str(preferences["goal"]),
    )
    plan = PLAN.ensure_day(
        local_date=local_date,
        timezone_name=timezone_name,
        tasks=tasks,
        target_minutes=int(preferences["daily_minutes"]),
        goal=str(preferences["goal"]),
        replace=rebuild,
    )
    return {"plan": plan, "preferences": preferences}


def _record_plan_task_completion(plan: dict, task_id: str) -> None:
    task = next(
        (
            item
            for item in plan.get("tasks", [])
            if str(item.get("id") or "") == str(task_id)
        ),
        None,
    )
    if not task:
        return
    STATS.record_activity(
        {
            "date": plan.get("local_date"),
            "plan_tasks_completed": 1,
            "plan_minutes": int(task.get("actual_minutes") or 0),
        }
    )


def _dashboard_overview() -> dict:
    profile = PROFILE.view()
    notebook_summary = NOTEBOOK.summary()
    series = STATS.series(30)
    last_7 = series[-7:]
    review_queue, due_count = NOTEBOOK.review_queue(8)
    library, _ = _get_library()
    entries = _synced_article_records(library)
    return {
        "rank": profile["rank"],
        "learning": {
            "streak_days": STATS.streak(),
            "articles_7d": sum(day.get("articles_read") or 0 for day in last_7),
            "exercises_7d": sum(day.get("exercises_done") or 0 for day in last_7),
            "new_vocab_7d": sum(day.get("vocab_saved") or 0 for day in last_7),
            "mastered_vocab": notebook_summary["mastered"],
            "saved_vocab": notebook_summary["items"],
            "saved_patterns": notebook_summary["patterns"],
            "due_vocab": due_count,
        },
        "trend": {
            "activity_7d": last_7,
            "accuracy_by_type_7d": STATS.accuracy_by_type(7),
        },
        "actions": {
            "review_vocab": [
                {
                    "term": item.get("term"),
                    "meaning": item.get("meaning"),
                    "pos": item.get("pos"),
                    "phonetic": item.get("phonetic"),
                }
                for item in review_queue
            ],
            "patterns": NOTEBOOK.patterns()[:6],
            "recommended_articles": _recommended_articles(
                library,
                4,
                entries=entries,
            ),
            "needs_recheck": profile["rank"].get("needs_recheck"),
            "promotion_watch": profile.get("promotion_watch") or {},
        },
        "profile": {
            "last_transition": (
                profile["transitions"][0] if profile.get("transitions") else None
            ),
            "last_exam": (
                profile["history"][0] if profile.get("history") else None
            ),
            "uncertainty": profile.get("uncertainty"),
            "recommended_depth": profile["rank"].get("recommended_depth"),
        },
        "library": {
            "articles": len(entries),
            "words": sum(int(entry.get("word_count") or 0) for entry in entries),
        },
    }


class WorkbenchHandler(BaseHTTPRequestHandler):
    server_version = "PeriodicalWorkbench/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        message = fmt % args
        # Request bodies and authorization values are never included in this log.
        sys.stderr.write(f"[workbench] {self.log_date_time_string()} {message}\n")

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), bluetooth=()",
        )
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self' data:; connect-src 'self'; frame-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'self'",
        )
        self.send_header("Set-Cookie", REQUEST_GUARD.cookie_header())

    def _guard_request(self) -> bool:
        try:
            REQUEST_GUARD.validate_request(
                self.command,
                self.headers,
                int(self.server.server_port),
            )
            return True
        except SecurityError as exc:
            # Do not keep an unread JSON body on a persistent connection; it
            # would otherwise be parsed as the next request line and could
            # leak request content through the HTTP parser log.
            self.close_connection = True
            self._send_error_json(exc.status, str(exc))
            return False

    def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
        encoded = json.dumps(_json_safe(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(encoded)

    def _send_error_json(
        self,
        status: int,
        message: str,
        *,
        details: str | dict[str, Any] = "",
    ) -> None:
        payload = {"error": message}
        if details:
            payload["details"] = (
                details if isinstance(details, dict) else details[:12000]
            )
        self._send_json(status, payload)

    def _read_json_body(self) -> dict:
        content_type = self.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            raise LibraryError("请求必须使用 application/json。", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise LibraryError("无效的 Content-Length。", 400) from exc
        if length <= 0:
            raise LibraryError("请求体为空。", 400)
        if length > MAX_REQUEST_BYTES:
            raise LibraryError("请求体过大，文章或 JSON 超过 30 MB。", 413)
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LibraryError("请求体不是有效的 UTF-8 JSON。", 400) from exc
        if not isinstance(value, dict):
            raise LibraryError("请求体顶层必须是 JSON 对象。", 400)
        return value

    def _send_file(self, path: Path, *, cache_control: str = "no-cache", download_name: str = "") -> None:
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise LibraryError("文件不存在。", 404) from exc
        size = resolved.stat().st_size
        content_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", cache_control)
        self._common_headers()
        if download_name:
            safe_ascii = download_name.encode("ascii", "ignore").decode("ascii") or "study.json"
            quoted = urllib.parse.quote(download_name)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{quoted}",
            )
        self.end_headers()
        with resolved.open("rb") as handle:
            while chunk := handle.read(1024 * 128):
                self.wfile.write(chunk)

    def _send_html(self, content: str, status: int = 200) -> None:
        encoded = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        self.end_headers()
        self.wfile.write(encoded)

    def _send_download_text(
        self,
        content: str,
        *,
        content_type: str,
        filename: str,
    ) -> None:
        encoded = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "download.txt"
        self.send_header(
            "Content-Disposition",
            f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{urllib.parse.quote(filename)}",
        )
        self.end_headers()
        self.wfile.write(encoded)

    def _stream_jobs(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._common_headers()
        self.end_headers()
        self.close_connection = True
        previous = ""
        last_heartbeat = time.monotonic()
        while True:
            jobs = JOBS.list()
            batches = BATCHES.list()
            payload = json.dumps(
                {"jobs": jobs, "batches": batches, "queue_paused": JOBS.paused},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if payload != previous:
                self.wfile.write(f"event: jobs\ndata: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                previous = payload
                last_heartbeat = time.monotonic()
            elif time.monotonic() - last_heartbeat >= 8:
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                last_heartbeat = time.monotonic()
            time.sleep(0.6)

    def _serve_static(self, request_path: str) -> None:
        relative = "index.html" if request_path in {"", "/"} else request_path.lstrip("/")
        if relative.startswith("assets/"):
            relative = relative.removeprefix("assets/")
        candidate = (WEB_ROOT / relative).resolve()
        if WEB_ROOT.resolve() not in candidate.parents and candidate != WEB_ROOT.resolve():
            raise LibraryError("无效的资源路径。", 404)
        if not candidate.is_file():
            raise LibraryError("页面或资源不存在。", 404)
        self._send_file(candidate)

    def _config_payload(self) -> dict:
        dictionary = RENDERER.dictionary_script
        _, settings = _get_library()
        return {
            "app": "Periodical Study Workbench",
            "brand": "Margin",
            "product_name": "Margin 深读工作台",
            "version": "2.0.0",
            "code_fingerprint": SERVER_CODE_FINGERPRINT,
            "prompt_version": PROMPT_VERSION,
            "skill_available": RENDERER.skill_dir is not None,
            "skill_path": str(RENDERER.skill_dir) if RENDERER.skill_dir else "",
            "dictionary_available": dictionary is not None,
            "dictionary_path": str(dictionary) if dictionary else "",
            "study_dir": settings["library_dir"],
            "library_dir": settings["library_dir"],
            "include_legacy": settings["include_legacy"],
            "workspace_root": str(WORKSPACE_ROOT),
            "scan_roots": [
                str(path)
                for path in _library_scan_roots(Path(settings["library_dir"]), settings["include_legacy"])
                if path.exists()
            ],
            "api_modes": ["chat", "responses"],
            "key_storage": {
                "default": "session",
                "modes": ["session", "keychain", "none"],
                "keychain_available": SECRET_STORE.available,
                "keychain_service": SECRET_STORE.service,
            },
            "fallback_defaults": {
                "fallback_limit": 2,
                "max_attempts": 3,
                "local_repair_limit": 2,
                "whole_retry_limit": 1,
            },
            "analysis_depths": [
                {
                    "value": "basic",
                    "label": "基础解析",
                    "description": "入门到初级：完整直译、高频词与基础句型也讲、约 10 道选择题型练习。",
                },
                {
                    "value": "standard",
                    "label": "标准解析",
                    "description": "中级：只挑值得掌握的表达、自然译文、约 14 道混合练习。",
                },
                {
                    "value": "advanced",
                    "label": "高阶解析",
                    "description": "中高级以上：只讲抽象表达与复杂句式、英文优先、16-18 道产出型练习。",
                },
            ],
            "rank_ladder": [
                {"key": key, "name": name, "min_score": low, "max_score": high}
                for key, name, low, high in RANK_LADDER
            ],
            "assessment": {
                "question_source": "auto",
                "question_sources": ["auto", "local", "model"],
                "quick_uses_local_by_default": True,
                "test_lengths": TEST_LENGTHS,
                "max_generation_calls_default": 18,
                "repair_after_generation_failure": True,
            },
            "batch_dir": str(DATA_ROOT / "batches"),
            "job_persistence": str(DATA_ROOT / "jobs" / "jobs.json"),
        }

    def _send_study_html(self, article_id: str) -> None:
        library, _ = _get_library()
        data, entry = library.read(article_id)
        try:
            # Exercises without a paragraph anchor render as "P-?"; back-fill
            # anchors at render time so both old and new articles are covered.
            data = assign_exercise_paragraphs(data)
            study_html = RENDERER.render(data)
        except Exception as exc:
            message = html.escape(f"精读渲染器不可用：{exc}")
            fallback = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
            <title>精读渲染失败</title><body style="font-family:system-ui;padding:48px;background:#f4f1ea;color:#182238">
            <h1>精读渲染失败</h1><p>{message}</p>
            <p>请确认 <code>english-periodical-study</code> skill 仍位于 Codex skills 目录。</p></body></html>"""
            self._send_html(fallback, 503)
            return
        study_html = _inject_stable_study_storage(study_html, data, entry)
        study_html = _inject_notebook_collector(
            study_html,
            data,
            str(entry.get("id") or article_id),
        )
        study_html = _inject_annotation_bridge(study_html, entry)
        self._send_html(study_html)

    def do_GET(self) -> None:
        if not self._guard_request():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path == "/api/health":
                encoded = json.dumps(
                    {"ok": True, "renderer": RENDERER.skill_dir is not None},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self._common_headers()
                self.end_headers()
                self.wfile.write(encoded)
                return
            if path == "/api/health/data":
                library, _ = _get_library()
                diagnostics = DATA_SAFETY.diagnostics()
                diagnostics["article_identity"] = library.identity_health()
                diagnostics["article_index"] = ARTICLE_INDEX.health()
                diagnostics["search_index"] = SEARCH_INDEX.health()
                records = _synced_article_records(library)
                known_uids = {
                    str(row.get("article_uid") or row.get("id") or "")
                    for row in records
                    if row.get("article_uid") or row.get("id")
                }
                orphan_references = []
                progress = LEARNING_STATE.bootstrap(recent_limit=1).get("progress", {})
                for article_uid in progress:
                    if article_uid and article_uid not in known_uids:
                        orphan_references.append(
                            {
                                "kind": "learning_progress",
                                "reference": str(article_uid),
                                "message": "学习进度引用了不存在的文章。",
                            }
                        )
                missing_vocabulary_contexts = []
                for item in NOTEBOOK.items():
                    for context in item.get("contexts") or []:
                        article_id = str(
                            context.get("article_id") or context.get("article_uid") or ""
                        )
                        if article_id and article_id not in known_uids:
                            missing_vocabulary_contexts.append(
                                {
                                    "term": item.get("term") or "",
                                    "article_id": article_id,
                                    "message": "词汇语境引用了不存在的文章。",
                                }
                            )
                duplicate_articles = [
                    {
                        "id": str(row.get("id") or ""),
                        "article_uid": str(row.get("article_uid") or ""),
                        "duplicate_of_uid": str(row.get("duplicate_of_uid") or ""),
                        "title": str(row.get("title") or ""),
                    }
                    for row in records
                    if row.get("duplicate_of_uid")
                ]
                diagnostics["orphan_references"] = orphan_references
                diagnostics["duplicate_articles"] = duplicate_articles
                diagnostics["missing_vocabulary_contexts"] = missing_vocabulary_contexts
                diagnostics["schema_migrations"] = DATA_SAFETY.schema_migrations()
                trash_items = library.list_trash()
                diagnostics["trash"] = {
                    "count": len(trash_items),
                    "items": trash_items[:5],
                }
                self._send_json(200, diagnostics)
                return
            if path == "/api/data/snapshots":
                query_values = urllib.parse.parse_qs(parsed.query)
                try:
                    limit = int((query_values.get("limit") or ["30"])[0])
                except (TypeError, ValueError):
                    limit = 30
                self._send_json(
                    200,
                    {
                        "snapshots": DATA_SAFETY.list_snapshots(limit),
                        "latest": DATA_SAFETY.latest_snapshot(),
                        "policy": DATA_SAFETY.retention_policy(),
                    },
                )
                return
            if path == "/api/trash":
                library, _ = _get_library()
                items = library.list_trash()
                self._send_json(
                    200,
                    {
                        "items": items,
                        "count": len(items),
                        "total_bytes": sum(item.get("size", 0) for item in items),
                    },
                )
                return
            if path == "/api/config":
                self._send_json(200, self._config_payload())
                return
            if path == "/api/secrets/keychain/status":
                query_values = urllib.parse.parse_qs(parsed.query)
                model_id = (query_values.get("model_id") or [""])[0]
                self._send_json(200, SECRET_STORE.status(model_id))
                return
            if path == "/api/library-settings":
                _, settings = _get_library()
                self._send_json(200, settings)
                return
            if path == "/api/usage":
                self._send_json(200, {"usage": USAGE_LEDGER.summary()})
                return
            if path == "/api/batches":
                self._send_json(200, {"batches": BATCHES.list(), "queue_paused": JOBS.paused})
                return
            if path.startswith("/api/batches/"):
                batch_id = path.removeprefix("/api/batches/").strip("/")
                if not batch_id or "/" in batch_id:
                    raise LibraryError("无效的批次 ID。", 400)
                self._send_json(200, {"batch": BATCHES.get(batch_id)})
                return
            if path == "/api/analyze-jobs":
                self._send_json(
                    200,
                    {
                        "jobs": JOBS.list(),
                        "batches": BATCHES.list(),
                        "queue_paused": JOBS.paused,
                    },
                )
                return
            if path == "/api/analyze-jobs/events":
                self._stream_jobs()
                return
            if path.startswith("/api/analyze-jobs/"):
                job_id = path.removeprefix("/api/analyze-jobs/").strip("/")
                job = JOBS.get(job_id)
                if not job:
                    raise LibraryError("没有找到这个后台解析任务。", 404)
                self._send_json(200, {"job": job})
                return
            if path == "/api/articles":
                library, _ = _get_library()
                records = _synced_article_records(library)
                query_values = urllib.parse.parse_qs(parsed.query)
                query_text = (query_values.get("q") or [""])[0]
                source_filter = (query_values.get("source") or [""])[0]
                status_filter = (query_values.get("status") or [""])[0]
                sort_key = (query_values.get("sort") or ["recent"])[0]
                try:
                    limit = (
                        int((query_values.get("limit") or [""])[0])
                        if query_values.get("limit")
                        else None
                    )
                except (TypeError, ValueError):
                    limit = None
                try:
                    cursor = int((query_values.get("cursor") or ["0"])[0])
                except (TypeError, ValueError):
                    cursor = 0
                rows = records
                if status_filter in {"unread", "reading", "completed"} or sort_key == "progress":
                    progress = LEARNING_STATE.bootstrap(recent_limit=1)["progress"]
                    enriched = []
                    for row in rows:
                        item = dict(row)
                        state_row = progress.get(str(row.get("article_uid") or ""), {})
                        reading = float(state_row.get("reading") or 0)
                        done = int(state_row.get("practice") or 0)
                        total = int(state_row.get("practiceTotal") or 0)
                        overall = round(
                            (
                                min(100.0, reading) * 0.6
                                + (
                                    min(1.0, done / total) * 100.0
                                    if total
                                    else 0.0
                                )
                                * 0.4
                            ),
                            1,
                        )
                        reading_status = (
                            "completed"
                            if overall >= 100
                            else "reading"
                            if reading > 0 or done > 0
                            else "unread"
                        )
                        item["_progress_percent"] = overall
                        item["reading_status"] = reading_status
                        if status_filter and reading_status != status_filter:
                            continue
                        enriched.append(item)
                    rows = enriched
                page, next_cursor = ARTICLE_INDEX.query(
                    query=query_text,
                    source=source_filter,
                    sort=(
                        sort_key
                        if sort_key in {"recent", "title", "progress", "difficulty"}
                        else "recent"
                    ),
                    limit=limit,
                    cursor=cursor,
                    rows_override=rows,
                )
                articles = [
                    _article_with_rank(entry, library)
                    for entry in page
                ]
                self._send_json(
                    200,
                    {
                        "articles": articles,
                        "stats": library.stats(),
                        "next_cursor": next_cursor,
                        "total": len(records),
                    },
                )
                return
            if path == "/api/learning-stats":
                library, _ = _get_library()
                state_payload = LEARNING_STATE.learning_payload({})
                self._send_json(
                    200,
                    {"stats": library.learning_stats(state_payload)},
                )
                return
            if path == "/api/state/bootstrap":
                query_values = urllib.parse.parse_qs(parsed.query)
                article_uid = (query_values.get("article_uid") or [""])[0]
                try:
                    recent_limit = int(
                        (query_values.get("recent_limit") or ["30"])[0]
                    )
                except (TypeError, ValueError):
                    recent_limit = 30
                state = LEARNING_STATE.bootstrap(
                    str(article_uid or ""),
                    recent_limit=recent_limit,
                )
                self._send_json(200, state)
                return
            if path == "/api/dashboard/overview":
                self._send_json(200, _dashboard_overview())
                return
            if path == "/api/plan/today":
                query = urllib.parse.parse_qs(parsed.query)
                result = _today_plan(
                    local_date=(query.get("date") or [""])[0],
                    timezone_name=(query.get("timezone") or ["UTC"])[0],
                )
                self._send_json(200, result)
                return
            if path == "/api/assessment/profile":
                self._send_json(200, {"profile": PROFILE.view()})
                return
            if path == "/api/assessment/next":
                try:
                    self._send_json(200, ASSESSMENT.next())
                except AssessmentError as exc:
                    self._send_error_json(exc.status, str(exc))
                return
            if path == "/api/assessment/result":
                self._send_json(200, {"result": ASSESSMENT.result()})
                return
            if path == "/api/assessment/bank":
                self._send_json(200, ASSESSMENT.bank_summary())
                return
            if path in {
                "/api/assessment/archive",
                "/api/assessment/archive/export",
            }:
                query_values = urllib.parse.parse_qs(parsed.query)
                try:
                    limit = int((query_values.get("limit") or ["30"])[0])
                except (TypeError, ValueError):
                    limit = 30
                try:
                    offset = int((query_values.get("offset") or ["0"])[0])
                except (TypeError, ValueError):
                    offset = 0
                archive = ASSESSMENT.archive(
                    limit=100_000 if path.endswith("/export") else limit,
                    offset=0 if path.endswith("/export") else offset,
                    query=(query_values.get("q") or [""])[0],
                    question_type=(query_values.get("type") or [""])[0],
                    difficulty_min=(query_values.get("difficulty_min") or [None])[0],
                    difficulty_max=(query_values.get("difficulty_max") or [None])[0],
                )
                if path != "/api/assessment/archive/export":
                    self._send_json(200, archive)
                    return
                export_format = str(
                    (query_values.get("format") or ["csv"])[0]
                ).lower()
                if export_format not in {"csv", "json"}:
                    raise LibraryError("导出格式必须是 csv 或 json。", 400)
                if export_format == "json":
                    encoded = (
                        json.dumps(
                            {
                                "exported_at": time.strftime(
                                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
                                ),
                                "count": len(archive["items"]),
                                "items": archive["items"],
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                        + "\n"
                    ).encode("utf-8")
                    content_type = "application/json; charset=utf-8"
                else:
                    output = io.StringIO()
                    writer = csv.writer(output)
                    writer.writerow(
                        [
                            "id",
                            "题型",
                            "难度",
                            "区分度",
                            "测试类型",
                            "中文题干",
                            "英文题干",
                            "划线目标词",
                            "选项",
                            "正确答案",
                            "解析",
                            "最近答案",
                            "最近是否答对",
                            "最近作答时间",
                            "归档时间",
                        ]
                    )
                    for row in archive["items"]:
                        question = row.get("question") or {}
                        last = row.get("last_result") or {}
                        option_values = (
                            question.get("options")
                            if isinstance(question.get("options"), list)
                            else []
                        )
                        options = "\n".join(
                            f"{option.get('id')}. {option.get('text')}"
                            for option in option_values
                            if isinstance(option, dict)
                        )
                        writer.writerow(
                            [
                                question.get("id") or "",
                                question.get("type") or "",
                                question.get("difficulty") or "",
                                question.get("discrimination") or "",
                                row.get("session_kind") or "",
                                question.get("prompt_cn") or "",
                                question.get("prompt_en") or "",
                                question.get("target") or "",
                                options,
                                question.get("answer") or "",
                                question.get("explanation") or "",
                                last.get("answer_given") if last else "",
                                (
                                    "是"
                                    if last.get("correct")
                                    else "否"
                                    if last
                                    else ""
                                ),
                                last.get("answered_at") if last else "",
                                row.get("archived_at") or "",
                            ]
                        )
                    encoded = ("\ufeff" + output.getvalue()).encode("utf-8")
                    content_type = "text/csv; charset=utf-8"
                stamp = time.strftime("%Y-%m-%d", time.gmtime())
                filename = f"assessment-question-archive-{stamp}.{export_format}"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self._common_headers()
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{filename}"',
                )
                self.end_headers()
                self.wfile.write(encoded)
                return
            if path == "/api/assessment/mistakes":
                self._send_json(200, {"mistakes": ASSESSMENT.mistakes()})
                return
            if path == "/api/rank/transitions":
                self._send_json(200, {"transitions": PROFILE.view().get("transitions", [])})
                return
            if path == "/api/rank/evidence":
                self._send_json(200, {"evidence": PROFILE.evidence_summary(7)})
                return
            if path == "/api/search":
                query = urllib.parse.parse_qs(parsed.query)
                library, _ = _get_library()
                sync = _sync_search_index(library)
                query_text = str((query.get("q") or [""])[0])
                limit = _query_int(
                    (query.get("limit") or ["20"])[0],
                    20,
                    1,
                    50,
                )
                result = SEARCH_INDEX.search(
                    query_text,
                    content_type=str((query.get("type") or ["all"])[0]),
                    source=str((query.get("source") or [""])[0]),
                    year=str((query.get("year") or [""])[0]),
                    reading_status=str(
                        (
                            query.get("status")
                            or query.get("reading_status")
                            or [""]
                        )[0]
                    ),
                    limit=limit,
                )
                if (
                    query_text
                    and not result["groups"]["vocabulary"]
                    and result["total"] < limit
                    and result["type"] in {"all", "vocabulary"}
                    and not result["filters"]["source"]
                    and not result["filters"]["year"]
                    and not result["filters"]["reading_status"]
                ):
                    dictionary_result = _live_dictionary_search_result(query_text)
                    if dictionary_result:
                        if result["type"] != "all":
                            result["groups"] = {
                                key: [] for key in result["groups"]
                            }
                        result["results"].append(dictionary_result)
                        result["results"].sort(
                            key=lambda row: (
                                -int(row.get("match_rank") or 1),
                                str(row.get("id") or ""),
                            )
                        )
                        result["groups"] = {
                            "articles": [],
                            "paragraphs": [],
                            "vocabulary": [],
                            "patterns": [],
                            "mistakes": [],
                            "annotations": [],
                        }
                        group_for_kind = {
                            "article": "articles",
                            "paragraph": "paragraphs",
                            "vocabulary": "vocabulary",
                            "pattern": "patterns",
                            "mistake": "mistakes",
                            "annotation": "annotations",
                        }
                        for row in result["results"]:
                            group = group_for_kind.get(str(row.get("kind") or ""))
                            if group:
                                result["groups"][group].append(row)
                        result["total"] = len(result["results"])
                        result["empty_recovery"] = {}
                result["sync"] = sync
                self._send_json(200, result)
                return
            if path == "/api/search/suggest":
                query = urllib.parse.parse_qs(parsed.query)
                library, _ = _get_library()
                sync = _sync_search_index(library)
                result = SEARCH_INDEX.suggest(
                    str((query.get("q") or [""])[0]),
                    limit=_query_int(
                        (query.get("limit") or ["8"])[0],
                        8,
                        1,
                        20,
                    ),
                )
                result["sync"] = sync
                self._send_json(200, result)
                return
            if path == "/api/search/status":
                self._send_json(200, SEARCH_INDEX.health())
                return
            if path == "/api/qa/thread":
                query = urllib.parse.parse_qs(parsed.query)
                thread_id = str((query.get("thread_id") or [""])[0]).strip()
                self._send_json(
                    200,
                    {"thread": QA.thread(thread_id)},
                )
                return
            if path == "/api/qa/history":
                query = urllib.parse.parse_qs(parsed.query)
                article_uid = str((query.get("article_uid") or [""])[0]).strip()
                limit = _query_int(
                    (query.get("limit") or ["100"])[0],
                    100,
                    1,
                    200,
                )
                self._send_json(
                    200,
                    {
                        "conversations": QA.history(article_uid, limit=limit),
                    },
                )
                return
            if path == "/api/dictionaries":
                self._send_json(
                    200,
                    {
                        "builtin": DICTIONARY_REGISTRY.builtin_info(),
                        "dictionaries": DICTIONARY_REGISTRY.list(),
                    },
                )
                return
            if path == "/api/export/html/options":
                query = urllib.parse.parse_qs(parsed.query)
                article_uid = str((query.get("article_uid") or [""])[0]).strip()
                if not article_uid:
                    raise HtmlExportError("缺少 article_uid。", 400)
                library, _ = _get_library()
                self._send_json(
                    200,
                    HTML_EXPORT.options(article_uid, library),
                )
                return
            if path.startswith("/api/export/html/tasks/"):
                remainder = path.removeprefix("/api/export/html/tasks/").strip("/")
                if remainder.endswith("/download"):
                    task_id = remainder.removesuffix("/download")
                    if not task_id or "/" in task_id:
                        raise HtmlExportError("导出任务 ID 无效。", 400)
                    file_path, task = HTML_EXPORT.task_file(task_id)
                    encoded = file_path.read_bytes()
                    safe_ascii = task["filename"].encode("ascii", "ignore").decode("ascii")
                    self.send_response(200)
                    self.send_header(
                        "Content-Type",
                        "text/html; charset=utf-8",
                    )
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header("Cache-Control", "no-store")
                    self._common_headers()
                    self.send_header(
                        "Content-Disposition",
                        f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{urllib.parse.quote(task['filename'])}",
                    )
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                if not remainder or "/" in remainder:
                    raise HtmlExportError("导出任务 ID 无效。", 400)
                self._send_json(200, {"task": HTML_EXPORT.task(remainder)})
                return
            if path == "/api/annotations":
                query = urllib.parse.parse_qs(parsed.query)
                article_uid = str((query.get("article_uid") or [""])[0]).strip()
                if not article_uid:
                    raise AnnotationError("缺少 article_uid。", 400)
                library, _ = _get_library()
                data, entry = library.read(article_uid)
                canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
                rows = ANNOTATIONS.list_for_article(canonical_uid, data)
                self._send_json(
                    200,
                    {
                        "article_uid": canonical_uid,
                        "annotations": rows,
                        "count": len(rows),
                    },
                )
                return
            if path == "/api/annotations/all":
                rows = ANNOTATIONS.all()
                self._send_json(
                    200,
                    {
                        "annotations": rows,
                        "count": len(rows),
                    },
                )
                return
            if path == "/api/annotations/export":
                query = urllib.parse.parse_qs(parsed.query)
                article_uid = str((query.get("article_uid") or [""])[0]).strip()
                if not article_uid:
                    raise AnnotationError("缺少 article_uid。", 400)
                library, _ = _get_library()
                data, entry = library.read(article_uid)
                canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
                markdown = ANNOTATIONS.export_markdown(canonical_uid, data)
                self._send_download_text(
                    markdown,
                    content_type="text/markdown; charset=utf-8",
                    filename=f"annotations-{canonical_uid}.md",
                )
                return
            if path == "/api/notebook/items":
                self._send_json(200, {"items": NOTEBOOK.items(), "summary": NOTEBOOK.summary()})
                return
            if path == "/api/notebook/patterns":
                self._send_json(200, {"patterns": NOTEBOOK.patterns()})
                return
            if path.startswith("/api/notebook/patterns/") and path.endswith("/history"):
                pattern_id = path[
                    len("/api/notebook/patterns/") : -len("/history")
                ].strip("/")
                if not pattern_id or "/" in pattern_id:
                    raise LibraryError("无效的句型 ID。", 400)
                self._send_json(
                    200,
                    {"attempts": NOTEBOOK.pattern_history(pattern_id)},
                )
                return
            if path == "/api/notebook/review":
                limit = 30
                query = urllib.parse.parse_qs(parsed.query)
                try:
                    limit = int((query.get("limit") or ["30"])[0])
                except (TypeError, ValueError):
                    limit = 30
                queue, due = NOTEBOOK.review_queue(limit)
                self._send_json(
                    200,
                    {
                        "queue": [
                            {
                                "term": item.get("term"),
                                "meaning": item.get("meaning"),
                                "pos": item.get("pos"),
                                "phonetic": item.get("phonetic"),
                                "tier": item.get("tier"),
                                "custom_example": item.get("custom_example"),
                                "srs": item.get("srs"),
                            }
                            for item in queue
                        ],
                        "due_total": due,
                    },
                )
                return
            if path == "/api/notebook/export":
                query = urllib.parse.parse_qs(parsed.query)
                kind = str((query.get("format") or ["tsv"])[0])
                if kind not in {"tsv", "anki"}:
                    raise LibraryError("导出格式只支持 tsv 或 anki。", 400)
                content, filename = NOTEBOOK.export(kind=kind)
                encoded = content.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/tab-separated-values; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self._common_headers()
                safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "export.tsv"
                self.send_header(
                    "Content-Disposition",
                    f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{urllib.parse.quote(filename)}",
                )
                self.end_headers()
                self.wfile.write(encoded)
                return
            if path == "/api/stats/weekly-report":
                query = urllib.parse.parse_qs(parsed.query)
                library, _ = _get_library()
                report = WEEKLY.report(
                    library=library,
                    stats=STATS,
                    notebook=NOTEBOOK,
                    learning_state=LEARNING_STATE,
                    report_date=str((query.get("date") or [""])[0]),
                    timezone_name=str((query.get("timezone") or ["UTC"])[0]),
                )
                self._send_json(200, report)
                return
            if path == "/api/stats/overview":
                library, _ = _get_library()
                entries = _synced_article_records(library)
                series = STATS.series(30)
                last_7 = series[-7:]
                last_30 = series[-30:]
                self._send_json(
                    200,
                    {
                        "overview": {
                            "library": {
                                "articles": len(entries),
                                "paragraphs": sum(
                                    int(entry.get("paragraph_count") or 0)
                                    for entry in entries
                                ),
                                "words": sum(
                                    int(entry.get("word_count") or 0)
                                    for entry in entries
                                ),
                                "vocab": sum(
                                    int(entry.get("vocab_count") or 0)
                                    for entry in entries
                                ),
                                "exercises": sum(
                                    int(entry.get("exercise_count") or 0)
                                    for entry in entries
                                ),
                            },
                            "activity": {
                                "streak_days": STATS.streak(),
                                "active_days_30": sum(
                                    1 for day in last_30 if day.get("active")
                                ),
                                "articles_7d": sum(
                                    day.get("articles_read") or 0 for day in last_7
                                ),
                                "reading_minutes_7d": sum(
                                    day.get("reading_minutes") or 0 for day in last_7
                                ),
                                "exercises_7d": sum(
                                    day.get("exercises_done") or 0 for day in last_7
                                ),
                                "vocab_reviewed_7d": sum(
                                    day.get("vocab_reviewed") or 0 for day in last_7
                                ),
                            },
                            "notebook": NOTEBOOK.summary(),
                            "series_30d": series,
                            "accuracy_by_type_7d": STATS.accuracy_by_type(7),
                            "rank": PROFILE.view()["rank"],
                            "weekly_report": {
                                "week_start": (
                                    last_7[0]["date"] if last_7 else utc_date()
                                ),
                                "articles": sum(
                                    day.get("articles_read") or 0 for day in last_7
                                ),
                                "exercises": sum(
                                    day.get("exercises_done") or 0 for day in last_7
                                ),
                                "correct": sum(
                                    day.get("exercises_correct") or 0 for day in last_7
                                ),
                                "vocab_reviewed": sum(
                                    day.get("vocab_reviewed") or 0 for day in last_7
                                ),
                                "reading_minutes": sum(
                                    day.get("reading_minutes") or 0 for day in last_7
                                ),
                            },
                        }
                    },
                )
                return
            if path == "/api/stats/trend":
                query = urllib.parse.parse_qs(parsed.query)
                try:
                    days = int((query.get("days") or ["30"])[0])
                except (TypeError, ValueError):
                    days = 30
                self._send_json(
                    200,
                    {
                        "series": STATS.series(days),
                        "score_history": PROFILE.score_history(days),
                    },
                )
                return
            if path.startswith("/api/difficulty/"):
                article_id = path.removeprefix("/api/difficulty/").strip("/")
                if not article_id or "/" in article_id:
                    raise LibraryError("无效的文章 ID。", 400)
                library, _ = _get_library()
                records = _synced_article_records(library)
                record = next(
                    (
                        item
                        for item in records
                        if article_id
                        in {
                            str(item.get("id") or ""),
                            str(item.get("article_uid") or ""),
                            str(item.get("relative_path") or ""),
                        }
                    ),
                    None,
                )
                if not record:
                    raise LibraryError("文章不存在。", 404)
                difficulty = record.get("difficulty_data") or {}
                self._send_json(200, {"difficulty": difficulty})
                return
            if path.startswith("/api/articles/"):
                remainder = path.removeprefix("/api/articles/")
                parts = [part for part in remainder.split("/") if part]
                if not parts:
                    raise LibraryError("缺少文章 ID。", 400)
                article_id = parts[0]
                if len(parts) == 1:
                    library, _ = _get_library()
                    data, entry = library.read(article_id)
                    self._send_json(
                        200,
                        {"article": _article_with_rank(entry, library), "data": data},
                    )
                    return
                if len(parts) == 2 and parts[1] == "study":
                    self._send_study_html(article_id)
                    return
                if len(parts) == 2 and parts[1] in {"download", "raw"}:
                    library, _ = _get_library()
                    data, entry = library.read(article_id)
                    filename = entry.get("file_name") or "study.json"
                    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header("Cache-Control", "no-store")
                    self._common_headers()
                    safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "study.json"
                    self.send_header(
                        "Content-Disposition",
                        f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{urllib.parse.quote(filename)}",
                    )
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                raise LibraryError("未知的文章操作。", 404)
            if path == "/api/dictionary.js":
                dictionary = RENDERER.dictionary_script
                if not dictionary:
                    raise LibraryError("未配置离线词典。", 404)
                self._send_file(dictionary, cache_control="public, max-age=3600")
                return
            self._serve_static(path)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except HtmlExportError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            self._send_error_json(exc.status, str(exc))
        except WeeklyGuidanceError as exc:
            self._send_error_json(exc.status, str(exc))
        except SearchIndexError as exc:
            self._send_error_json(exc.status, str(exc))
        except QAServiceError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except LearningStateError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except (
            RankError,
            NotebookError,
            AnnotationError,
            AssessmentError,
        ) as exc:
            self._send_error_json(getattr(exc, "status", 400), str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "服务端发生意外错误。", details=str(exc))

    def do_POST(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            body = _hydrate_request_models(self._read_json_body())
            if path == "/api/secrets/keychain":
                result = SECRET_STORE.store(
                    str(body.get("model_id") or ""),
                    str(body.get("api_key") or ""),
                )
                self._send_json(201, {"secret": result})
                return
            if path == "/api/plan/sessions":
                result = _today_plan(
                    local_date=body.get("date") or "",
                    timezone_name=body.get("timezone") or "UTC",
                    rebuild=bool(body.get("rebuild")),
                )
                self._send_json(201, result)
                return
            if path.startswith("/api/plan/sessions/"):
                parts = [
                    part
                    for part in path.removeprefix("/api/plan/sessions/").split("/")
                    if part
                ]
                if len(parts) == 2 and parts[1] == "start":
                    self._send_json(200, {"plan": PLAN.start(parts[0])})
                    return
                if len(parts) == 2 and parts[1] == "complete":
                    plan, already = PLAN.complete_session(
                        parts[0],
                        actual_minutes=body.get("actual_minutes"),
                    )
                    self._send_json(
                        200,
                        {"plan": plan, "already_completed": already},
                    )
                    return
                if (
                    len(parts) == 4
                    and parts[1] == "tasks"
                    and parts[3] == "complete"
                ):
                    plan, already = PLAN.complete_task(
                        parts[0],
                        parts[2],
                        actual_minutes=body.get("actual_minutes"),
                    )
                    if not already:
                        _record_plan_task_completion(plan, parts[2])
                    self._send_json(
                        200,
                        {
                            "plan": plan,
                            "task_id": parts[2],
                            "already_completed": already,
                        },
                    )
                    return
                raise LibraryError("未知的今日计划操作。", 404)
            if path.startswith("/api/data/snapshots/"):
                parts = [
                    part
                    for part in path.removeprefix("/api/data/snapshots/").split("/")
                    if part
                ]
                if len(parts) == 2 and parts[1] == "delete":
                    result = DATA_SAFETY.delete_snapshot(
                        parts[0],
                        confirmation=body.get("confirmation"),
                    )
                    self._send_json(200, result)
                    return
                raise LibraryError("未知的快照操作。", 404)
            if path == "/api/data/snapshot":
                snapshot = DATA_SAFETY.create_snapshot(
                    label=str(body.get("label") or "manual"),
                    include_articles=bool(body.get("include_articles", True)),
                )
                self._send_json(201, {"snapshot": snapshot})
                return
            if path == "/api/data/restore/preview":
                preview = DATA_SAFETY.preview_restore(body.get("snapshot_id"))
                self._send_json(200, preview)
                return
            if path == "/api/data/restore":
                restored = DATA_SAFETY.restore(
                    snapshot_id=body.get("snapshot_id"),
                    token=body.get("token"),
                    confirmation=body.get("confirmation"),
                )
                _reload_persistent_state_services()
                self._send_json(
                    200,
                    {
                        **restored,
                        "reloaded": True,
                        "message": "数据已恢复，持久化服务已重新载入。",
                    },
                )
                return
            if path == "/api/data/migrations/preview":
                preview = DATA_SAFETY.migration_preview(
                    body.get("target_schema")
                )
                self._send_json(200, preview)
                return
            if path == "/api/data/migrations/apply":
                applied = DATA_SAFETY.migration_apply(
                    token=body.get("token"),
                    target_schema=body.get("target_schema"),
                )
                _reload_persistent_state_services()
                self._send_json(200, applied)
                return
            if path.startswith("/api/trash/"):
                parts = [
                    part
                    for part in path.removeprefix("/api/trash/").split("/")
                    if part
                ]
                if len(parts) != 2:
                    raise LibraryError("回收区操作无效。", 400)
                trash_id, action = parts
                library, _ = _get_library()
                if action == "restore":
                    result = library.restore_trash(trash_id)
                    self._send_json(200, result)
                    return
                if action == "delete":
                    if str(body.get("confirmation") or "") != "DELETE":
                        raise LibraryError("永久删除需要明确确认。", 400)
                    DATA_SAFETY.create_snapshot(
                        label="pre-permanent-delete",
                        include_articles=False,
                    )
                    result = library.permanently_delete_trash(trash_id)
                    self._send_json(200, result)
                    return
                raise LibraryError("未知的回收区操作。", 404)
            if path == "/api/search/rebuild":
                library, _ = _get_library()
                SEARCH_INDEX.clear()
                sync = _sync_search_index(library, force=True)
                self._send_json(
                    200,
                    {
                        "rebuilt": True,
                        "sync": sync,
                        "index": SEARCH_INDEX.health(),
                    },
                )
                return
            if path == "/api/qa":
                article_uid = str(body.get("article_uid") or "").strip()
                if not article_uid:
                    raise QAServiceError("缺少 article_uid。", 400)
                raw_chain = (
                    body.get("models")
                    or body.get("model_chain")
                    or body.get("api")
                )
                if not raw_chain:
                    raise QAServiceError(
                        "原文问答需要先配置模型。",
                        400,
                        kind="config",
                    )
                options = body.get("options") if isinstance(body.get("options"), dict) else {}
                chain = normalize_model_chain(
                    raw_chain,
                    fallback_limit=_query_int(
                        options.get("fallback_limit", body.get("fallback_limit", 2)),
                        2,
                        0,
                        8,
                    ),
                    max_attempts=_query_int(
                        options.get("max_attempts", body.get("max_attempts", 3)),
                        3,
                        1,
                        9,
                    ),
                )
                library, _ = _get_library()
                data, entry = library.read(article_uid)
                article_uid = str(
                    entry.get("article_uid") or entry.get("id") or article_uid
                )
                article_hash = str(
                    entry.get("content_hash")
                    or ""
                )
                estimate = QA.estimate(
                    article_uid,
                    article_hash,
                    data,
                    body.get("paragraph_index"),
                    body.get("question"),
                    chain,
                    thread_id=str(body.get("thread_id") or ""),
                    selection=body.get("selection")
                    if isinstance(body.get("selection"), dict)
                    else None,
                )
                if body.get("estimate_only") is True:
                    self._send_json(200, estimate)
                    return
                _enforce_budget(chain, estimate, options, body)
                answer = QA.answer(
                    article_uid,
                    article_hash,
                    data,
                    body.get("paragraph_index"),
                    body.get("question"),
                    chain,
                    thread_id=str(body.get("thread_id") or ""),
                    selection=body.get("selection")
                    if isinstance(body.get("selection"), dict)
                    else None,
                )
                self._send_json(
                    200 if answer.get("cache_hit") else 201,
                    {
                        **answer,
                        "article_uid": article_uid,
                        "estimate": estimate,
                    },
                )
                return
            if path == "/api/annotations":
                article_uid = str(body.get("article_uid") or "").strip()
                if not article_uid:
                    raise AnnotationError("缺少 article_uid。", 400)
                library, _ = _get_library()
                data, entry = library.read(article_uid)
                canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
                annotation = ANNOTATIONS.create(
                    {**body, "article_uid": canonical_uid},
                    data,
                )
                self._send_json(201, {"annotation": annotation})
                return
            if path == "/api/articles":
                data = body.get("data", body.get("study"))
                filename = str(body.get("filename") or "")
                library, _ = _get_library()
                entry = library.save(data, filename_hint=filename, metadata={"generator": "manual-import"})
                self._send_json(201, {"article": entry})
                return
            if path == "/api/articles/duplicate-check":
                data = body.get("data", body.get("study"))
                library, _ = _get_library()
                self._send_json(200, library.find_duplicates(data))
                return
            if path == "/api/import/url":
                library, _ = _get_library()
                record = IMPORT_SERVICE.preview_url(body, library)
                self._send_json(200, {"preview": record["preview"]})
                return
            if path == "/api/import/epub/preview":
                library, _ = _get_library()
                record = IMPORT_SERVICE.preview_epub(body, library)
                self._send_json(200, {"preview": record["preview"]})
                return
            if path == "/api/import/rss":
                library, _ = _get_library()
                record = IMPORT_SERVICE.preview_rss(body, library)
                self._send_json(
                    200 if record["status"] == "preview" else 422,
                    {"import": record},
                )
                return
            if path.startswith("/api/import/") and path.endswith("/retry"):
                import_id = path[
                    len("/api/import/") : -len("/retry")
                ].strip("/")
                if not import_id or "/" in import_id:
                    raise ImportServiceError("导入记录 ID 无效。", 400)
                self._send_json(
                    200,
                    {"import": IMPORT_SERVICE.retry(import_id)},
                )
                return
            if path == "/api/dictionaries/select":
                selected = _choose_file()
                if not selected:
                    self._send_json(200, {"canceled": True, "path": ""})
                else:
                    self._send_json(
                        200,
                        {
                            "canceled": False,
                            "path": selected,
                            "format": Path(selected).suffix.lower().lstrip("."),
                        },
                    )
                return
            if path == "/api/dictionaries/register":
                row = DICTIONARY_REGISTRY.register(body)
                self._send_json(
                    201 if row.get("status") == "pending" else 200,
                    {"dictionary": row},
                )
                return
            if path.startswith("/api/dictionaries/") and path.endswith("/prepare"):
                dictionary_id = path[
                    len("/api/dictionaries/") : -len("/prepare")
                ].strip("/")
                if not dictionary_id or "/" in dictionary_id:
                    raise HtmlExportError("词典 ID 无效。", 400)
                collins = HTML_EXPORT._load_skill_module(
                    "collins", "collins_dict.py"
                )
                prepared = DICTIONARY_REGISTRY.prepare(dictionary_id, collins)
                self._send_json(200, {"dictionary": prepared})
                return
            if path == "/api/export/html":
                article_uid = str(body.get("article_uid") or "").strip()
                if not article_uid:
                    raise HtmlExportError("缺少 article_uid。", 400)
                library, _ = _get_library()
                library.read(article_uid)
                result = HTML_EXPORT.create_task(article_uid, body, library)
                task = dict(result)
                task.pop("html", None)
                self._send_json(201, {"task": task})
                return
            if path == "/api/library-settings":
                _, updated = _configure_library(
                    body.get("library_dir"),
                    bool(body.get("include_legacy", True)),
                )
                self._send_json(200, {"settings": updated, "config": self._config_payload()})
                return
            if path == "/api/estimate":
                article = body.get("article")
                if not isinstance(article, dict):
                    raise LibraryError("缺少 article 输入。", 400)
                options = body.get("options") if isinstance(body.get("options"), dict) else {}
                _chain, estimate = _submission_chain(body, options)
                self._send_json(200, {"estimate": estimate})
                return
            if path == "/api/learning-stats":
                library, _ = _get_library()
                progress = body.get("progress") if isinstance(body.get("progress"), dict) else {}
                state_payload = LEARNING_STATE.learning_payload(progress)
                self._send_json(
                    200,
                    {"stats": library.learning_stats(state_payload)},
                )
                return
            if path == "/api/state/attempts":
                self._send_json(201, LEARNING_STATE.record_attempt(body))
                return
            if path == "/api/state/activity":
                self._send_json(201, LEARNING_STATE.record_activity(body))
                return
            if path == "/api/state/sync":
                self._send_json(
                    200,
                    LEARNING_STATE.sync(body.get("operations")),
                )
                return
            if path == "/api/state/migrate-local":
                self._send_json(200, LEARNING_STATE.migrate_local(body))
                return
            if path == "/api/analyze-jobs":
                article = body.get("article")
                if not isinstance(article, dict):
                    raise LibraryError("缺少 article 输入。", 400)
                article_text = str(article.get("text") or "").strip()
                if len(article_text) < 120:
                    raise LibraryError("文章内容太短，至少需要一段完整的英文正文。", 400)
                options = body.get("options") if isinstance(body.get("options"), dict) else {}
                analysis_depth = str(options.get("analysis_depth") or "standard")
                try:
                    exercise_count = (
                        int(options["exercise_count"])
                        if options.get("exercise_count") is not None
                        and str(options.get("exercise_count")) != ""
                        else None
                    )
                except (TypeError, ValueError):
                    exercise_count = None
                fallback_limit = int(options.get("fallback_limit") or 0)
                max_attempts = int(options.get("max_attempts") or 1)
                chain, estimate = _submission_chain(body, options)
                library, _ = _get_library()
                with _BUDGET_LOCK:
                    _enforce_budget(chain, estimate, options, body)
                    job = JOBS.submit(
                        article_text=article_text,
                        title_hint=str(article.get("title_hint") or ""),
                        source_hint=str(article.get("source_hint") or ""),
                        focus=str(options.get("focus") or ""),
                        exercise_count=exercise_count,
                        analysis_depth=analysis_depth,
                        learner_description=str(options.get("learner_description") or ""),
                        api_config=chain,
                        library=library,
                        fallback_limit=fallback_limit,
                        max_attempts=max_attempts,
                        save_raw_input=options.get("save_raw_input") is True,
                    )
                self._send_json(202, {"job": job, "estimate": estimate})
                return
            if path == "/api/batches":
                articles = body.get("articles")
                if not isinstance(articles, list) or not articles:
                    raise LibraryError("批量任务缺少 articles 数组。", 400)
                options = body.get("options") if isinstance(body.get("options"), dict) else {}
                shared_chain = body.get("models") or body.get("model_chain") or body.get("api")
                fallback_limit = int(options.get("fallback_limit") or 2)
                max_attempts = int(options.get("max_attempts") or 3)
                library, _ = _get_library()
                with _BUDGET_LOCK:
                    estimated_rows = []
                    estimate_chains = []
                    for row in articles:
                        if not isinstance(row, dict):
                            continue
                        chain = row.get("api") if isinstance(row.get("api"), (list, dict)) else shared_chain
                        row_options = {
                            **options,
                            "exercise_count": row.get("exercise_count") or options.get("exercise_count") or 14,
                            "fallback_limit": fallback_limit,
                            "max_attempts": max_attempts,
                        }
                        pseudo_body = {
                            "article": {
                                "text": str(row.get("text") or ""),
                                "title_hint": str(row.get("title_hint") or ""),
                                "source_hint": str(row.get("source_hint") or ""),
                            },
                            "models": chain,
                            "options": row_options,
                        }
                        chain_rows, estimate = _submission_chain(pseudo_body, row_options)
                        _enforce_budget(chain_rows, estimate, row_options, body)
                        estimated_rows.append(estimate)
                        estimate_chains.append(chain_rows)
                    confirmed = options.get("budget_confirmed", body.get("budget_confirmed")) is True
                    if not confirmed and estimate_chains:
                        currencies, violations = _batch_budget_violations(
                            estimated_rows,
                            estimate_chains,
                            options,
                        )
                        if violations:
                            raise ModelError(
                                "整个批次预计会使今日费用超过每日预算，需要二次确认。",
                                409,
                                json.dumps(
                                    {
                                        "code": "budget_confirmation_required",
                                        "currency": (
                                            next(iter(currencies))
                                            if len(currencies) == 1
                                            else ""
                                        ),
                                        "currencies": currencies,
                                        "violations": violations,
                                    },
                                    ensure_ascii=False,
                                ),
                                kind="budget",
                            )
                    batch = BATCHES.create(
                        articles=articles,
                        api_chain=shared_chain,
                        options={**options, "fallback_limit": fallback_limit, "max_attempts": max_attempts},
                        library=library,
                        save_raw_input=body.get("save_raw_input") is True,
                    )
                self._send_json(
                    202,
                    {"batch": batch, "estimates": estimated_rows, "jobs": JOBS.list()},
                )
                return
            if path.startswith("/api/batches/"):
                parts = [part for part in path.removeprefix("/api/batches/").split("/") if part]
                if len(parts) >= 2 and parts[1] in {"pause", "resume", "cancel"}:
                    batch_id, action = parts[0], parts[1]
                    if action == "pause":
                        batch = BATCHES.pause(batch_id)
                    elif action == "resume":
                        batch = BATCHES.resume(batch_id)
                    else:
                        batch = BATCHES.cancel_unstarted(batch_id)
                    self._send_json(200, {"batch": batch, "jobs": JOBS.list()})
                    return
                if len(parts) == 4 and parts[1] == "children" and parts[3] == "retry":
                    library, _ = _get_library()
                    batch = BATCHES.retry_child(
                        parts[0],
                        parts[2],
                        api_chain=body.get("models") or body.get("api"),
                        library=library,
                    )
                    self._send_json(200, {"batch": batch, "jobs": JOBS.list()})
                    return
                raise LibraryError("未知的批次操作。", 404)
            if path.startswith("/api/analyze-jobs/"):
                parts = [part for part in path.removeprefix("/api/analyze-jobs/").split("/") if part]
                if len(parts) == 2 and parts[1] == "retry":
                    library, _ = _get_library()
                    job = JOBS.retry(
                        parts[0],
                        api_config=body.get("models") or body.get("api"),
                        library=library,
                    )
                    self._send_json(200, {"job": job, "jobs": JOBS.list()})
                    return
                if len(parts) == 2 and parts[1] == "resolve-repair":
                    job = JOBS.resolve_repair(parts[0], accept=body.get("accept") is True)
                    self._send_json(200, {"job": job, "jobs": JOBS.list()})
                    return
                raise LibraryError("未知的后台任务操作。", 404)
            if path == "/api/choose-directory":
                selected = _choose_directory()
                if not selected:
                    self._send_json(200, {"canceled": True, "path": ""})
                else:
                    self._send_json(200, {"canceled": False, "path": selected})
                return
            if path == "/api/choose-file":
                selected = _choose_file()
                if not selected:
                    self._send_json(200, {"canceled": True, "path": ""})
                else:
                    self._send_json(200, {"canceled": False, "path": selected})
                return
            if path == "/api/test":
                with _BUDGET_LOCK:
                    result = test_model(body.get("api") or body)
                self._send_json(200, result)
                return
            if path == "/api/analyze":
                article = body.get("article")
                if not isinstance(article, dict):
                    raise LibraryError("缺少 article 输入。", 400)
                options = body.get("options") if isinstance(body.get("options"), dict) else {}
                analysis_depth = str(options.get("analysis_depth") or "standard")
                try:
                    exercise_count = (
                        int(options["exercise_count"])
                        if options.get("exercise_count") is not None
                        and str(options.get("exercise_count")) != ""
                        else None
                    )
                except (TypeError, ValueError):
                    exercise_count = None
                fallback_limit = int(options.get("fallback_limit") or 0)
                max_attempts = int(options.get("max_attempts") or 1)
                with _BUDGET_LOCK:
                    chain, estimate = _submission_chain(body, options)
                    _enforce_budget(chain, estimate, options, body)
                    data, warnings, api_meta = analyze_article(
                        str(article.get("text") or ""),
                        chain,
                        title_hint=str(article.get("title_hint") or ""),
                        source_hint=str(article.get("source_hint") or ""),
                        focus=str(options.get("focus") or ""),
                        exercise_count=exercise_count,
                        analysis_depth=analysis_depth,
                        learner_description=str(options.get("learner_description") or ""),
                        fallback_limit=fallback_limit,
                        max_attempts=max_attempts,
                    )
                source_words = len(
                    [
                        word
                        for paragraph in data.get("paragraphs", [])
                        for word in str(paragraph.get("en", "")).split()
                    ]
                )
                library, _ = _get_library()
                entry = library.save(
                    data,
                    metadata={
                        "generator": "study-workbench",
                        "prompt_version": PROMPT_VERSION,
                        "model": api_meta["model"],
                        "api_mode": api_meta["api_mode"],
                        "source_text_words": source_words,
                        "model_chain": api_meta.get("model_chain", []),
                        "model_attempts": api_meta.get("model_attempts", []),
                        "attempt_count": api_meta.get("attempt_count", 0),
                        "usage": api_meta.get("usage", {}),
                        "calls": api_meta.get("calls", 0),
                        "estimated_cost": api_meta.get("estimated_cost", 0.0),
                        "currency": api_meta.get("currency", "USD"),
                        "analysis_depth": analysis_depth,
                        "repaired_fields": api_meta.get("repaired_fields", []),
                        "repair_diffs": api_meta.get("repair_diffs", []),
                    },
                )
                self._send_json(
                    201,
                    {
                        "article": entry,
                        "warnings": warnings,
                        "model": api_meta["model"],
                        "model_attempts": api_meta.get("model_attempts", []),
                        "usage": api_meta.get("usage", {}),
                        "estimate": estimate,
                    },
                )
                return
            if path == "/api/assessment/archive/delete":
                question_ids = body.get("question_ids")
                if not isinstance(question_ids, list) or not question_ids:
                    raise LibraryError("缺少要删除的题目 ID。", 400)
                DATA_SAFETY.create_snapshot(
                    label="pre-assessment-delete",
                    include_articles=False,
                )
                try:
                    result = ASSESSMENT.delete_questions(question_ids)
                except AssessmentError as exc:
                    self._send_error_json(exc.status, str(exc))
                    return
                self._send_json(200, {"result": result})
                return
            if path == "/api/assessment/archive/clear":
                DATA_SAFETY.create_snapshot(
                    label="pre-assessment-clear",
                    include_articles=False,
                )
                result = ASSESSMENT.clear_archive()
                self._send_json(200, {"result": result})
                return
            if path == "/api/assessment/start":
                kind = str(body.get("kind") or "standard")
                if kind not in TEST_LENGTHS:
                    raise LibraryError("测试类型无效，可选 quick/standard/deep/article。", 400)
                question_source = str(body.get("question_source") or "auto")
                if question_source not in {"auto", "local", "model"}:
                    raise LibraryError(
                        "题目来源无效，可选 auto/local/model。",
                        400,
                    )
                exam_article = None
                if kind == "article":
                    article_id = str(body.get("article_id") or "")
                    library, _ = _get_library()
                    data, entry = library.read(article_id)
                    canonical_id = str(entry.get("id") or article_id)
                    exam_article = {
                        "article_id": canonical_id,
                        "article_title": entry.get("title") or "",
                        "questions": _article_exam_questions(
                            data, canonical_id, entry.get("title") or ""
                        ),
                    }
                    if len(exam_article["questions"]) < 6:
                        raise LibraryError(
                            "这篇文章可用于考试的选择/填空练习少于 6 道，无法开始文章挑战。",
                            409,
                        )
                models = None
                if kind != "article":
                    models = body.get("models") or body.get("api")
                    if question_source == "model" and not models:
                        raise LibraryError(
                            "模型扩展模式需要配置模型；可改用本地题库继续。",
                            400,
                        )
                include_ai = bool(body.get("include_ai"))
                try:
                    max_generation_calls = int(
                        body.get("max_generation_calls") or 18
                    )
                except (TypeError, ValueError):
                    raise LibraryError("本场最大调用次数必须是整数。", 400)
                if not 1 <= max_generation_calls <= 64:
                    raise LibraryError("本场最大调用次数必须在 1 到 64 之间。", 400)
                profile = PROFILE.view()
                session = ASSESSMENT.start(
                    kind,
                    include_ai=include_ai,
                    exam_article=exam_article,
                    models=models,
                    question_source=question_source,
                    max_generation_calls=max_generation_calls,
                    allow_generation_repair=body.get(
                        "allow_generation_repair",
                        True,
                    )
                    is not False,
                    initial_theta=float(profile.get("theta") or 0.0),
                    initial_uncertainty=float(profile.get("uncertainty") or 1.0),
                )
                _track_exam_job(session, kind)
                self._send_json(201, session)
                return
            if path == "/api/assessment/answer":
                ai_chain = body.get("models") or body.get("api")
                session = ASSESSMENT.answer(body.get("answer"), ai_chain=ai_chain)
                if session.get("status") == "finished":
                    result = ASSESSMENT.result()
                    session["rank_update"] = _apply_exam_result(result)
                    session["profile"] = PROFILE.view()
                self._send_json(200, session)
                return
            if path == "/api/assessment/next":
                models = body.get("models") or body.get("api")
                if models:
                    ASSESSMENT.set_exam_chain(models)
                self._send_json(200, ASSESSMENT.next())
                return
            if path == "/api/assessment/abandon":
                self._send_json(200, ASSESSMENT.abandon())
                return
            if path == "/api/assessment/finish":
                result = ASSESSMENT.result()
                rank_result = _apply_exam_result(result)
                self._send_json(
                    200,
                    {
                        "result": result,
                        "rank_update": rank_result,
                        "profile": PROFILE.view(),
                    },
                )
                return
            if path == "/api/rank/check":
                kind = str(body.get("kind") or "standard")
                if kind not in TEST_LENGTHS:
                    raise LibraryError("考试类型无效。", 400)
                exam_article = None
                if kind == "article":
                    article_id = str(body.get("article_id") or "")
                    library, _ = _get_library()
                    data, entry = library.read(article_id)
                    canonical_id = str(entry.get("id") or article_id)
                    exam_article = {
                        "article_id": canonical_id,
                        "article_title": entry.get("title") or "",
                        "questions": _article_exam_questions(
                            data, canonical_id, entry.get("title") or ""
                        ),
                    }
                models = None
                if kind != "article":
                    models = body.get("models") or body.get("api")
                    if not models:
                        raise LibraryError(
                            "实时出题需要模型配置。请先在设置中配置模型。",
                            400,
                        )
                profile = PROFILE.view()
                session = ASSESSMENT.start(
                    kind,
                    include_ai=bool(body.get("include_ai")),
                    exam_article=exam_article,
                    models=models,
                    initial_theta=float(profile.get("theta") or 0.0),
                    initial_uncertainty=float(profile.get("uncertainty") or 1.0),
                )
                _track_exam_job(session, kind)
                self._send_json(201, session)
                return
            if path == "/api/rank/evidence":
                updated = PROFILE.record_evidence(body)
                daily = PROFILE.maybe_apply_daily()
                self._send_json(
                    200,
                    {"evidence": updated, "daily": daily, "profile": PROFILE.view()},
                )
                return
            if path == "/api/notebook/items":
                item = NOTEBOOK.add_item(body)
                self._send_json(201, {"item": item, "summary": NOTEBOOK.summary()})
                return
            if path == "/api/notebook/items/remove-batch":
                terms = body.get("terms")
                if not isinstance(terms, list) or not terms:
                    raise LibraryError("缺少要移除的词汇列表。", 400)
                DATA_SAFETY.create_snapshot(
                    label="pre-notebook-delete",
                    include_articles=False,
                )
                result = NOTEBOOK.remove_items(terms)
                self._send_json(
                    200,
                    {"result": result, "summary": NOTEBOOK.summary()},
                )
                return
            if path == "/api/notebook/items/from-text":
                term = " ".join(str(body.get("term") or "").split())
                if not term:
                    raise LibraryError("缺少要收藏的表达。", 400)
                context = body.get("context") if isinstance(body.get("context"), dict) else {}
                entry = find_headword(_dictionary_index_path(), term)
                if not entry:
                    raise LibraryError(
                        f"柯林斯词典未收录“{term}”，无法自动添加释义。",
                        409,
                    )
                custom_example = ""
                if entry.get("example_en"):
                    custom_example = entry["example_en"]
                    if entry.get("example_cn"):
                        custom_example += f"（{entry['example_cn']}）"
                article_id = str(context.get("article_id") or "")
                item = NOTEBOOK.add_item(
                    {
                        "term": term,
                        "meaning": entry["meaning"],
                        "pos": entry["pos"],
                        "custom_example": custom_example,
                        "tier": "must_master",
                        "context": {
                            "article_id": article_id,
                            "article_title": str(context.get("article_title") or ""),
                            "paragraph": context.get("paragraph") or 0,
                            "sentence": str(context.get("sentence") or ""),
                        },
                    }
                )
                STATS.record_activity({"vocab_saved": 1})
                self._send_json(
                    201,
                    {
                        "item": item,
                        "dictionary": entry,
                        "summary": NOTEBOOK.summary(),
                    },
                )
                return
            if path == "/api/notebook/patterns":
                pattern = NOTEBOOK.add_pattern(body)
                self._send_json(201, {"pattern": pattern})
                return
            if path.startswith("/api/notebook/patterns/") and path.endswith("/attempts"):
                pattern_id = path[
                    len("/api/notebook/patterns/") : -len("/attempts")
                ].strip("/")
                if not pattern_id or "/" in pattern_id:
                    raise LibraryError("无效的句型 ID。", 400)
                attempt = NOTEBOOK.create_pattern_attempt(pattern_id, body)
                STATS.record_activity({"pattern_reviewed": 1})
                self._send_json(201, {"attempt": attempt})
                return
            if path == "/api/notebook/patterns/remove-batch":
                ids = body.get("ids")
                if not isinstance(ids, list) or not ids:
                    raise LibraryError("缺少要移除的句型列表。", 400)
                DATA_SAFETY.create_snapshot(
                    label="pre-pattern-delete",
                    include_articles=False,
                )
                result = NOTEBOOK.remove_patterns(ids)
                self._send_json(200, {"result": result})
                return
            if path == "/api/notebook/review":
                term = str(body.get("term") or "")
                quality = int(body.get("quality") or 0)
                if not term:
                    raise LibraryError("缺少要复习的词汇。", 400)
                item = NOTEBOOK.review(term, quality)
                STATS.record_activity({"vocab_reviewed": 1})
                PROFILE.record_evidence(
                    {"vocab_reviewed": 1, "vocab_review_success": 1 if quality >= 3 else 0}
                )
                self._send_json(200, {"item": item})
                return
            if path == "/api/notebook/patterns/review":
                pattern_id = str(body.get("id") or "")
                quality = int(body.get("quality") or 0)
                pattern = NOTEBOOK.review_pattern(pattern_id, quality)
                STATS.record_activity({"pattern_reviewed": 1})
                PROFILE.record_evidence(
                    {"pattern_reviewed": 1, "pattern_review_success": 1 if quality >= 3 else 0}
                )
                self._send_json(200, {"pattern": pattern})
                return
            if path == "/api/stats/activity":
                recorded = STATS.record_activity(body)
                PROFILE.record_evidence(
                    {
                        key: body.get(key)
                        for key in (
                            "articles_read",
                            "comprehension_done",
                            "comprehension_correct",
                            "practice_done",
                            "practice_correct",
                            "vocab_reviewed",
                            "pattern_reviewed",
                            "hints_used",
                            "writing_score",
                        )
                        if body.get(key) is not None
                    }
                )
                self._send_json(
                    200,
                    {"recorded": recorded, "streak_days": STATS.streak()},
                )
                return
            raise LibraryError("接口不存在。", 404)
        except ModelError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except HtmlExportError as exc:
            self._send_error_json(exc.status, str(exc))
        except ImportServiceError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            self._send_error_json(exc.status, str(exc))
        except LearningStateError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except (
            RankError,
            NotebookError,
            AnnotationError,
            AssessmentError,
            SearchIndexError,
            QAServiceError,
        ) as exc:
            self._send_error_json(getattr(exc, "status", 400), str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "处理请求时发生意外错误。", details=str(exc))

    def do_PATCH(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            if path.startswith("/api/annotations/"):
                annotation_id = path.removeprefix("/api/annotations/").strip("/")
                if not annotation_id or "/" in annotation_id:
                    raise AnnotationError("批注 ID 无效。", 400)
                body = self._read_json_body()
                current = ANNOTATIONS.get(annotation_id)
                library, _ = _get_library()
                data, _entry = library.read(str(current.get("article_uid") or ""))
                updated = ANNOTATIONS.update(annotation_id, body, data)
                self._send_json(200, {"annotation": updated})
                return
            if path == "/api/plan/preferences":
                body = self._read_json_body()
                preferences = PLAN.update_preferences(body)
                result = {
                    "preferences": preferences,
                }
                if body.get("rebuild_today"):
                    plan_result = _today_plan(
                        local_date=body.get("date") or "",
                        timezone_name=body.get("timezone") or "UTC",
                        rebuild=True,
                    )
                    result.update(plan_result)
                self._send_json(200, result)
                return
            if path == "/api/stats/weekly-goals":
                body = self._read_json_body()
                self._send_json(200, {"goals": WEEKLY.update_goals(body)})
                return
            if path.startswith("/api/state/articles/"):
                article_uid = path.removeprefix("/api/state/articles/").strip("/")
                if not article_uid or "/" in article_uid:
                    raise LearningStateError("无效的 article_uid。", 400)
                body = self._read_json_body()
                result = LEARNING_STATE.patch_article(article_uid, body)
                self._send_json(200, result)
                return
            raise LibraryError("接口不存在。", 404)
        except LearningStateError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            self._send_error_json(exc.status, str(exc))
        except WeeklyGuidanceError as exc:
            self._send_error_json(exc.status, str(exc))
        except AnnotationError as exc:
            self._send_error_json(exc.status, str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "处理请求时发生意外错误。", details=str(exc))

    def do_DELETE(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            if path.startswith("/api/secrets/keychain/"):
                model_id = path.removeprefix("/api/secrets/keychain/").strip("/")
                result = SECRET_STORE.delete(model_id)
                self._send_json(200, {"secret": result})
                return
            if path == "/api/analyze-jobs":
                cleared = JOBS.clear_finished()
                self._send_json(200, {"cleared": cleared})
                return
            if path.startswith("/api/qa/threads/"):
                thread_id = path.removeprefix("/api/qa/threads/").strip("/")
                if not thread_id or "/" in thread_id:
                    raise QAServiceError("问答会话 ID 无效。", 400)
                self._send_json(200, QA.delete_thread(thread_id))
                return
            if path.startswith("/api/annotations/"):
                annotation_id = path.removeprefix("/api/annotations/").strip("/")
                if not annotation_id or "/" in annotation_id:
                    raise AnnotationError("批注 ID 无效。", 400)
                self._send_json(200, ANNOTATIONS.delete(annotation_id))
                return
            if path.startswith("/api/notebook/items/"):
                term = urllib.parse.unquote(
                    path.removeprefix("/api/notebook/items/")
                ).strip("/")
                if not term:
                    raise LibraryError("缺少要移除的词汇。", 400)
                DATA_SAFETY.create_snapshot(
                    label="pre-notebook-delete",
                    include_articles=False,
                )
                self._send_json(200, NOTEBOOK.remove_item(term))
                return
            if path.startswith("/api/notebook/patterns/"):
                pattern_id = path.removeprefix("/api/notebook/patterns/").strip("/")
                if not pattern_id or "/" in pattern_id:
                    raise LibraryError("无效的句型 ID。", 400)
                DATA_SAFETY.create_snapshot(
                    label="pre-pattern-delete",
                    include_articles=False,
                )
                self._send_json(200, NOTEBOOK.remove_pattern(pattern_id))
                return
            prefix = "/api/articles/"
            if not path.startswith(prefix):
                raise LibraryError("接口不存在。", 404)
            article_id = path.removeprefix(prefix).strip("/")
            if not article_id or "/" in article_id:
                raise LibraryError("无效的文章 ID。", 400)
            library, _ = _get_library()
            DATA_SAFETY.create_snapshot(
                label="pre-article-delete",
                include_articles=False,
            )
            result = library.delete(article_id)
            self._send_json(200, result)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except NotebookError as exc:
            self._send_error_json(exc.status, str(exc))
        except AnnotationError as exc:
            self._send_error_json(exc.status, str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "移除文章时发生意外错误。", details=str(exc))

    def do_OPTIONS(self) -> None:
        if not self._guard_request():
            return
        self._send_error_json(403, "本地工作台不支持跨域请求。")

    def do_HEAD(self) -> None:
        """Support lightweight browser and proxy capability checks."""
        if not self._guard_request():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path == "/api/health":
                encoded = json.dumps(
                    {"ok": True, "renderer": RENDERER.skill_dir is not None},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self._common_headers()
                self.end_headers()
                return
            if path == "/api/dictionary.js":
                dictionary = RENDERER.dictionary_script
                if not dictionary:
                    raise LibraryError("未配置离线词典。", 404)
                size = dictionary.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript; charset=utf-8")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "public, max-age=3600")
                self._common_headers()
                self.end_headers()
                return
            relative = "index.html" if path in {"", "/"} else path.lstrip("/")
            if relative.startswith("assets/"):
                relative = relative.removeprefix("assets/")
            candidate = (WEB_ROOT / relative).resolve()
            if WEB_ROOT.resolve() not in candidate.parents and candidate != WEB_ROOT.resolve():
                raise LibraryError("无效的资源路径。", 404)
            if not candidate.is_file():
                raise LibraryError("页面或资源不存在。", 404)
            size = candidate.stat().st_size
            content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-cache")
            self._common_headers()
            self.end_headers()
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        # HTTPServer.server_bind resolves the local address with getfqdn(), which
        # can block for many seconds under macOS mDNS. A local-only workbench
        # does not need reverse DNS, so bind directly and fill the two fields
        # used by BaseHTTPRequestHandler.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the Periodical study workbench.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host; defaults to localhost only.")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port; defaults to 8765.")
    parser.add_argument("--open", action="store_true", help="Open the workbench in the default browser.")
    args = parser.parse_args()
    startup_library, startup_settings = _get_library()
    startup_library.refresh(force=True)
    try:
        DATA_SAFETY.ensure_daily_snapshot()
        DATA_SAFETY.prune_snapshots()
    except Exception as exc:
        print(f"Daily state snapshot skipped: {exc}", file=sys.stderr)
    _backfill_finished_exam()
    url = f"http://{args.host}:{args.port}"
    try:
        server = WorkbenchServer((args.host, args.port), WorkbenchHandler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        try:
            with urllib.request.urlopen(f"{url}/api/config", timeout=1.5) as response:
                running = json.loads(response.read().decode("utf-8"))
        except Exception:
            running = {}
        if running.get("app") == "Periodical Study Workbench":
            print(f"Periodical Study Workbench is already running: {url}")
            if args.open:
                webbrowser.open(url)
            return
        raise SystemExit(
            f"Port {args.port} is already used by another application. "
            f"Choose another port with --port."
        )
    print(f"Periodical Study Workbench: {url}")
    print(f"Study library: {startup_settings['library_dir']}")
    print(f"Skill: {RENDERER.skill_dir or 'not found'}")
    print("Press Ctrl+C to stop.")
    if args.open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping workbench.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
