"""Learning state, stats, profile, plan, notebook, and XP routes."""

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
from workbench.learner.retest_flow import retest_next, retest_submit
from workbench.learner.state import LearningStateError
from workbench.learner.xp import (
    apply_xp_events,
    xp_context,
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
from workbench.learner.achievements import is_long_sentence
from workbench.notes.notebook import NotebookError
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


def _collect_event(source: str, record: Any, body: dict | None = None) -> dict:
    """One XP event per collected item, keyed so re-collecting never pays twice."""
    identity = ""
    if isinstance(record, dict):
        identity = str(
            record.get("id") or record.get("term") or record.get("pattern") or ""
        )
    if not identity and isinstance(body, dict):
        identity = str(body.get("term") or body.get("pattern") or "")
    key = f"{source}:{identity.strip().lower()}" if identity else f"{source}:{utc_now()}"
    return {"key": key, "source": source}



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
                    "level": ctx.profile.view(context=xp_context(ctx))["level"],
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
                "profile": ctx.profile.view(context=xp_context(ctx))
            },
        )
    if path == "/api/retest/next":
        return json_response(200, retest_next(ctx))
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
        xp = apply_xp_events(ctx, [_collect_event("vocab_collect", item, body)])
        return json_response(
            201,
            {"item": item, "summary": ctx.notebook.summary(), "xp": _public_xp(xp)},
        )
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
        xp = apply_xp_events(ctx, [_collect_event("vocab_collect", item, {"term": term})])
        return json_response(
            201,
            {
                "item": item,
                "dictionary": entry,
                "summary": ctx.notebook.summary(),
                "xp": _public_xp(xp),
            },
        )
    if path == "/api/notebook/patterns":
        pattern = ctx.notebook.add_pattern(body)
        events = [_collect_event("pattern_collect", pattern, body)]
        if is_long_sentence(pattern.get("source_sentence")):
            events.append(
                {
                    "key": f"long-sentence:pattern:{pattern.get('id')}",
                    "source": "long_sentence",
                    "label": "长难句解剖师",
                }
            )
        xp = apply_xp_events(ctx, events)
        return json_response(201, {"pattern": pattern, "xp": _public_xp(xp)})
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
        article_updates: list[dict] = []
        review = attempt.get("ai_review") or {}
        try:
            score = float(review.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        if review and score >= 0.8:
            events.append({"source": "pattern_output"})
            source_uid = str(pattern.get("source_article_id") or "")
            if source_uid:
                state = ctx.profile.article_state(source_uid) or {}
                if not state.get("imitation_passed_at"):
                    article_updates.append(
                        {"uid": source_uid, "imitation_passed_at": utc_now()}
                    )
            if len(ctx.notebook.pattern_history(pattern_id)) >= 5:
                events.append(
                    {
                        "key": f"stubborn-pattern:{pattern_id}",
                        "source": "stubborn_correct",
                        "label": "死磕到底",
                    }
                )
        if is_long_sentence(pattern.get("source_sentence")):
            events.append(
                {
                    "key": f"long-sentence:pattern:{pattern_id}",
                    "source": "long_sentence",
                    "label": "长难句解剖师",
                }
            )
        xp = apply_xp_events(ctx, events, article_updates=article_updates)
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



