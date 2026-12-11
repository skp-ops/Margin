"""Dictionary and HTML export routes."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

import workbench.api.static as static
import workbench.app.services as app_services
from workbench.app.context import AppContext
from workbench.app.services import (
    batch_budget_violations,
    enforce_budget,
    get_library,
    live_dictionary_search_result,
    query_int,
    reload_persistent_state_services,
    submission_chain,
    sync_search_index,
)
from workbench.app.workspace import configure_library
from workbench.api.http import Response, handled_response, json_response
from workbench.core.common import utc_date
from workbench.learner.dashboard import (
    article_with_difficulty,
    dashboard_overview,
    record_plan_task_completion,
    today_plan,
)
from workbench.learner.records import synced_article_records
from workbench.learner.retest_flow import retest_next, retest_submit
from workbench.learner.state import LearningStateError
from workbench.learner.xp import (
    apply_xp_events,
    xp_for_article_progress,
    xp_for_attempt_result,
    xp_for_sync_results,
)
from workbench.library.exporter import HtmlExportError
from workbench.library.importer import ImportServiceError
from workbench.library.store import LibraryError
from workbench.llm.client import (
    ModelError,
    analyze_article,
    judge_free_answer,
    normalize_model_chain,
    test_model,
)
from workbench.llm.prompts import PROMPT_VERSION
from workbench.notes.annotations import AnnotationError
from workbench.core.text import normalize_term
from workbench.notes.notebook import NotebookError
from workbench.platform.dictionary import find_headword
from workbench.platform.pickers import choose_directory, choose_file
from workbench.qa.service import QAServiceError

def _get_export(handler: Any, parsed: Any, path: str, ctx: Any) -> Response | None:
    if path == "/api/dictionaries":
        return json_response(
            200,
            {
                "builtin": ctx.dictionary_registry.builtin_info(),
                "dictionaries": ctx.dictionary_registry.list(),
            },
        )
    if path == "/api/export/html/options":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        if not article_uid:
            raise HtmlExportError("缺少 article_uid。", 400)
        library, _ = get_library(ctx)
        return json_response(200, ctx.html_export.options(article_uid, library))
    if path.startswith("/api/export/html/tasks/"):
        remainder = path.removeprefix("/api/export/html/tasks/").strip("/")
        if remainder.endswith("/download"):
            task_id = remainder.removesuffix("/download")
            if not task_id or "/" in task_id:
                raise HtmlExportError("导出任务 ID 无效。", 400)
            file_path, task = ctx.html_export.task_file(task_id)
            encoded = file_path.read_bytes()
            safe_ascii = task["filename"].encode("ascii", "ignore").decode("ascii")
            static.send_bytes(handler, 
                200,
                encoded,
                content_type="text/html; charset=utf-8",
                cache_control="no-store",
                extra_headers={
                    "Content-Disposition": (
                        f'attachment; filename="{safe_ascii}"; '
                        f"filename*=UTF-8''{urllib.parse.quote(task['filename'])}"
                    )
                },
            )
            return handled_response()
        if not remainder or "/" in remainder:
            raise HtmlExportError("导出任务 ID 无效。", 400)
        return json_response(200, {"task": ctx.html_export.task(remainder)})
    return None



