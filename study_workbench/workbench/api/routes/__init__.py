"""Route dispatch: one entry point per HTTP method.

Feature routes live in sibling submodules; this module only aggregates them
into the per-method dispatchers the handler calls.
"""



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

from workbench.api.routes.export import _get_export
from workbench.api.routes.jobs import _post_jobs_and_analyze
from workbench.api.routes.library import (
    _get_articles_and_library,
    _post_articles_and_imports,
)
from workbench.api.routes.learner import (
    _get_learning_and_stats,
    _get_profile,
    _post_learning_and_notebook,
    _post_profile,
    _public_xp,
)
from workbench.api.routes.qa import _get_qa_and_annotations, _post_qa_and_annotations
from workbench.api.routes.search import _get_search
from workbench.api.routes.system import _get_system_and_jobs, _post_system_and_data


def dispatch_get(handler: Any, parsed: Any, path: str, ctx: Any) -> Response | None:
    for fn in (
        _get_system_and_jobs,
        _get_articles_and_library,
        _get_learning_and_stats,
        _get_profile,
        _get_search,
        _get_export,
        _get_qa_and_annotations,
    ):
        response = fn(handler, parsed, path, ctx)
        if response is not None:
            return response
    return None


def dispatch_post(handler: Any, path: str, body: dict, ctx: Any) -> Response | None:
    for fn in (
        _post_system_and_data,
        _post_articles_and_imports,
        _post_jobs_and_analyze,
        _post_profile,
        _post_learning_and_notebook,
        _post_qa_and_annotations,
    ):
        response = fn(handler, path, body, ctx)
        if response is not None:
            return response
    return None


def dispatch_patch(handler: Any, path: str, ctx: AppContext) -> Response | None:
    if path.startswith("/api/annotations/"):
        annotation_id = path.removeprefix("/api/annotations/").strip("/")
        if not annotation_id or "/" in annotation_id:
            raise AnnotationError("批注 ID 无效。", 400)
        body = handler._read_json_body()
        current = ctx.annotations.get(annotation_id)
        library, _ = get_library(ctx)
        data, _entry = library.read(str(current.get("article_uid") or ""))
        updated = ctx.annotations.update(annotation_id, body, data)
        return json_response(200, {"annotation": updated})
    if path == "/api/plan/preferences":
        body = handler._read_json_body()
        preferences = ctx.plan.update_preferences(body)
        result: dict[str, Any] = {"preferences": preferences}
        if body.get("rebuild_today"):
            result.update(
                today_plan(ctx, 
                    local_date=body.get("date") or "",
                    timezone_name=body.get("timezone") or "UTC",
                    rebuild=True,
                )
            )
        return json_response(200, result)
    if path == "/api/stats/weekly-goals":
        body = handler._read_json_body()
        return json_response(200, {"goals": ctx.weekly.update_goals(body)})
    if path.startswith("/api/state/articles/"):
        article_uid = path.removeprefix("/api/state/articles/").strip("/")
        if not article_uid or "/" in article_uid:
            raise LearningStateError("无效的 article_uid。", 400)
        body = handler._read_json_body()
        patched = ctx.learning_state.patch_article(article_uid, body)
        xp = xp_for_article_progress(ctx, patched.get("progress") or {})
        return json_response(200, {**patched, "xp": _public_xp(xp)})
    return None



def dispatch_delete(handler: Any, path: str, ctx: AppContext) -> Response | None:
    if path.startswith("/api/secrets/keychain/"):
        model_id = path.removeprefix("/api/secrets/keychain/").strip("/")
        return json_response(200, {"secret": ctx.secret_store.delete(model_id)})
    if path == "/api/analyze-jobs":
        return json_response(200, {"cleared": ctx.jobs.clear_finished()})
    if path.startswith("/api/qa/threads/"):
        thread_id = path.removeprefix("/api/qa/threads/").strip("/")
        if not thread_id or "/" in thread_id:
            raise QAServiceError("问答会话 ID 无效。", 400)
        return json_response(200, ctx.qa.delete_thread(thread_id))
    if path.startswith("/api/annotations/"):
        annotation_id = path.removeprefix("/api/annotations/").strip("/")
        if not annotation_id or "/" in annotation_id:
            raise AnnotationError("批注 ID 无效。", 400)
        return json_response(200, ctx.annotations.delete(annotation_id))
    if path.startswith("/api/notebook/items/"):
        term = urllib.parse.unquote(path.removeprefix("/api/notebook/items/")).strip("/")
        if not term:
            raise LibraryError("缺少要移除的词汇。", 400)
        ctx.data_safety.create_snapshot(label="pre-notebook-delete", include_articles=False)
        return json_response(200, ctx.notebook.remove_item(term))
    if path.startswith("/api/notebook/patterns/"):
        pattern_id = path.removeprefix("/api/notebook/patterns/").strip("/")
        if not pattern_id or "/" in pattern_id:
            raise LibraryError("无效的句型 ID。", 400)
        ctx.data_safety.create_snapshot(label="pre-pattern-delete", include_articles=False)
        return json_response(200, ctx.notebook.remove_pattern(pattern_id))
    prefix = "/api/articles/"
    if path.startswith(prefix):
        article_id = path.removeprefix(prefix).strip("/")
        if not article_id or "/" in article_id:
            raise LibraryError("无效的文章 ID。", 400)
        library, _ = get_library(ctx)
        ctx.data_safety.create_snapshot(label="pre-article-delete", include_articles=False)
        return json_response(200, library.delete(article_id))
    return None

