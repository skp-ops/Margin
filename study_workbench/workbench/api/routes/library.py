"""Article library and import routes."""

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

def _get_articles_and_library(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    if path == "/api/articles":
        library, _ = get_library(ctx)
        records = synced_article_records(ctx, library)
        query_values = urllib.parse.parse_qs(parsed.query)
        query_text = (query_values.get("q") or [""])[0]
        source_filter = (query_values.get("source") or [""])[0]
        status_filter = (query_values.get("status") or [""])[0]
        sort_key = (query_values.get("sort") or ["recent"])[0]
        try:
            limit = int((query_values.get("limit") or [""])[0]) if query_values.get("limit") else None
        except (TypeError, ValueError):
            limit = None
        try:
            cursor = int((query_values.get("cursor") or ["0"])[0])
        except (TypeError, ValueError):
            cursor = 0
        rows = records
        if status_filter in {"unread", "reading", "completed"} or sort_key == "progress":
            progress = ctx.learning_state.bootstrap(recent_limit=1)["progress"]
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
                        + (min(1.0, done / total) * 100.0 if total else 0.0) * 0.4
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
        page, next_cursor = ctx.article_index.query(
            query=query_text,
            source=source_filter,
            sort=sort_key if sort_key in {"recent", "title", "progress", "difficulty"} else "recent",
            limit=limit,
            cursor=cursor,
            rows_override=rows,
        )
        articles = [article_with_difficulty(ctx, entry, library) for entry in page]
        return json_response(
            200,
            {
                "articles": articles,
                "stats": library.stats(),
                "next_cursor": next_cursor,
                "total": len(records),
            },
        )
    if path.startswith("/api/difficulty/"):
        article_id = path.removeprefix("/api/difficulty/").strip("/")
        if not article_id or "/" in article_id:
            raise LibraryError("无效的文章 ID。", 400)
        library, _ = get_library(ctx)
        records = synced_article_records(ctx, library)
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
        return json_response(200, {"difficulty": record.get("difficulty_data") or {}})
    if path.startswith("/api/articles/"):
        remainder = path.removeprefix("/api/articles/")
        parts = [part for part in remainder.split("/") if part]
        if not parts:
            raise LibraryError("缺少文章 ID。", 400)
        article_id = parts[0]
        if len(parts) == 1:
            library, _ = get_library(ctx)
            data, entry = library.read(article_id)
            return json_response(200, {"article": article_with_difficulty(ctx, entry, library), "data": data})
        if len(parts) == 2 and parts[1] == "study":
            handler._send_study_html(article_id)
            return handled_response()
        if len(parts) == 2 and parts[1] in {"download", "raw"}:
            library, _ = get_library(ctx)
            data, entry = library.read(article_id)
            filename = entry.get("file_name") or "study.json"
            encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "study.json"
            static.send_bytes(handler, 
                200,
                encoded,
                content_type="application/json; charset=utf-8",
                cache_control="no-store",
                extra_headers={
                    "Content-Disposition": (
                        f'attachment; filename="{safe_ascii}"; '
                        f"filename*=UTF-8''{urllib.parse.quote(filename)}"
                    )
                },
            )
            return handled_response()
        raise LibraryError("未知的文章操作。", 404)
    return None



def _post_articles_and_imports(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
    if path == "/api/articles":
        data = body.get("data", body.get("study"))
        filename = str(body.get("filename") or "")
        library, _ = get_library(ctx)
        entry = library.save(data, filename_hint=filename, metadata={"generator": "manual-import"})
        return json_response(201, {"article": entry})
    if path == "/api/articles/duplicate-check":
        data = body.get("data", body.get("study"))
        library, _ = get_library(ctx)
        return json_response(200, library.find_duplicates(data))
    if path == "/api/import/url":
        library, _ = get_library(ctx)
        record = ctx.import_service.preview_url(body, library)
        return json_response(200, {"preview": record["preview"]})
    if path == "/api/import/epub/preview":
        library, _ = get_library(ctx)
        record = ctx.import_service.preview_epub(body, library)
        return json_response(200, {"preview": record["preview"]})
    if path == "/api/import/rss":
        library, _ = get_library(ctx)
        record = ctx.import_service.preview_rss(body, library)
        return json_response(200 if record["status"] == "preview" else 422, {"import": record})
    if path.startswith("/api/import/") and path.endswith("/retry"):
        import_id = path[len("/api/import/") : -len("/retry")].strip("/")
        if not import_id or "/" in import_id:
            raise ImportServiceError("导入记录 ID 无效。", 400)
        return json_response(200, {"import": ctx.import_service.retry(import_id)})
    return None



