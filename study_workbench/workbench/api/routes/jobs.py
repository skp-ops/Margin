"""Model gateway, analysis jobs, and batch routes."""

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
from workbench.llm.focus import normalize_focus_presets
from workbench.llm.prompts import PROMPT_VERSION, normalize_exercise_level
from workbench.notes.annotations import AnnotationError
from workbench.core.text import normalize_term
from workbench.notes.notebook import NotebookError
from workbench.platform.dictionary import find_headword
from workbench.platform.pickers import choose_directory, choose_file
from workbench.qa.service import QAServiceError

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
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        resume_from = str(options.get("resume_from") or "").strip()
        if len(article_text) < 120 and not resume_from:
            raise LibraryError("文章内容太短，至少需要一段完整的英文正文。", 400)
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
                exercise_level=options.get("exercise_level"),
                focus_presets=options.get("focus_presets"),
                analysis_depth=analysis_depth,
                learner_description=str(options.get("learner_description") or ""),
                api_config=chain,
                library=library,
                fallback_limit=fallback_limit,
                max_attempts=max_attempts,
                save_raw_input=options.get("save_raw_input") is True,
                resume_from=options.get("resume_from"),
                max_parallel_segments=query_int(
                    options.get("max_parallel_segments"), 1, 1, 3
                ),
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
                row_count = row.get("exercise_count")
                if row_count is None:
                    row_count = options.get("exercise_count")
                row_level = row.get("exercise_level")
                if row_level is None:
                    row_level = options.get("exercise_level")
                row_presets = row.get("focus_presets")
                if not isinstance(row_presets, list):
                    row_presets = options.get("focus_presets")
                row_options = {
                    **options,
                    "exercise_count": row_count,
                    "exercise_level": row_level,
                    "focus_presets": row_presets,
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
    if path == "/api/batches/clear-finished":
        removed = ctx.batches.clear_finished()
        return json_response(
            200,
            {
                "removed": removed,
                "batches": ctx.batches.list(),
                "jobs": ctx.jobs.list(),
            },
        )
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
        if len(parts) == 2 and parts[1] == "cancel":
            job = ctx.jobs.cancel(parts[0])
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
        exercise_level = normalize_exercise_level(options.get("exercise_level"))
        focus_ids, _focus_warnings = normalize_focus_presets(
            options.get("focus_presets")
        )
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
                exercise_level=exercise_level,
                focus_presets=focus_ids,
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
                "exercise_level": exercise_level,
                "focus_presets": focus_ids,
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



