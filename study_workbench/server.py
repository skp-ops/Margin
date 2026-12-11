#!/usr/bin/env python3
"""Composition root for the Periodical multi-study workbench.

Everything except process startup and service assembly lives in
``workbench/``. This module wires the context together, starts the HTTP
server, and opens the browser.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import socketserver
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from workbench.api.handler import WorkbenchHandler
from workbench.app.context import AppContext
from workbench.app.services import dictionary_index_path, get_library
from workbench.app.workspace import load_workspace_settings, make_library
from workbench.core.paths import (
    APP_DIR,
    BUNDLED_SKILL_DIR,
    DATA_ROOT,
    RUNTIME_PACKAGE_DIR,
    WORKSPACE_ROOT,
)
from workbench.core.persistence import UsageLedger
from workbench.jobs.analysis import AnalysisJobManager
from workbench.jobs.batches import BatchManager
from workbench.learner.plan import TodayPlanManager
from workbench.learner.profile import LearnerProfile
from workbench.learner.state import LearningStateStore
from workbench.learner.stats import StatsAggregator
from workbench.learner.weekly import WeeklyGuidance
from workbench.library.difficulty import DifficultyIndex
from workbench.library.exporter import DictionaryRegistry, HtmlExportService
from workbench.library.importer import ImportService
from workbench.library.index import ArticleIndex
from workbench.notes.annotations import AnnotationManager
from workbench.notes.notebook import Notebook
from workbench.platform.data_safety import DataSafetyManager
from workbench.platform.security import KeychainSecretStore, LocalRequestGuard
from workbench.qa.service import QAService
from workbench.render.renderer import SkillRenderer
from workbench.search.index import SearchIndex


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
REQUEST_GUARD = LocalRequestGuard()
SECRET_STORE = KeychainSecretStore()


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


def _dictionary_index_path_for_renderer(renderer: SkillRenderer) -> Path | None:
    return dictionary_index_path(SimpleNamespace(renderer=renderer))


def build_context() -> AppContext:
    """Assemble every runtime service into one explicit application context."""
    settings = load_workspace_settings()
    library = make_library(Path(settings["library_dir"]))
    usage_ledger = UsageLedger(DATA_ROOT / "usage" / "ledger.json")
    jobs = AnalysisJobManager(
        notify_callback=_desktop_notification,
        persist_path=DATA_ROOT / "jobs" / "jobs.json",
        usage_ledger=usage_ledger,
        checkpoints_root=DATA_ROOT / "jobs" / "segments",
    )
    renderer = SkillRenderer()
    dictionary_registry = DictionaryRegistry(
        DATA_ROOT,
        builtin_script=renderer.dictionary_script,
        builtin_index=_dictionary_index_path_for_renderer(renderer),
    )
    return AppContext(
        library=library,
        settings=settings,
        usage_ledger=usage_ledger,
        jobs=jobs,
        batches=BatchManager(jobs, DATA_ROOT / "batches"),
        profile=LearnerProfile(DATA_ROOT),
        difficulty=DifficultyIndex(DATA_ROOT),
        article_index=ArticleIndex(DATA_ROOT),
        search_index=SearchIndex(DATA_ROOT),
        notebook=Notebook(DATA_ROOT),
        annotations=AnnotationManager(DATA_ROOT),
        stats=StatsAggregator(DATA_ROOT),
        learning_state=LearningStateStore(DATA_ROOT),
        data_safety=DataSafetyManager(WORKSPACE_ROOT),
        import_service=ImportService(DATA_ROOT),
        dictionary_registry=dictionary_registry,
        html_export=HtmlExportService(
            DATA_ROOT,
            dictionary_registry,
            skill_dir=renderer.skill_dir,
        ),
        plan=TodayPlanManager(DATA_ROOT),
        weekly=WeeklyGuidance(DATA_ROOT),
        qa=QAService(DATA_ROOT, usage_ledger=usage_ledger),
        renderer=renderer,
        secret_store=SECRET_STORE,
        request_guard=REQUEST_GUARD,
        code_fingerprint=SERVER_CODE_FINGERPRINT,
        locks={
            "library": threading.RLock(),
            "budget": threading.RLock(),
        },
    )


CTX = build_context()


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, request_handler, ctx: AppContext | None = None):
        super().__init__(server_address, request_handler)
        self.ctx = ctx if ctx is not None else CTX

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
    startup_library, startup_settings = get_library(CTX)
    startup_library.refresh(force=True)
    try:
        CTX.data_safety.ensure_daily_snapshot()
        CTX.data_safety.prune_snapshots()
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
    print(f"Skill: {CTX.renderer.skill_dir or 'not found'}")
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
