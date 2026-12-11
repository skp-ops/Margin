"""Grounded Q&A and annotation routes."""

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
from workbench.core.common import utc_date, utc_now
from workbench.learner.dashboard import (
    article_with_difficulty,
    dashboard_overview,
    record_plan_task_completion,
    today_plan,
)
from workbench.learner.records import synced_article_records
from workbench.learner.achievements import is_long_sentence
from workbench.learner.retest_flow import retest_next, retest_submit
from workbench.learner.state import LearningStateError
from workbench.learner.xp import (
    apply_xp_events,
    xp_for_article_progress,
    xp_for_attempt_result,
    xp_for_sync_results,
)
from workbench.api.routes.learner import _public_xp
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

def _get_qa_and_annotations(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    if path == "/api/qa/thread":
        query = urllib.parse.parse_qs(parsed.query)
        thread_id = str((query.get("thread_id") or [""])[0]).strip()
        return json_response(200, {"thread": ctx.qa.thread(thread_id)})
    if path == "/api/qa/history":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        limit = query_int((query.get("limit") or ["100"])[0], 100, 1, 200)
        offset = query_int((query.get("offset") or ["0"])[0], 0, 0, 1_000_000)
        return json_response(
            200,
            ctx.qa.history_page(article_uid, limit=limit, offset=offset),
        )
    if path == "/api/annotations":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        if not article_uid:
            raise AnnotationError("缺少 article_uid。", 400)
        library, _ = get_library(ctx)
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        rows = ctx.annotations.list_for_article(canonical_uid, data)
        return json_response(200, {"article_uid": canonical_uid, "annotations": rows, "count": len(rows)})
    if path == "/api/annotations/all":
        rows = ctx.annotations.all()
        query = urllib.parse.parse_qs(parsed.query)
        total = len(rows)
        offset = query_int((query.get("offset") or ["0"])[0], 0, 0, 1_000_000)
        limit = (
            query_int((query.get("limit") or ["200"])[0], 200, 1, 200)
            if query.get("limit")
            else None
        )
        page = rows[offset : offset + limit] if limit else rows[offset:]
        return json_response(
            200,
            {
                "annotations": page,
                "count": len(page),
                "total": total,
                "limit": limit,
                "offset": offset,
            },
        )
    if path == "/api/annotations/export":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        if not article_uid:
            raise AnnotationError("缺少 article_uid。", 400)
        library, _ = get_library(ctx)
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        markdown = ctx.annotations.export_markdown(canonical_uid, data)
        static.send_download_text(handler, 
            markdown,
            content_type="text/markdown; charset=utf-8",
            filename=f"annotations-{canonical_uid}.md",
        )
        return handled_response()
    return None



def _post_qa_and_annotations(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
    if path == "/api/qa":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise QAServiceError("缺少 article_uid。", 400)
        raw_chain = body.get("models") or body.get("model_chain") or body.get("api")
        if not raw_chain:
            raise QAServiceError("原文问答需要先配置模型。", 400, kind="config")
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        chain = normalize_model_chain(
            raw_chain,
            fallback_limit=query_int(options.get("fallback_limit", body.get("fallback_limit", 2)), 2, 0, 8),
            max_attempts=query_int(options.get("max_attempts", body.get("max_attempts", 3)), 3, 1, 9),
        )
        library, _ = get_library(ctx)
        data, entry = library.read(article_uid)
        article_uid = str(entry.get("article_uid") or entry.get("id") or article_uid)
        article_hash = str(entry.get("content_hash") or "")
        selection = body.get("selection") if isinstance(body.get("selection"), dict) else None
        estimate = ctx.qa.estimate(
            article_uid,
            article_hash,
            data,
            body.get("paragraph_index"),
            body.get("question"),
            chain,
            thread_id=str(body.get("thread_id") or ""),
            selection=selection,
        )
        if body.get("estimate_only") is True:
            return json_response(200, estimate)
        enforce_budget(ctx, chain, estimate, options, body)
        answer = ctx.qa.answer(
            article_uid,
            article_hash,
            data,
            body.get("paragraph_index"),
            body.get("question"),
            chain,
            thread_id=str(body.get("thread_id") or ""),
            selection=selection,
        )
        qa_key = f"qa:{answer.get('thread_id') or article_uid}:{utc_now()}"
        xp = apply_xp_events(ctx, [{"key": qa_key, "source": "qa_ask"}])
        return json_response(
            200 if answer.get("cache_hit") else 201,
            {**answer, "article_uid": article_uid, "estimate": estimate, "xp": _public_xp(xp)},
        )
    if path == "/api/annotations":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise AnnotationError("缺少 article_uid。", 400)
        library, _ = get_library(ctx)
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        annotation = ctx.annotations.create({**body, "article_uid": canonical_uid}, data)
        note_key = f"annotation:{annotation.get('id') or utc_now()}"
        events = [{"key": note_key, "source": "annotation_create"}]
        if is_long_sentence(annotation.get("quote")):
            events.append(
                {
                    "key": f"long-sentence:annotation:{annotation.get('id')}",
                    "source": "long_sentence",
                    "label": "长难句解剖师",
                }
            )
        xp = apply_xp_events(ctx, events)
        return json_response(201, {"annotation": annotation, "xp": _public_xp(xp)})
    return None



