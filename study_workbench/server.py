#!/usr/bin/env python3
"""Local web server for the Periodical multi-study workbench."""

from __future__ import annotations

import argparse
import errno
import hashlib
import html
import importlib.util
import json
import mimetypes
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
import webbrowser
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple

import workbench.api.routes as api_routes
import workbench.api.study_bridge as study_bridge
from workbench.core.common import utc_date, utc_now
from workbench.core.paths import (
    APP_DIR,
    BUNDLED_SKILL_DIR,
    DATA_ROOT,
    RUNTIME_PACKAGE_DIR,
    STUDY_DIR,
    WEB_ROOT,
    WORKSPACE_ROOT,
    WORKSPACE_SETTINGS_FILE,
)
from workbench.core.persistence import StateStorageError, UsageLedger
from workbench.jobs.analysis import AnalysisJobManager
from workbench.jobs.batches import BatchManager
from workbench.learner.levels import MAX_LEVEL, difficulty_factor, difficulty_fit, xp_for_level
from workbench.learner.plan import StudyPlanError, TodayPlanManager, build_plan_tasks
from workbench.learner.profile import (
    PLAN_BONUS_MIN_LEARNING_XP,
    XP_RULES,
    LearnerProfile,
    ProfileError,
)
from workbench.learner.retest import (
    RETEST_MIN_DAYS_AFTER_COMPLETION,
    RETEST_MIN_DAYS_BETWEEN,
    RetestError,
    build_questions as build_retest_questions,
    grade as grade_retest,
    public_questions as public_retest_questions,
)
from workbench.learner.state import LearningStateError, LearningStateStore
from workbench.learner.stats import StatsAggregator
from workbench.learner.weekly import WeeklyGuidance, WeeklyGuidanceError
from workbench.library.difficulty import DifficultyIndex
from workbench.library.exporter import DictionaryRegistry, HtmlExportError, HtmlExportService
from workbench.library.importer import ImportService, ImportServiceError
from workbench.library.index import ArticleIndex
from workbench.library.store import LibraryError, StudyLibrary
from workbench.llm.client import (
    ModelError,
    analyze_article,
    assign_exercise_paragraphs,
    estimate_article_request,
    judge_free_answer,
    normalize_model_chain,
    test_model,
)
from workbench.llm.prompts import PROMPT_VERSION
from workbench.notes.annotations import AnnotationError, AnnotationManager
from workbench.notes.notebook import Notebook, NotebookError
from workbench.platform.data_safety import DataSafetyError, DataSafetyManager
from workbench.platform.dictionary import find_headword
from workbench.platform.security import (
    KeychainSecretStore,
    LocalRequestGuard,
    SecretStoreError,
    SecurityError,
    hydrate_model_secrets,
)
from workbench.qa.service import QAService, QAServiceError
from workbench.search.index import SearchIndex, SearchIndexError

def _code_fingerprint() -> str:
    digest = hashlib.sha256()
    runtime_paths = list(APP_DIR.glob("*.py"))
    runtime_paths.extend(RUNTIME_PACKAGE_DIR.rglob("*.py"))
    runtime_paths.extend((BUNDLED_SKILL_DIR / "scripts").glob("*.py"))
    runtime_paths.extend((BUNDLED_SKILL_DIR / "assets").glob("*"))
    for path in sorted(runtime_paths):
        try:
            digest.update(path.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()


SERVER_CODE_FINGERPRINT = _code_fingerprint()
MAX_REQUEST_BYTES = 30 * 1024 * 1024
_LIBRARY_LOCK = threading.RLock()
_BUDGET_LOCK = threading.RLock()
REQUEST_GUARD = LocalRequestGuard()
SECRET_STORE = KeychainSecretStore()


def _locate_skill_dir() -> Path | None:
    """Return the renderer bundled with this checkout.

    Study rendering must not depend on a developer's Codex installation. The
    runtime is versioned with the workbench so downloaded projects behave the
    same on every machine.
    """
    try:
        required = (
            BUNDLED_SKILL_DIR / "scripts" / "generate_html.py",
            BUNDLED_SKILL_DIR / "assets" / "study.js",
            BUNDLED_SKILL_DIR / "assets" / "study.css",
        )
        if all(path.is_file() for path in required):
            return BUNDLED_SKILL_DIR.resolve()
    except OSError:
        pass
    return None


class SkillRenderer:
    """Render with the project-bundled study runtime without writing HTML files."""

    def __init__(self) -> None:
        self.skill_dir = _locate_skill_dir()
        self._module: Any = None
        self._lock = threading.Lock()
        self._render_cache: OrderedDict[tuple[str, int, int, str, str], str] = OrderedDict()
        self._render_cache_limit = 32
        self.error = ""
        if not self.skill_dir:
            self.error = "项目内置精读渲染器不完整。"

    @property
    def dictionary_script(self) -> Path | None:
        if not self.skill_dir:
            return None
        candidates = [
            self.skill_dir / "dict" / "柯林斯高阶英汉词典.mdx.browser-index.js",
            self.skill_dir / "dict" / "collins.sqlite.browser-index.js",
        ]
        for path in candidates:
            try:
                if path.exists():
                    return path
            except OSError:
                continue
        return None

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

    def get_cached(self, key: tuple[str, int, int, str, str]) -> str | None:
        with self._lock:
            cached = self._render_cache.get(key)
            if cached is not None:
                self._render_cache.move_to_end(key)
            return cached

    def put_cached(self, key: tuple[str, int, int, str, str], html_text: str) -> None:
        with self._lock:
            self._render_cache[key] = html_text
            self._render_cache.move_to_end(key)
            while len(self._render_cache) > self._render_cache_limit:
                self._render_cache.popitem(last=False)


def _make_library(library_dir: Path) -> StudyLibrary:
    return StudyLibrary(WORKSPACE_ROOT, library_dir)


def _load_workspace_settings() -> dict:
    default = {
        "library_dir": str(STUDY_DIR),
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
LIBRARY = _make_library(Path(_INITIAL_WORKSPACE_SETTINGS["library_dir"]))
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
        wrong_attempts=LEARNING_STATE.wrong_attempts(),
        force=force,
    )


def _reload_persistent_state_services() -> None:
    """Rebind state services after restoring files from a snapshot."""
    global USAGE_LEDGER, PROFILE, DIFFICULTY, ARTICLE_INDEX, SEARCH_INDEX
    global NOTEBOOK, ANNOTATIONS, STATS
    global LEARNING_STATE, PLAN, QA, IMPORT_SERVICE, WEEKLY
    global DICTIONARY_REGISTRY, HTML_EXPORT
    data_root = DATA_SAFETY.data_root
    USAGE_LEDGER = UsageLedger(data_root / "usage" / "ledger.json")
    JOBS._usage_ledger = USAGE_LEDGER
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


def _configure_library(raw_path: Any) -> tuple[StudyLibrary, dict]:
    global LIBRARY, WORKSPACE_SETTINGS
    path = _normalize_library_dir(raw_path)
    with _LIBRARY_LOCK:
        candidate = _make_library(path)
        candidate.refresh(force=True)
        settings = {
            "library_dir": str(path),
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


_CHOOSE_DIRECTORY_PROMPT = "选择外刊精读文章库"
_CHOOSE_FILE_PROMPT = "选择本地词典文件"
_CHOOSE_TIMEOUT_SECONDS = 300


class _PickerProvider(NamedTuple):
    """One native picker command candidate and its cancellation contract."""

    name: str
    command: list[str]
    canceled_returncodes: frozenset[int] = frozenset()


class _DialogResult(NamedTuple):
    """Classified outcome of running a single native picker command."""

    status: str  # selected | canceled | unavailable | error | timeout
    path: str | None = None
    detail: str = ""


def _picker_prompt(kind: str) -> str:
    return _CHOOSE_FILE_PROMPT if kind == "file" else _CHOOSE_DIRECTORY_PROMPT


def _picker_subject(kind: str) -> str:
    return "文件" if kind == "file" else "文件夹"


def _picker_action(kind: str) -> str:
    return "无法打开文件选择器" if kind == "file" else "无法打开文件夹选择器"


def _parse_picker_stdout(raw: bytes | bytearray | str | None) -> str | None:
    """Decode picker stdout as UTF-8 and return the selected path.

    Native dialogs print exactly one path; empty output means the user
    canceled. Decoding the raw bytes as UTF-8 keeps Chinese paths intact even
    when the Windows console code page is not UTF-8.
    """
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    text = text.lstrip("\ufeff").strip()
    return text or None


def _picker_detail(raw: bytes | bytearray | str | None, limit: int = 240) -> str:
    """Turn stderr / unexpected output into a short one-line diagnostic."""
    text = " ".join((_parse_picker_stdout(raw) or "").split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _macos_picker_command(kind: str) -> list[str]:
    verb = "choose file" if kind == "file" else "choose folder"
    script = f'POSIX path of ({verb} with prompt "{_picker_prompt(kind)}")'
    return ["osascript", "-e", script]


def _windows_picker_script(kind: str) -> str:
    """PowerShell (STA) script that shows a WinForms dialog and prints the path.

    Only the selected path is written to stdout, encoded as UTF-8; cancelling
    prints nothing and exits 0. Failures exit non-zero so the caller can fall
    back to tkinter.
    """
    prompt = _picker_prompt(kind)
    if kind == "file":
        dialog_lines = [
            "$dialog = New-Object System.Windows.Forms.OpenFileDialog",
            f"$dialog.Title = '{prompt}'",
            "$dialog.CheckFileExists = $true",
            "$dialog.Multiselect = $false",
            "$dialog.RestoreDirectory = $true",
        ]
        selected_expression = "$dialog.FileName"
    else:
        dialog_lines = [
            "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog",
            f"$dialog.Description = '{prompt}'",
            "$dialog.ShowNewFolderButton = $true",
        ]
        selected_expression = "$dialog.SelectedPath"
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "try {",
        "    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "    Add-Type -AssemblyName System.Windows.Forms",
    ]
    lines.extend(f"    {line}" for line in dialog_lines)
    lines.extend(
        [
            "    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {",
            f"        [Console]::Out.WriteLine({selected_expression})",
            "    }",
            "} catch {",
            "    [Console]::Error.WriteLine($_.Exception.Message)",
            "    exit 1",
            "}",
        ]
    )
    return "\n".join(lines)


def _windows_powershell_picker_command(powershell: str, kind: str) -> list[str]:
    return [powershell, "-NoProfile", "-STA", "-Command", _windows_picker_script(kind)]


_TKINTER_PICKER_SCRIPT = """\
import sys
import tkinter as tk
from tkinter import filedialog


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass
    path = filedialog.{dialog}({options})
    root.destroy()
    if path:
        stream = getattr(sys.stdout, "buffer", None)
        if stream is not None:
            stream.write(path.encode("utf-8"))
            stream.flush()
        else:
            sys.stdout.write(path)


main()
"""


def _tkinter_picker_command(kind: str) -> list[str]:
    dialog = "askopenfilename" if kind == "file" else "askdirectory"
    script = _TKINTER_PICKER_SCRIPT.format(
        dialog=dialog,
        options=f"title={_picker_prompt(kind)!r}",
    )
    return [sys.executable, "-c", script]


def _zenity_picker_command(zenity: str, kind: str) -> list[str]:
    command = [zenity, "--file-selection", "--title", _picker_prompt(kind)]
    if kind == "directory":
        command.append("--directory")
    return command


def _kdialog_picker_command(kdialog: str, kind: str) -> list[str]:
    option = "--getopenfilename" if kind == "file" else "--getexistingdirectory"
    return [kdialog, option, "--title", _picker_prompt(kind)]


def _powershell_executable() -> str | None:
    for candidate in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def _picker_providers(kind: str) -> list[_PickerProvider]:
    """Ordered native picker candidates for the current platform.

    macOS keeps the historical osascript prompt; Windows prefers PowerShell
    WinForms and falls back to tkinter; other platforms try zenity, kdialog and
    finally tkinter.
    """
    if sys.platform == "darwin":
        return [
            _PickerProvider(
                "osascript",
                _macos_picker_command(kind),
                frozenset({1}),
            )
        ]
    providers: list[_PickerProvider] = []
    if sys.platform == "win32":
        powershell = _powershell_executable()
        if powershell:
            providers.append(
                _PickerProvider(
                    "Windows PowerShell",
                    _windows_powershell_picker_command(powershell, kind),
                )
            )
    else:
        zenity = shutil.which("zenity")
        if zenity:
            providers.append(
                _PickerProvider(
                    "zenity",
                    _zenity_picker_command(zenity, kind),
                    frozenset({1}),
                )
            )
        kdialog = shutil.which("kdialog")
        if kdialog:
            providers.append(
                _PickerProvider(
                    "kdialog",
                    _kdialog_picker_command(kdialog, kind),
                    frozenset({1}),
                )
            )
    providers.append(_PickerProvider("tkinter", _tkinter_picker_command(kind)))
    return providers


def _dialog_creation_flags() -> int:
    if sys.platform != "win32":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


def _run_picker_command(
    provider: _PickerProvider,
    *,
    timeout: int = _CHOOSE_TIMEOUT_SECONDS,
) -> _DialogResult:
    """Run one native picker command and classify what happened.

    This is the only subprocess boundary for dialogs, so tests can patch
    ``subprocess.run`` without ever opening a real GUI.
    """
    try:
        completed = subprocess.run(
            provider.command,
            check=False,
            capture_output=True,
            timeout=timeout,
            creationflags=_dialog_creation_flags(),
        )
    except subprocess.TimeoutExpired:
        return _DialogResult("timeout", detail=f"{provider.name}响应超时（{timeout} 秒）")
    except (FileNotFoundError, OSError) as exc:
        return _DialogResult("unavailable", detail=f"{provider.name}不可用：{exc}")
    except Exception as exc:  # noqa: BLE001 - a dialog must never crash the HTTP thread
        return _DialogResult(
            "error",
            detail=f"{provider.name}启动失败：{type(exc).__name__}: {exc}",
        )
    returncode = int(getattr(completed, "returncode", 0) or 0)
    if returncode in provider.canceled_returncodes:
        return _DialogResult("canceled")
    if returncode != 0:
        detail = _picker_detail(getattr(completed, "stderr", b""))
        suffix = f"：{detail}" if detail else ""
        return _DialogResult(
            "error",
            detail=f"{provider.name}退出码 {returncode}{suffix}",
        )
    path = _parse_picker_stdout(getattr(completed, "stdout", b""))
    if not path:
        return _DialogResult("canceled")
    return _DialogResult("selected", path=path)


def _choose_native_path(kind: str) -> str | None:
    """Open the platform native picker and return the selected path.

    ``None`` means the user canceled. When every candidate fails, a
    user-facing Chinese ``LibraryError`` is raised instead of a bare exception.
    """
    action = _picker_action(kind)
    errors: list[str] = []
    unavailable: list[str] = []
    for provider in _picker_providers(kind):
        result = _run_picker_command(provider)
        if result.status == "selected":
            return result.path
        if result.status == "canceled":
            return None
        if result.status == "timeout":
            raise LibraryError(
                f"{action}：{result.detail}。请重试，或手动填写绝对路径。",
                500,
            )
        if result.status == "unavailable":
            if result.detail:
                unavailable.append(result.detail)
            continue
        if result.detail:
            errors.append(result.detail)
    if errors:
        raise LibraryError(
            f"{action}：{'；'.join(errors)}。请重试，或在设置中手动填写绝对路径。",
            500,
        )
    platform_note = sys.platform
    if unavailable:
        platform_note = f"{platform_note}，{'；'.join(unavailable)}"
    raise LibraryError(
        f"当前系统没有可用的{_picker_subject(kind)}选择器（{platform_note}）："
        "请直接在设置中手动填写绝对路径。",
        400,
    )


def _choose_directory() -> str | None:
    """Ask the OS for a directory; returns None when the user cancels."""
    return _choose_native_path("directory")


def _choose_file() -> str | None:
    """Ask the OS for a file; returns None when the user cancels."""
    return _choose_native_path("file")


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
                    "writing_alt": item.get("writing_alt") if isinstance(item.get("writing_alt"), dict) else {},
                    "spoken_alt": item.get("spoken_alt") if isinstance(item.get("spoken_alt"), dict) else {},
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
  var vocabMap = Object.create(null);
  var patternMap = Object.create(null);
  for (var vi = 0; vi < items.length; vi++) {{
    if (!vocabMap[items[vi].term]) vocabMap[items[vi].term] = items[vi];
  }}
  for (var pi = 0; pi < patterns.length; pi++) {{
    if (!patternMap[patterns[pi].pattern]) patternMap[patterns[pi].pattern] = patterns[pi];
  }}
  var attachScheduled = false;
  var attach = function () {{
    attachScheduled = false;
    document.querySelectorAll('.reading-card, .analysis-card').forEach(function (card) {{
      if (card.getAttribute('aria-keyshortcuts')) return;
      card.setAttribute('aria-keyshortcuts', 'Alt+Shift+K');
      card.setAttribute('aria-description', '选中英文后按 Alt+Shift+K 打开收藏菜单。');
    }});
    document.querySelectorAll('.analysis-card[data-kind^="vocab-"]').forEach(function (card) {{
      if (card.getAttribute('data-collect-bound')) return;
      var termEl = card.querySelector('.analysis-term');
      if (!termEl) return;
      var term = (termEl.textContent || '').trim();
      var item = vocabMap[term] || null;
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
            writing_alt: item.writing_alt,
            spoken_alt: item.spoken_alt,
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
      var patternItem = patternMap[title] || null;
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
    var observer = new MutationObserver(function (mutations) {{
      if (attachScheduled) return;
      for (var mi = 0; mi < mutations.length; mi++) {{
        var added = mutations[mi].addedNodes;
        for (var ni = 0; ni < added.length; ni++) {{
          var node = added[ni];
          if (node.nodeType === 1 && (node.matches('.analysis-card, .reading-card') || node.querySelector('.analysis-card, .reading-card'))) {{
            attachScheduled = true;
            window.requestAnimationFrame(attach);
            return;
          }}
        }}
      }}
    }});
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
  font: inherit; font-size: 11px; cursor: pointer; border: 1px solid var(--line, #ddd9cf);
  background: var(--surface-raised, #fcfbf7); color: var(--ink-soft, #3e485d); border-radius: 8px; padding: 3px 8px;
}}
.collect-vocab-button.collected {{
  background: var(--gold-soft, #f6ead1);
  color: var(--gold, #7a5412);
  border-color: color-mix(in srgb, var(--gold, #94601a) 35%, var(--line, #ddd9cf));
}}
.collect-menu {{
  position: fixed; z-index: 9999; min-width: 210px;
  background: var(--surface-raised, #fcfbf7); border: 1px solid var(--line-strong, #ddd9cf); border-radius: 10px;
  box-shadow: 0 12px 30px rgba(13, 20, 34, 0.22); padding: 5px;
}}
.collect-menu button {{
  display: block; width: 100%; text-align: left; font: inherit; font-size: 12px;
  color: var(--ink, #182238); background: transparent; border: 0; border-radius: 7px;
  padding: 9px 11px; cursor: pointer;
}}
.collect-menu button:hover,
.collect-menu button:focus-visible {{
  background: var(--surface-soft, #f0ece2);
  outline: 2px solid var(--teal, #2d6f61);
  outline-offset: -2px;
}}
.collect-vocab-button:focus-visible {{
  outline: 2px solid var(--teal, #2d6f61);
  outline-offset: 2px;
}}
</style>
"""
    if "</body>" in study_html:
        return study_html.replace("</body>", script + "</body>", 1)
    return study_html + script


def _inject_annotation_bridge(study_html: str, entry: dict) -> str:
    """Add selection capture and non-destructive range highlighting to study HTML."""
    return study_bridge.inject_annotation_bridge(study_html, entry)


def _inject_stable_study_storage(study_html: str, data: dict, entry: dict) -> str:
    """Point the rendered study page at an article UID and migrate old keys."""
    return study_bridge.inject_stable_study_storage(study_html, data, entry)


def _article_difficulty(article_uid: str) -> dict:
    """Cached difficulty score and title for one article id or uid."""
    entry = ARTICLE_INDEX.get(article_uid) or {}
    difficulty = entry.get("difficulty_data")
    if not isinstance(difficulty, dict):
        difficulty = DIFFICULTY.get(article_uid) or {}
    return {
        "score": float(difficulty.get("score") or 0.0),
        "title": str(entry.get("title") or ""),
    }


def _recommended_articles(
    library: StudyLibrary,
    limit: int = 4,
    *,
    entries: list[dict] | None = None,
) -> list[dict]:
    """Articles at or slightly above the learner's estimated ability."""
    entries = entries if entries is not None else _synced_article_records(library)
    ability = PROFILE.ability()
    target_score = ability * 1.05
    scored = []
    for entry in entries:
        if entry.get("word_count", 0) < 120:
            continue
        difficulty = entry.get("difficulty_data") or {}
        score = float(difficulty.get("score") or 0.0)
        fit = difficulty_fit(score, ability)
        if fit == "below" or score > ability * 1.4:
            continue
        scored.append(
            {
                "id": entry.get("id"),
                "title": entry.get("title") or "",
                "source": entry.get("source") or "",
                "difficulty_score": round(score, 1),
                "difficulty_fit": fit,
                "word_count": entry.get("word_count") or 0,
                "paragraph_count": entry.get("paragraph_count") or 0,
                "analysis_depth": entry.get("analysis_depth") or "standard",
            }
        )
    scored.sort(
        key=lambda item: (
            abs(float(item.get("difficulty_score") or 0) - target_score),
            -(float(item.get("difficulty_score") or 0)),
        )
    )
    return scored[: max(0, int(limit))]


def _article_with_difficulty(entry: dict, library: StudyLibrary) -> dict:
    """Attach the cached article difficulty and how it fits the learner."""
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
    score = round(float((difficulty or {}).get("score") or 0), 1)
    result.update(
        {
            "difficulty_score": score,
            "difficulty_fit": difficulty_fit(score, PROFILE.ability()),
        }
    )
    return result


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


# ---------------------------------------------------------------- XP engine

ARTICLE_COMPLETION_READING = 95.0
# Share of an article's exercises that must be attempted for it to count as
# finished. Not 100%: long articles include open-ended items learners skip.
ARTICLE_COMPLETION_PRACTICE_PERCENT = 80
REREAD_MIN_DAYS = 7


def _parse_iso(value: Any) -> datetime | None:
    try:
        text = str(value or "")
        if not text:
            return None
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _xp_context() -> dict:
    summary = NOTEBOOK.summary()
    return {
        "streak_days": int(STATS.streak() or 0),
        "notebook_items": int(summary.get("items") or 0),
        "notebook_patterns": int(summary.get("patterns") or 0),
    }


def _completion_requirements_met(article_uid: str) -> tuple[bool, dict]:
    """Whether an article counts as finished, plus its attempt summary."""
    progress = LEARNING_STATE.article_progress(article_uid) or {}
    summary = LEARNING_STATE.attempt_summary(article_uid)
    entry = ARTICLE_INDEX.get(article_uid) or {}
    total = max(
        int(progress.get("practice_total") or 0),
        int(entry.get("exercise_count") or 0),
    )
    required = (
        (total * ARTICLE_COMPLETION_PRACTICE_PERCENT + 99) // 100 if total else 0
    )
    reading = float(progress.get("reading_percent") or 0)
    return reading >= ARTICLE_COMPLETION_READING and summary["attempted"] >= required, summary


def _backfill_completed_articles() -> None:
    """Record articles finished before XP existed, without paying for them."""
    if not PROFILE.needs_progress_backfill():
        return
    progress_map = LEARNING_STATE.bootstrap(recent_limit=1)["progress"]
    updates = []
    for uid, progress in progress_map.items():
        try:
            done, _summary = _completion_requirements_met(str(uid))
        except LearningStateError:
            continue
        if not done:
            continue
        completed_at = str(
            (progress or {}).get("last_studied_at")
            or (progress or {}).get("updated_at")
            or utc_now()
        )
        updates.append({"uid": str(uid), "completed_at": completed_at, "backfilled": True})
    PROFILE.apply_events([], article_updates=updates)
    PROFILE.mark_progress_backfilled()


def _collect_completion_xp(
    article_uid: str,
    events: list[dict],
    article_updates: list[dict],
    checked: set[str] | None = None,
) -> None:
    if checked is not None:
        if article_uid in checked:
            return
        checked.add(article_uid)
    if PROFILE.article_completed(article_uid):
        return
    try:
        done, summary = _completion_requirements_met(article_uid)
    except LearningStateError:
        return
    if not done:
        return
    info = _article_difficulty(article_uid)
    ability = PROFILE.ability()
    fit = difficulty_fit(info["score"], ability)
    amount = int(round(XP_RULES["article_complete"]["xp"] * difficulty_factor(info["score"], ability)))
    title = info["title"] or "精读文章"
    events.append(
        {
            "key": f"article:{article_uid}:complete",
            "source": "article_complete",
            "amount": amount,
            "label": f"完成精读《{title}》",
        }
    )
    update: dict[str, Any] = {"uid": article_uid, "completed_at": utc_now()}
    if summary["choice_attempted"]:
        update["ability"] = {
            "score": info["score"],
            "accuracy": summary["choice_first_correct"] / summary["choice_attempted"],
        }
    article_updates.append(update)
    if fit == "above":
        events.append(
            {"key": f"hard:{article_uid}", "source": "hard_article", "label": title}
        )


def _collect_attempt_xp(
    event: dict,
    result: dict,
    events: list[dict],
    article_updates: list[dict],
    checked: set[str] | None = None,
) -> None:
    article_uid = str(event.get("article_uid") or "")
    exercise_id = str(event.get("exercise_id") or "")
    if not article_uid or not exercise_id:
        return
    if str(event.get("source") or "") == "retest":
        return
    if event.get("exercise_type") == "choice" and event.get("correct") is True:
        if result.get("first_attempt"):
            events.append(
                {
                    "key": f"exercise:{article_uid}:{exercise_id}",
                    "source": "exercise_first_correct",
                }
            )
        elif result.get("previously_wrong"):
            events.append(
                {
                    "key": f"redo:{article_uid}:{exercise_id}",
                    "source": "redo_correct",
                }
            )
    state = PROFILE.article_state(article_uid)
    if state and state.get("completed_at"):
        last = _parse_iso(state.get("last_reread_at") or state.get("completed_at"))
        if last is None or datetime.now(timezone.utc) - last >= timedelta(days=REREAD_MIN_DAYS):
            events.append(
                {
                    "key": f"reread:{article_uid}:{utc_date()}",
                    "source": "reread",
                    "label": f"间隔重读《{_article_difficulty(article_uid)['title'] or '精读文章'}》",
                }
            )
            article_updates.append({"uid": article_uid, "last_reread_at": utc_now()})
    _collect_completion_xp(article_uid, events, article_updates, checked)


def _plan_bonus_pending(local_dates: list[str] | None = None) -> bool:
    """True when today's plan is done but real learning XP is still missing."""
    for day in {utc_date(), *(local_dates or [])}:
        if not day:
            continue
        try:
            plan = PLAN.today(day)
        except StudyPlanError:
            continue
        if not plan or plan.get("status") != "completed":
            continue
        if (
            max(PROFILE.learning_xp(utc_date()), PROFILE.learning_xp(day))
            < PLAN_BONUS_MIN_LEARNING_XP
        ):
            return True
    return False


def _apply_xp_events(
    events: list[dict],
    *,
    article_updates: list[dict] | None = None,
    local_dates: list[str] | None = None,
) -> dict:
    """Apply XP events, then the daily-plan bonus, and report the outcome."""
    events = [event for event in events if isinstance(event, dict)]
    if PROFILE.needs_progress_backfill():
        _backfill_completed_articles()
    if not any(event.get("source") == "plan_complete" for event in events):
        for day in {utc_date(), *(local_dates or [])}:
            if not day:
                continue
            try:
                plan = PLAN.today(day)
            except StudyPlanError:
                continue
            if not plan or plan.get("status") != "completed":
                continue
            if (
                max(PROFILE.learning_xp(utc_date()), PROFILE.learning_xp(day))
                < PLAN_BONUS_MIN_LEARNING_XP
            ):
                continue
            events.append(
                {
                    "key": f"plan:{plan.get('session_id')}",
                    "source": "plan_complete",
                }
            )
            break
    if not events and not article_updates:
        return {
            "changed": False,
            "awards": [],
            "achievements": [],
            "level_ups": [],
            "plan_bonus_pending": _plan_bonus_pending(local_dates),
        }
    result = PROFILE.apply_events(
        events,
        context=_xp_context(),
        article_updates=article_updates,
    )
    result["changed"] = bool(
        result["awards"] or result["achievements"] or result["level_ups"]
    )
    result["plan_bonus_pending"] = _plan_bonus_pending(local_dates)
    return result


def _xp_for_sync_results(results: list[dict]) -> dict:
    """Turn learning-state sync results into XP events."""
    events: list[dict] = []
    article_updates: list[dict] = []
    local_dates: list[str] = []
    checked: set[str] = set()
    for result in results:
        if not isinstance(result, dict) or not result.get("ok"):
            continue
        payload = result.get("result") or {}
        if result.get("type") == "attempt":
            event = payload.get("event") or {}
            _collect_attempt_xp(event, payload, events, article_updates, checked)
            if event.get("local_date"):
                local_dates.append(str(event["local_date"]))
        elif result.get("type") == "article_progress":
            progress = payload.get("progress") or {}
            article_uid = str(progress.get("article_uid") or "")
            if article_uid:
                _collect_completion_xp(article_uid, events, article_updates, checked)
    return _apply_xp_events(
        events, article_updates=article_updates, local_dates=local_dates
    )


def _xp_for_attempt_result(result: dict) -> dict:
    events: list[dict] = []
    article_updates: list[dict] = []
    event = (result or {}).get("event") or {}
    _collect_attempt_xp(event, result or {}, events, article_updates)
    local_dates = [str(event["local_date"])] if event.get("local_date") else []
    return _apply_xp_events(
        events, article_updates=article_updates, local_dates=local_dates
    )


def _xp_for_article_progress(progress: dict) -> dict:
    events: list[dict] = []
    article_updates: list[dict] = []
    article_uid = str((progress or {}).get("article_uid") or "")
    if article_uid:
        _collect_completion_xp(article_uid, events, article_updates)
    return _apply_xp_events(events, article_updates=article_updates)


def _retest_candidates() -> list[tuple[str, datetime]]:
    """Articles due for a re-test: 7 days after completion, then every 30 days."""
    now = datetime.now(timezone.utc)
    rows: list[tuple[str, datetime]] = []
    for uid, state in PROFILE.completed_articles().items():
        completed_at = _parse_iso(state.get("completed_at"))
        if completed_at is None:
            continue
        last_retest = _parse_iso(state.get("last_retest_at"))
        if last_retest is None:
            if now - completed_at < timedelta(days=RETEST_MIN_DAYS_AFTER_COMPLETION):
                continue
            last = completed_at
        else:
            if now - last_retest < timedelta(days=RETEST_MIN_DAYS_BETWEEN):
                continue
            last = last_retest
        rows.append((uid, last))
    rows.sort(key=lambda item: item[1])
    return rows


def _retest_next() -> dict:
    """Next delayed re-test quiz, without the answer key."""
    candidates = _retest_candidates()
    library, _ = _get_library()
    for uid, _last in candidates:
        try:
            data, entry = library.read(uid)
        except (LibraryError, OSError):
            continue
        questions = build_retest_questions(data)
        if not questions:
            continue
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        return {
            "eligible": len(candidates),
            "quiz": {
                "article_uid": uid,
                "title": str(
                    entry.get("title")
                    or meta.get("title_cn")
                    or meta.get("title_en")
                    or "精读文章"
                ),
                "questions": public_retest_questions(questions),
            },
        }
    return {
        "eligible": len(candidates),
        "quiz": None,
        "message": (
            "还没有可复测的文章。完成一篇精读 7 天后，它的练习会出现在这里。"
            if not candidates
            else "可复测的文章暂时无法读取，请稍后再试。"
        ),
    }


def _retest_submit(body: dict) -> dict:
    """Grade a re-test, record the attempts, and pay XP for correct answers."""
    article_uid = str(body.get("article_uid") or "").strip()
    if not article_uid:
        raise RetestError("缺少要复测的文章。", 400)
    library, _ = _get_library()
    data, _entry = library.read(article_uid)
    results = grade_retest(data, body.get("answers"))
    timezone_name = str(body.get("timezone") or "UTC")
    occurred_at = utc_now()
    today = utc_date()
    events: list[dict] = []
    for row in results:
        LEARNING_STATE.record_attempt(
            {
                "op_id": uuid.uuid4().hex,
                "article_uid": article_uid,
                "exercise_id": row["exercise_id"],
                "exercise_type": "choice",
                "correct": bool(row["correct"]),
                "prompt": row["prompt"],
                "occurred_at": occurred_at,
                "timezone": timezone_name,
                "source": "retest",
            }
        )
        if row["correct"]:
            events.append(
                {
                    "key": f"retest:{article_uid}:{row['exercise_id']}:{today}",
                    "source": "retest_correct",
                }
            )
    events.append(
        {"key": f"retest:{article_uid}:{today}", "source": "retest", "label": "完成记忆复测"}
    )
    xp = _apply_xp_events(
        events, article_updates=[{"uid": article_uid, "last_retest_at": occurred_at}]
    )
    return {
        "article_uid": article_uid,
        "results": results,
        "correct": sum(1 for row in results if row["correct"]),
        "total": len(results),
        "xp": xp,
    }


def _dashboard_overview() -> dict:
    profile = PROFILE.view()
    notebook_summary = NOTEBOOK.summary()
    series = STATS.series(30)
    last_7 = series[-7:]
    review_queue, due_count = NOTEBOOK.review_queue(8)
    library, _ = _get_library()
    entries = _synced_article_records(library)
    return {
        "level": profile["level"],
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
        },
        "profile": {
            "xp": profile["xp"],
            "ability": profile["ability"],
            "recommended_depth": profile["recommended_depth"],
            "today": profile["today"],
            "achievements": profile["achievements"],
            "rules": profile["rules"],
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
        self._send_bytes(
            status,
            content.encode("utf-8"),
            content_type="text/html; charset=utf-8",
        )

    def _send_bytes(
        self,
        status: int,
        encoded: bytes,
        *,
        content_type: str,
        cache_control: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", cache_control)
        self._common_headers()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(encoded)

    def _send_download_text(
        self,
        content: str,
        *,
        content_type: str,
        filename: str,
    ) -> None:
        safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "download.txt"
        self._send_bytes(
            200,
            content.encode("utf-8"),
            content_type=content_type,
            extra_headers={
                "Content-Disposition": (
                    f"attachment; filename=\"{safe_ascii}\"; "
                    f"filename*=UTF-8''{urllib.parse.quote(filename)}"
                )
            },
        )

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
            "workspace_root": str(WORKSPACE_ROOT),
            "scan_roots": [
                str(path)
                for path in [Path(settings["library_dir"])]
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
            "levels": {
                "max_level": MAX_LEVEL,
                "xp_for_level": {
                    str(level): xp_for_level(level)
                    for level in (1, 2, 3, 5, 10, 20, 50, 100, 200, 500, MAX_LEVEL)
                },
            },
            "batch_dir": str(DATA_ROOT / "batches"),
            "job_persistence": str(DATA_ROOT / "jobs" / "jobs.json"),
        }

    def _send_study_html(self, article_id: str) -> None:
        library, _ = _get_library()
        data, entry = library.read(article_id)
        cache_key = (
            str(entry.get("article_uid") or entry.get("id") or article_id),
            int(entry.get("file_mtime_ns") or 0),
            int(entry.get("file_size") or 0),
            str(entry.get("content_hash") or ""),
            str(RENDERER.skill_dir or ""),
        )
        cached = RENDERER.get_cached(cache_key)
        if cached is not None:
            self._send_html(cached)
            return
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
            <p>请重新下载完整项目，确认 <code>study_workbench/skill/english-periodical-study</code> 未被删除。</p></body></html>"""
            self._send_html(fallback, 503)
            return
        study_html = _inject_stable_study_storage(study_html, data, entry)
        study_html = _inject_notebook_collector(
            study_html,
            data,
            str(entry.get("id") or article_id),
        )
        study_html = _inject_annotation_bridge(study_html, entry)
        RENDERER.put_cached(cache_key, study_html)
        self._send_html(study_html)

    def do_GET(self) -> None:
        if not self._guard_request():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path.startswith("/api/") and api_routes.dispatch_get(
                self,
                parsed,
                path,
                sys.modules[__name__],
            ):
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
            ProfileError,
            RetestError,
            NotebookError,
            AnnotationError,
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
            if api_routes.dispatch_post(
                self,
                path,
                body,
                sys.modules[__name__],
            ):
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
            ProfileError,
            RetestError,
            NotebookError,
            AnnotationError,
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
            if api_routes.dispatch_patch(
                self,
                path,
                sys.modules[__name__],
            ):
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
            if api_routes.dispatch_delete(
                self,
                path,
                sys.modules[__name__],
            ):
                return
            raise LibraryError("接口不存在。", 404)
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
