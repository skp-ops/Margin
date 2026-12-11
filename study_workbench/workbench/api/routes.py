"""Modular HTTP route handlers for the Margin study workbench server."""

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
from workbench.notes.notebook import NotebookError, normalize_term
from workbench.platform.dictionary import find_headword
from workbench.platform.pickers import choose_directory, choose_file
from workbench.qa.service import QAServiceError


def _public_xp(result: Any) -> dict:
    """XP summary for the browser; the full profile is sent only on change."""
    if not isinstance(result, dict):
        result = {}
    awards = [
        award
        for award in (result.get("awards") or [])
        if isinstance(award, dict) and int(award.get("granted") or 0) > 0
    ]
    payload: dict[str, Any] = {
        "changed": bool(result.get("changed")),
        "awards": awards,
        "achievements": result.get("achievements") or [],
        "level_ups": result.get("level_ups") or [],
        "plan_bonus_pending": bool(result.get("plan_bonus_pending")),
    }
    if payload["changed"] and result.get("profile"):
        payload["profile"] = result["profile"]
    return payload


def _get_system_and_jobs(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    if path == "/api/health":
        return json_response(200, {"ok": True, "renderer": ctx.renderer.skill_dir is not None})
    if path == "/api/health/data":
        library, _ = get_library(ctx)
        diagnostics = ctx.data_safety.diagnostics()
        diagnostics["article_identity"] = library.identity_health()
        diagnostics["article_index"] = ctx.article_index.health()
        diagnostics["search_index"] = ctx.search_index.health()
        records = synced_article_records(ctx, library)
        known_uids = {
            str(row.get("article_uid") or row.get("id") or "")
            for row in records
            if row.get("article_uid") or row.get("id")
        }
        orphan_references = []
        progress = ctx.learning_state.bootstrap(recent_limit=1).get("progress", {})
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
        for item in ctx.notebook.items():
            for context in item.get("contexts") or []:
                article_id = str(context.get("article_id") or context.get("article_uid") or "")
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
        diagnostics["schema_migrations"] = ctx.data_safety.schema_migrations()
        trash_items = library.list_trash()
        diagnostics["trash"] = {"count": len(trash_items), "items": trash_items[:5]}
        return json_response(200, diagnostics)
    if path == "/api/data/snapshots":
        query_values = urllib.parse.parse_qs(parsed.query)
        try:
            limit = int((query_values.get("limit") or ["30"])[0])
        except (TypeError, ValueError):
            limit = 30
        return json_response(
            200,
            {
                "snapshots": ctx.data_safety.list_snapshots(limit),
                "latest": ctx.data_safety.latest_snapshot(),
                "policy": ctx.data_safety.retention_policy(),
            },
        )
    if path == "/api/trash":
        library, _ = get_library(ctx)
        items = library.list_trash()
        return json_response(
            200,
            {
                "items": items,
                "count": len(items),
                "total_bytes": sum(item.get("size", 0) for item in items),
            },
        )
    if path == "/api/config":
        return json_response(200, handler._config_payload())
    if path == "/api/secrets/keychain/status":
        query_values = urllib.parse.parse_qs(parsed.query)
        model_id = (query_values.get("model_id") or [""])[0]
        return json_response(200, ctx.secret_store.status(model_id))
    if path == "/api/library-settings":
        _, settings = get_library(ctx)
        return json_response(200, settings)
    if path == "/api/usage":
        return json_response(200, {"usage": ctx.usage_ledger.summary()})
    if path == "/api/batches":
        return json_response(200, {"batches": ctx.batches.list(), "queue_paused": ctx.jobs.paused})
    if path.startswith("/api/batches/"):
        batch_id = path.removeprefix("/api/batches/").strip("/")
        if not batch_id or "/" in batch_id:
            raise LibraryError("无效的批次 ID。", 400)
        return json_response(200, {"batch": ctx.batches.get(batch_id)})
    if path == "/api/analyze-jobs":
        return json_response(
            200,
            {
                "jobs": ctx.jobs.list(),
                "batches": ctx.batches.list(),
                "queue_paused": ctx.jobs.paused,
            },
        )
    if path == "/api/analyze-jobs/events":
        handler._stream_jobs()
        return handled_response()
    if path.startswith("/api/analyze-jobs/"):
        job_id = path.removeprefix("/api/analyze-jobs/").strip("/")
        job = ctx.jobs.get(job_id)
        if not job:
            raise LibraryError("没有找到这个后台解析任务。", 404)
        return json_response(200, {"job": job})
    if path == "/api/dictionary.js":
        dictionary = ctx.renderer.dictionary_script
        if not dictionary:
            raise LibraryError("未配置离线词典。", 404)
        static.send_file(handler, dictionary, cache_control="public, max-age=3600")
        return handled_response()
    return None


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


def _get_learning_and_stats(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    if path == "/api/learning-stats":
        library, _ = get_library(ctx)
        state_payload = ctx.learning_state.learning_payload({})
        return json_response(200, {"stats": library.learning_stats(state_payload)})
    if path == "/api/vocabulary/catalog":
        library, _ = get_library(ctx)
        items = library.vocabulary_entries()
        return json_response(200, {"items": items, "total": len(items)})
    if path == "/api/state/bootstrap":
        query_values = urllib.parse.parse_qs(parsed.query)
        article_uid = (query_values.get("article_uid") or [""])[0]
        try:
            recent_limit = int((query_values.get("recent_limit") or ["30"])[0])
        except (TypeError, ValueError):
            recent_limit = 30
        return json_response(200, ctx.learning_state.bootstrap(str(article_uid or ""), recent_limit=recent_limit))
    if path == "/api/dashboard/overview":
        return json_response(200, dashboard_overview(ctx))
    if path == "/api/plan/today":
        query = urllib.parse.parse_qs(parsed.query)
        result = today_plan(ctx, 
            local_date=(query.get("date") or [""])[0],
            timezone_name=(query.get("timezone") or ["UTC"])[0],
        )
        return json_response(200, result)
    if path == "/api/notebook/items":
        items = ctx.notebook.items()
        vocabulary = {
            str(entry.get("normalized") or "").strip().casefold(): entry
            for entry in get_library(ctx)[0].vocabulary_entries()
        }
        for item in items:
            key = normalize_term(item.get("lemma") or item.get("term"))
            entry = vocabulary.get(key)
            if not entry:
                continue
            writing = entry.get("writing_alternatives")
            spoken = entry.get("spoken_alternatives")
            if isinstance(writing, list) and writing:
                item["writing_alternatives"] = writing
                if not item.get("writing_alt"):
                    item["writing_alt"] = writing[0]
            if isinstance(spoken, list) and spoken:
                item["spoken_alternatives"] = spoken
                if not item.get("spoken_alt"):
                    item["spoken_alt"] = spoken[0]
        return json_response(200, {"items": items, "summary": ctx.notebook.summary()})
    if path == "/api/notebook/patterns":
        return json_response(200, {"patterns": ctx.notebook.patterns()})
    if path.startswith("/api/notebook/patterns/") and path.endswith("/history"):
        pattern_id = path[len("/api/notebook/patterns/") : -len("/history")].strip("/")
        if not pattern_id or "/" in pattern_id:
            raise LibraryError("无效的句型 ID。", 400)
        return json_response(200, {"attempts": ctx.notebook.pattern_history(pattern_id)})
    if path == "/api/notebook/review":
        query = urllib.parse.parse_qs(parsed.query)
        try:
            limit = int((query.get("limit") or ["30"])[0])
        except (TypeError, ValueError):
            limit = 30
        queue, due = ctx.notebook.review_queue(limit)
        return json_response(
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
    if path == "/api/notebook/export":
        query = urllib.parse.parse_qs(parsed.query)
        kind = str((query.get("format") or ["tsv"])[0])
        if kind not in {"tsv", "anki"}:
            raise LibraryError("导出格式只支持 tsv 或 anki。", 400)
        content, filename = ctx.notebook.export(kind=kind)
        static.send_download_text(handler, 
            content,
            content_type="text/tab-separated-values; charset=utf-8",
            filename=filename,
        )
        return handled_response()
    if path == "/api/stats/weekly-report":
        query = urllib.parse.parse_qs(parsed.query)
        library, _ = get_library(ctx)
        report = ctx.weekly.report(
            library=library,
            stats=ctx.stats,
            notebook=ctx.notebook,
            learning_state=ctx.learning_state,
            report_date=str((query.get("date") or [""])[0]),
            timezone_name=str((query.get("timezone") or ["UTC"])[0]),
        )
        return json_response(200, report)
    if path == "/api/stats/overview":
        library, _ = get_library(ctx)
        entries = synced_article_records(ctx, library)
        series = ctx.stats.series(30)
        last_7 = series[-7:]
        last_30 = series[-30:]
        return json_response(
            200,
            {
                "overview": {
                    "library": {
                        "articles": len(entries),
                        "paragraphs": sum(int(entry.get("paragraph_count") or 0) for entry in entries),
                        "words": sum(int(entry.get("word_count") or 0) for entry in entries),
                        "vocab": sum(int(entry.get("vocab_count") or 0) for entry in entries),
                        "exercises": sum(int(entry.get("exercise_count") or 0) for entry in entries),
                    },
                    "activity": {
                        "streak_days": ctx.stats.streak(),
                        "active_days_30": sum(1 for day in last_30 if day.get("active")),
                        "articles_7d": sum(day.get("articles_read") or 0 for day in last_7),
                        "reading_minutes_7d": sum(day.get("reading_minutes") or 0 for day in last_7),
                        "exercises_7d": sum(day.get("exercises_done") or 0 for day in last_7),
                        "vocab_reviewed_7d": sum(day.get("vocab_reviewed") or 0 for day in last_7),
                    },
                    "notebook": ctx.notebook.summary(),
                    "series_30d": series,
                    "accuracy_by_type_7d": ctx.stats.accuracy_by_type(7),
                    "level": ctx.profile.view(
                        context={"streak_days": ctx.stats.streak()}
                    )["level"],
                    "weekly_report": {
                        "week_start": last_7[0]["date"] if last_7 else utc_date(),
                        "articles": sum(day.get("articles_read") or 0 for day in last_7),
                        "exercises": sum(day.get("exercises_done") or 0 for day in last_7),
                        "correct": sum(day.get("exercises_correct") or 0 for day in last_7),
                        "vocab_reviewed": sum(day.get("vocab_reviewed") or 0 for day in last_7),
                        "reading_minutes": sum(day.get("reading_minutes") or 0 for day in last_7),
                    },
                }
            },
        )
    if path == "/api/stats/trend":
        query = urllib.parse.parse_qs(parsed.query)
        try:
            days = int((query.get("days") or ["30"])[0])
        except (TypeError, ValueError):
            days = 30
        return json_response(
            200,
            {
                "series": ctx.stats.series(days),
                "xp_history": ctx.profile.xp_history(days),
            },
        )
    return None


def _get_profile(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    if path == "/api/profile":
        return json_response(
            200,
            {
                "profile": ctx.profile.view(
                    context={"streak_days": ctx.stats.streak()}
                )
            },
        )
    if path == "/api/retest/next":
        return json_response(200, retest_next(ctx))
    return None


def _get_search_and_export(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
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


def dispatch_get(handler: Any, parsed: Any, path: str, ctx: AppContext) -> Response | None:
    for fn in (
        _get_system_and_jobs,
        _get_articles_and_library,
        _get_learning_and_stats,
        _get_profile,
        _get_search_and_export,
        _get_qa_and_annotations,
    ):
        response = fn(handler, parsed, path, ctx)
        if response is not None:
            return response
    return None


def _post_system_and_data(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
    if path == "/api/secrets/keychain":
        result = ctx.secret_store.store(str(body.get("model_id") or ""), str(body.get("api_key") or ""))
        return json_response(201, {"secret": result})
    if path.startswith("/api/data/snapshots/"):
        parts = [part for part in path.removeprefix("/api/data/snapshots/").split("/") if part]
        if len(parts) == 2 and parts[1] == "delete":
            result = ctx.data_safety.delete_snapshot(parts[0], confirmation=body.get("confirmation"))
            return json_response(200, result)
        raise LibraryError("未知的快照操作。", 404)
    if path == "/api/data/snapshot":
        snapshot = ctx.data_safety.create_snapshot(
            label=str(body.get("label") or "manual"),
            include_articles=bool(body.get("include_articles", True)),
        )
        return json_response(201, {"snapshot": snapshot})
    if path == "/api/data/restore/preview":
        return json_response(200, ctx.data_safety.preview_restore(body.get("snapshot_id")))
    if path == "/api/data/restore":
        restored = ctx.data_safety.restore(
            snapshot_id=body.get("snapshot_id"),
            token=body.get("token"),
            confirmation=body.get("confirmation"),
        )
        reload_persistent_state_services(ctx)
        return json_response(
            200,
            {**restored, "reloaded": True, "message": "数据已恢复，持久化服务已重新载入。"},
        )
    if path == "/api/data/migrations/preview":
        return json_response(200, ctx.data_safety.migration_preview(body.get("target_schema")))
    if path == "/api/data/migrations/apply":
        applied = ctx.data_safety.migration_apply(
            token=body.get("token"),
            target_schema=body.get("target_schema"),
        )
        reload_persistent_state_services(ctx)
        return json_response(200, applied)
    if path.startswith("/api/trash/"):
        parts = [part for part in path.removeprefix("/api/trash/").split("/") if part]
        if len(parts) != 2:
            raise LibraryError("回收区操作无效。", 400)
        trash_id, action = parts
        library, _ = get_library(ctx)
        if action == "restore":
            return json_response(200, library.restore_trash(trash_id))
        if action == "delete":
            if str(body.get("confirmation") or "") != "DELETE":
                raise LibraryError("永久删除需要明确确认。", 400)
            ctx.data_safety.create_snapshot(label="pre-permanent-delete", include_articles=False)
            return json_response(200, library.permanently_delete_trash(trash_id))
        raise LibraryError("未知的回收区操作。", 404)
    if path == "/api/search/rebuild":
        library, _ = get_library(ctx)
        ctx.search_index.clear()
        sync = sync_search_index(ctx, library, force=True)
        return json_response(200, {"rebuilt": True, "sync": sync, "index": ctx.search_index.health()})
    if path == "/api/library-settings":
        _, updated = configure_library(ctx, body.get("library_dir"))
        return json_response(200, {"settings": updated, "config": handler._config_payload()})
    if path == "/api/choose-directory":
        selected = choose_directory()
        return json_response(200, {"canceled": not selected, "path": selected or ""})
    if path == "/api/choose-file":
        selected = choose_file()
        return json_response(200, {"canceled": not selected, "path": selected or ""})
    if path == "/api/dictionaries/select":
        selected = choose_file()
        if not selected:
            return json_response(200, {"canceled": True, "path": ""})
        else:
            return json_response(
                200,
                {
                    "canceled": False,
                    "path": selected,
                    "format": Path(selected).suffix.lower().lstrip("."),
                },
            )
    if path == "/api/dictionaries/register":
        row = ctx.dictionary_registry.register(body)
        return json_response(201 if row.get("status") == "pending" else 200, {"dictionary": row})
    if path.startswith("/api/dictionaries/") and path.endswith("/prepare"):
        dictionary_id = path[len("/api/dictionaries/") : -len("/prepare")].strip("/")
        if not dictionary_id or "/" in dictionary_id:
            raise HtmlExportError("词典 ID 无效。", 400)
        collins = ctx.html_export._load_skill_module("collins", "collins_dict.py")
        prepared = ctx.dictionary_registry.prepare(dictionary_id, collins)
        return json_response(200, {"dictionary": prepared})
    if path == "/api/export/html":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise HtmlExportError("缺少 article_uid。", 400)
        library, _ = get_library(ctx)
        library.read(article_uid)
        result = ctx.html_export.create_task(article_uid, body, library)
        task = dict(result)
        task.pop("html", None)
        return json_response(201, {"task": task})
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


def _post_jobs_and_analyze(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
    if path == "/api/estimate":
        article = body.get("article")
        if not isinstance(article, dict):
            raise LibraryError("缺少 article 输入。", 400)
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        _chain, estimate = submission_chain(body, options)
        return json_response(200, {"estimate": estimate})
    if path == "/api/test":
        with ctx.locks["budget"]:
            result = test_model(body.get("api") or body)
        return json_response(200, result)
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
                if options.get("exercise_count") is not None and str(options.get("exercise_count")) != ""
                else None
            )
        except (TypeError, ValueError):
            exercise_count = None
        fallback_limit = int(options.get("fallback_limit") or 0)
        max_attempts = int(options.get("max_attempts") or 1)
        chain, estimate = submission_chain(body, options)
        library, _ = get_library(ctx)
        with ctx.locks["budget"]:
            enforce_budget(ctx, chain, estimate, options, body)
            job = ctx.jobs.submit(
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
        return json_response(202, {"job": job, "estimate": estimate})
    if path == "/api/batches":
        articles = body.get("articles")
        if not isinstance(articles, list) or not articles:
            raise LibraryError("批量任务缺少 articles 数组。", 400)
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        shared_chain = body.get("models") or body.get("model_chain") or body.get("api")
        fallback_limit = int(options.get("fallback_limit") or 2)
        max_attempts = int(options.get("max_attempts") or 3)
        library, _ = get_library(ctx)
        with ctx.locks["budget"]:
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
                chain_rows, estimate = submission_chain(pseudo_body, row_options)
                enforce_budget(ctx, chain_rows, estimate, row_options, body)
                estimated_rows.append(estimate)
                estimate_chains.append(chain_rows)
            confirmed = options.get("budget_confirmed", body.get("budget_confirmed")) is True
            if not confirmed and estimate_chains:
                currencies, violations = batch_budget_violations(ctx, estimated_rows, estimate_chains, options)
                if violations:
                    raise ModelError(
                        "整个批次预计会使今日费用超过每日预算，需要二次确认。",
                        409,
                        json.dumps(
                            {
                                "code": "budget_confirmation_required",
                                "currency": next(iter(currencies)) if len(currencies) == 1 else "",
                                "currencies": currencies,
                                "violations": violations,
                            },
                            ensure_ascii=False,
                        ),
                        kind="budget",
                    )
            batch = ctx.batches.create(
                articles=articles,
                api_chain=shared_chain,
                options={**options, "fallback_limit": fallback_limit, "max_attempts": max_attempts},
                library=library,
                save_raw_input=body.get("save_raw_input") is True,
            )
        return json_response(202, {"batch": batch, "estimates": estimated_rows, "jobs": ctx.jobs.list()})
    if path.startswith("/api/batches/"):
        parts = [part for part in path.removeprefix("/api/batches/").split("/") if part]
        if len(parts) >= 2 and parts[1] in {"pause", "resume", "cancel"}:
            batch_id, action = parts[0], parts[1]
            if action == "pause":
                batch = ctx.batches.pause(batch_id)
            elif action == "resume":
                batch = ctx.batches.resume(batch_id)
            else:
                batch = ctx.batches.cancel_unstarted(batch_id)
            return json_response(200, {"batch": batch, "jobs": ctx.jobs.list()})
        if len(parts) == 4 and parts[1] == "children" and parts[3] == "retry":
            library, _ = get_library(ctx)
            batch = ctx.batches.retry_child(
                parts[0],
                parts[2],
                api_chain=body.get("models") or body.get("api"),
                library=library,
            )
            return json_response(200, {"batch": batch, "jobs": ctx.jobs.list()})
        raise LibraryError("未知的批次操作。", 404)
    if path.startswith("/api/analyze-jobs/"):
        parts = [part for part in path.removeprefix("/api/analyze-jobs/").split("/") if part]
        if len(parts) == 2 and parts[1] == "retry":
            library, _ = get_library(ctx)
            job = ctx.jobs.retry(parts[0], api_config=body.get("models") or body.get("api"), library=library)
            return json_response(200, {"job": job, "jobs": ctx.jobs.list()})
        if len(parts) == 2 and parts[1] == "resolve-repair":
            job = ctx.jobs.resolve_repair(parts[0], accept=body.get("accept") is True)
            return json_response(200, {"job": job, "jobs": ctx.jobs.list()})
        raise LibraryError("未知的后台任务操作。", 404)
    if path == "/api/analyze":
        article = body.get("article")
        if not isinstance(article, dict):
            raise LibraryError("缺少 article 输入。", 400)
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        analysis_depth = str(options.get("analysis_depth") or "standard")
        try:
            exercise_count = (
                int(options["exercise_count"])
                if options.get("exercise_count") is not None and str(options.get("exercise_count")) != ""
                else None
            )
        except (TypeError, ValueError):
            exercise_count = None
        fallback_limit = int(options.get("fallback_limit") or 0)
        max_attempts = int(options.get("max_attempts") or 1)
        with ctx.locks["budget"]:
            chain, estimate = submission_chain(body, options)
            enforce_budget(ctx, chain, estimate, options, body)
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
        library, _ = get_library(ctx)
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
        return json_response(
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
    return None


def _post_profile(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
    if path == "/api/retest/submit":
        return json_response(200, retest_submit(ctx, body))
    return None


def _post_learning_and_notebook(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
    if path == "/api/plan/sessions":
        result = today_plan(ctx, 
            local_date=body.get("date") or "",
            timezone_name=body.get("timezone") or "UTC",
            rebuild=bool(body.get("rebuild")),
        )
        return json_response(201, result)
    if path.startswith("/api/plan/sessions/"):
        parts = [part for part in path.removeprefix("/api/plan/sessions/").split("/") if part]
        if len(parts) == 2 and parts[1] == "start":
            return json_response(200, {"plan": ctx.plan.start(parts[0])})
        if len(parts) == 2 and parts[1] == "complete":
            plan, already = ctx.plan.complete_session(parts[0], actual_minutes=body.get("actual_minutes"))
            xp = apply_xp_events(ctx, [], local_dates=[str(plan.get("local_date") or "")])
            return json_response(
                200, {"plan": plan, "already_completed": already, "xp": _public_xp(xp)}
            )
        if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "complete":
            plan, already = ctx.plan.complete_task(
                parts[0],
                parts[2],
                actual_minutes=body.get("actual_minutes"),
            )
            if not already:
                record_plan_task_completion(ctx, plan, parts[2])
            xp = apply_xp_events(ctx, [], local_dates=[str(plan.get("local_date") or "")])
            return json_response(
                200,
                {
                    "plan": plan,
                    "task_id": parts[2],
                    "already_completed": already,
                    "xp": _public_xp(xp),
                },
            )
        raise LibraryError("未知的今日计划操作。", 404)
    if path == "/api/learning-stats":
        library, _ = get_library(ctx)
        progress = body.get("progress") if isinstance(body.get("progress"), dict) else {}
        state_payload = ctx.learning_state.learning_payload(progress)
        return json_response(200, {"stats": library.learning_stats(state_payload)})
    if path == "/api/state/attempts":
        result = ctx.learning_state.record_attempt(body)
        xp = xp_for_attempt_result(ctx, result)
        return json_response(201, {**result, "xp": _public_xp(xp)})
    if path == "/api/state/activity":
        return json_response(201, ctx.learning_state.record_activity(body))
    if path == "/api/state/sync":
        synced = ctx.learning_state.sync(body.get("operations"))
        xp = xp_for_sync_results(ctx, synced.get("results") or [])
        return json_response(200, {**synced, "xp": _public_xp(xp)})
    if path == "/api/state/migrate-local":
        return json_response(200, ctx.learning_state.migrate_local(body))
    if path == "/api/notebook/items":
        item = ctx.notebook.add_item(body)
        return json_response(201, {"item": item, "summary": ctx.notebook.summary()})
    if path == "/api/notebook/items/remove-batch":
        terms = body.get("terms")
        if not isinstance(terms, list) or not terms:
            raise LibraryError("缺少要移除的词汇列表。", 400)
        ctx.data_safety.create_snapshot(label="pre-notebook-delete", include_articles=False)
        result = ctx.notebook.remove_items(terms)
        return json_response(200, {"result": result, "summary": ctx.notebook.summary()})
    if path == "/api/notebook/items/from-text":
        term = " ".join(str(body.get("term") or "").split())
        if not term:
            raise LibraryError("缺少要收藏的表达。", 400)
        context = body.get("context") if isinstance(body.get("context"), dict) else {}
        entry = find_headword(app_services.dictionary_index_path(ctx), term)
        if not entry:
            raise LibraryError(f"柯林斯词典未收录“{term}”，无法自动添加释义。", 409)
        custom_example = ""
        if entry.get("example_en"):
            custom_example = entry["example_en"]
            if entry.get("example_cn"):
                custom_example += f"（{entry['example_cn']}）"
        article_id = str(context.get("article_id") or "")
        item = ctx.notebook.add_item(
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
        ctx.stats.record_activity({"vocab_saved": 1})
        return json_response(
            201,
            {"item": item, "dictionary": entry, "summary": ctx.notebook.summary()},
        )
    if path == "/api/notebook/patterns":
        return json_response(201, {"pattern": ctx.notebook.add_pattern(body)})
    if path.startswith("/api/notebook/patterns/") and path.endswith("/attempts"):
        pattern_id = path[len("/api/notebook/patterns/") : -len("/attempts")].strip("/")
        if not pattern_id or "/" in pattern_id:
            raise LibraryError("无效的句型 ID。", 400)
        user_sentence = " ".join(str(body.get("user_sentence") or "").split())
        if not user_sentence:
            raise NotebookError("请先写出仿写句子。", 400)
        pattern = next(
            (
                item
                for item in ctx.notebook.patterns()
                if str(item.get("id") or "") == pattern_id
            ),
            None,
        )
        if not pattern:
            raise NotebookError("句型收藏中没有这个条目。", 404)
        raw_chain = body.get("models") or body.get("model_chain") or body.get("api")
        attempt_body = dict(body)
        if raw_chain:
            chain = normalize_model_chain(
                raw_chain,
                fallback_limit=0,
                max_attempts=1,
            )
            if not chain:
                raise ModelError(
                    "请先在设置中配置可用于评分的模型。",
                    400,
                    kind="config",
                )
            slots = [
                str(slot.get("name") if isinstance(slot, dict) else slot)
                for slot in (pattern.get("slots") or [])
                if str(slot.get("name") if isinstance(slot, dict) else slot).strip()
            ]
            verdict = judge_free_answer(
                {
                    "type": "pattern_imitation",
                    "prompt_cn": "使用给定句型模板写出一个新句子。",
                    "prompt_en": (
                        f"Write one original, grammatical sentence using this pattern: "
                        f"{pattern.get('pattern')}. Replace these slots naturally: "
                        f"{', '.join(slots) or 'all placeholders'}."
                    ),
                    "answer_en": str(pattern.get("source_sentence") or ""),
                    "rubric": (
                        "1. 保留模板的核心句法结构；"
                        "2. 替换内容语义自然，不照抄原文；"
                        "3. 语法、搭配和标点正确；"
                        "4. 表达完整且可以独立理解。"
                    ),
                },
                user_sentence,
                chain[0],
                fallback_limit=0,
            )
            attempt_body["ai_review"] = {
                "score": verdict.get("score", 0),
                "feedback": verdict.get("feedback", ""),
                "correct": verdict.get("correct") is True,
                "model": chain[0].get("model_id") or chain[0].get("model") or "",
                "usage": verdict.get("usage") or {},
                "calls": verdict.get("calls") or 1,
            }
        attempt = ctx.notebook.create_pattern_attempt(pattern_id, attempt_body)
        ctx.stats.record_activity({"pattern_reviewed": 1})
        events: list[dict] = []
        review = attempt.get("ai_review") or {}
        try:
            score = float(review.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        if review and score >= 0.8:
            events.append({"source": "pattern_output"})
        xp = apply_xp_events(ctx, events)
        return json_response(201, {"attempt": attempt, "xp": _public_xp(xp)})
    if path == "/api/notebook/patterns/remove-batch":
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids:
            raise LibraryError("缺少要移除的句型列表。", 400)
        ctx.data_safety.create_snapshot(label="pre-pattern-delete", include_articles=False)
        return json_response(200, {"result": ctx.notebook.remove_patterns(ids)})
    if path == "/api/notebook/review":
        term = str(body.get("term") or "")
        quality = int(body.get("quality") or 0)
        if not term:
            raise LibraryError("缺少要复习的词汇。", 400)
        item = ctx.notebook.review(term, quality)
        ctx.stats.record_activity({"vocab_reviewed": 1})
        xp = apply_xp_events(ctx, [{"source": "review"}])
        return json_response(200, {"item": item, "xp": _public_xp(xp)})
    if path == "/api/notebook/patterns/review":
        pattern_id = str(body.get("id") or "")
        quality = int(body.get("quality") or 0)
        pattern = ctx.notebook.review_pattern(pattern_id, quality)
        ctx.stats.record_activity({"pattern_reviewed": 1})
        xp = apply_xp_events(ctx, [{"source": "review"}])
        return json_response(200, {"pattern": pattern, "xp": _public_xp(xp)})
    if path == "/api/stats/activity":
        recorded = ctx.stats.record_activity(body)
        return json_response(200, {"recorded": recorded, "streak_days": ctx.stats.streak()})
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
        return json_response(
            200 if answer.get("cache_hit") else 201,
            {**answer, "article_uid": article_uid, "estimate": estimate},
        )
    if path == "/api/annotations":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise AnnotationError("缺少 article_uid。", 400)
        library, _ = get_library(ctx)
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        annotation = ctx.annotations.create({**body, "article_uid": canonical_uid}, data)
        return json_response(201, {"annotation": annotation})
    return None


def dispatch_post(handler: Any, path: str, body: dict, ctx: AppContext) -> Response | None:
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
