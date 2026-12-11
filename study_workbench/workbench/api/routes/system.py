"""System, health, data-safety, secrets, and settings routes."""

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



