"""Full-text search routes."""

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

def _get_search(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    if path == "/api/search":
        query = urllib.parse.parse_qs(parsed.query)
        library, _ = get_library(ctx)
        sync = sync_search_index(ctx, library)
        query_text = str((query.get("q") or [""])[0])
        limit = query_int((query.get("limit") or ["20"])[0], 20, 1, 50)
        result = ctx.search_index.search(
            query_text,
            content_type=str((query.get("type") or ["all"])[0]),
            source=str((query.get("source") or [""])[0]),
            year=str((query.get("year") or [""])[0]),
            reading_status=str((query.get("status") or query.get("reading_status") or [""])[0]),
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
            dictionary_result = live_dictionary_search_result(ctx, query_text)
            if dictionary_result:
                if result["type"] != "all":
                    result["groups"] = {key: [] for key in result["groups"]}
                result["results"].append(dictionary_result)
                result["results"].sort(
                    key=lambda row: (-int(row.get("match_rank") or 1), str(row.get("id") or ""))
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
        return json_response(200, result)
    if path == "/api/search/suggest":
        query = urllib.parse.parse_qs(parsed.query)
        library, _ = get_library(ctx)
        sync = sync_search_index(ctx, library)
        result = ctx.search_index.suggest(
            str((query.get("q") or [""])[0]),
            limit=query_int((query.get("limit") or ["8"])[0], 8, 1, 20),
        )
        result["sync"] = sync
        return json_response(200, result)
    if path == "/api/search/status":
        return json_response(200, ctx.search_index.health())

