"""Modular HTTP route handlers for the Margin study workbench server."""

from __future__ import annotations

import csv
import io
import json
import time
import urllib.parse
from http import HTTPStatus
from pathlib import Path
from typing import Any

from notebook import normalize_term


def _get_system_and_jobs(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    if path == "/api/health":
        handler._send_json(200, {"ok": True, "renderer": ctx.RENDERER.skill_dir is not None})
        return True
    if path == "/api/health/data":
        library, _ = ctx._get_library()
        diagnostics = ctx.DATA_SAFETY.diagnostics()
        diagnostics["article_identity"] = library.identity_health()
        diagnostics["article_index"] = ctx.ARTICLE_INDEX.health()
        diagnostics["search_index"] = ctx.SEARCH_INDEX.health()
        records = ctx._synced_article_records(library)
        known_uids = {
            str(row.get("article_uid") or row.get("id") or "")
            for row in records
            if row.get("article_uid") or row.get("id")
        }
        orphan_references = []
        progress = ctx.LEARNING_STATE.bootstrap(recent_limit=1).get("progress", {})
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
        for item in ctx.NOTEBOOK.items():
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
        diagnostics["schema_migrations"] = ctx.DATA_SAFETY.schema_migrations()
        trash_items = library.list_trash()
        diagnostics["trash"] = {"count": len(trash_items), "items": trash_items[:5]}
        handler._send_json(200, diagnostics)
        return True
    if path == "/api/data/snapshots":
        query_values = urllib.parse.parse_qs(parsed.query)
        try:
            limit = int((query_values.get("limit") or ["30"])[0])
        except (TypeError, ValueError):
            limit = 30
        handler._send_json(
            200,
            {
                "snapshots": ctx.DATA_SAFETY.list_snapshots(limit),
                "latest": ctx.DATA_SAFETY.latest_snapshot(),
                "policy": ctx.DATA_SAFETY.retention_policy(),
            },
        )
        return True
    if path == "/api/trash":
        library, _ = ctx._get_library()
        items = library.list_trash()
        handler._send_json(
            200,
            {
                "items": items,
                "count": len(items),
                "total_bytes": sum(item.get("size", 0) for item in items),
            },
        )
        return True
    if path == "/api/config":
        handler._send_json(200, handler._config_payload())
        return True
    if path == "/api/secrets/keychain/status":
        query_values = urllib.parse.parse_qs(parsed.query)
        model_id = (query_values.get("model_id") or [""])[0]
        handler._send_json(200, ctx.SECRET_STORE.status(model_id))
        return True
    if path == "/api/library-settings":
        _, settings = ctx._get_library()
        handler._send_json(200, settings)
        return True
    if path == "/api/usage":
        handler._send_json(200, {"usage": ctx.USAGE_LEDGER.summary()})
        return True
    if path == "/api/batches":
        handler._send_json(200, {"batches": ctx.BATCHES.list(), "queue_paused": ctx.JOBS.paused})
        return True
    if path.startswith("/api/batches/"):
        batch_id = path.removeprefix("/api/batches/").strip("/")
        if not batch_id or "/" in batch_id:
            raise ctx.LibraryError("无效的批次 ID。", 400)
        handler._send_json(200, {"batch": ctx.BATCHES.get(batch_id)})
        return True
    if path == "/api/analyze-jobs":
        handler._send_json(
            200,
            {
                "jobs": ctx.JOBS.list(),
                "batches": ctx.BATCHES.list(),
                "queue_paused": ctx.JOBS.paused,
            },
        )
        return True
    if path == "/api/analyze-jobs/events":
        handler._stream_jobs()
        return True
    if path.startswith("/api/analyze-jobs/"):
        job_id = path.removeprefix("/api/analyze-jobs/").strip("/")
        job = ctx.JOBS.get(job_id)
        if not job:
            raise ctx.LibraryError("没有找到这个后台解析任务。", 404)
        handler._send_json(200, {"job": job})
        return True
    if path == "/api/dictionary.js":
        dictionary = ctx.RENDERER.dictionary_script
        if not dictionary:
            raise ctx.LibraryError("未配置离线词典。", 404)
        handler._send_file(dictionary, cache_control="public, max-age=3600")
        return True
    return False


def _get_articles_and_library(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    if path == "/api/articles":
        library, _ = ctx._get_library()
        records = ctx._synced_article_records(library)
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
            progress = ctx.LEARNING_STATE.bootstrap(recent_limit=1)["progress"]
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
        page, next_cursor = ctx.ARTICLE_INDEX.query(
            query=query_text,
            source=source_filter,
            sort=sort_key if sort_key in {"recent", "title", "progress", "difficulty"} else "recent",
            limit=limit,
            cursor=cursor,
            rows_override=rows,
        )
        articles = [ctx._article_with_rank(entry, library) for entry in page]
        handler._send_json(
            200,
            {
                "articles": articles,
                "stats": library.stats(),
                "next_cursor": next_cursor,
                "total": len(records),
            },
        )
        return True
    if path.startswith("/api/difficulty/"):
        article_id = path.removeprefix("/api/difficulty/").strip("/")
        if not article_id or "/" in article_id:
            raise ctx.LibraryError("无效的文章 ID。", 400)
        library, _ = ctx._get_library()
        records = ctx._synced_article_records(library)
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
            raise ctx.LibraryError("文章不存在。", 404)
        handler._send_json(200, {"difficulty": record.get("difficulty_data") or {}})
        return True
    if path.startswith("/api/articles/"):
        remainder = path.removeprefix("/api/articles/")
        parts = [part for part in remainder.split("/") if part]
        if not parts:
            raise ctx.LibraryError("缺少文章 ID。", 400)
        article_id = parts[0]
        if len(parts) == 1:
            library, _ = ctx._get_library()
            data, entry = library.read(article_id)
            handler._send_json(200, {"article": ctx._article_with_rank(entry, library), "data": data})
            return True
        if len(parts) == 2 and parts[1] == "study":
            handler._send_study_html(article_id)
            return True
        if len(parts) == 2 and parts[1] in {"download", "raw"}:
            library, _ = ctx._get_library()
            data, entry = library.read(article_id)
            filename = entry.get("file_name") or "study.json"
            encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "study.json"
            handler._send_bytes(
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
            return True
        raise ctx.LibraryError("未知的文章操作。", 404)
    return False


def _get_learning_and_stats(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    if path == "/api/learning-stats":
        library, _ = ctx._get_library()
        state_payload = ctx.LEARNING_STATE.learning_payload({})
        handler._send_json(200, {"stats": library.learning_stats(state_payload)})
        return True
    if path == "/api/vocabulary/catalog":
        library, _ = ctx._get_library()
        items = library.vocabulary_entries()
        handler._send_json(200, {"items": items, "total": len(items)})
        return True
    if path == "/api/state/bootstrap":
        query_values = urllib.parse.parse_qs(parsed.query)
        article_uid = (query_values.get("article_uid") or [""])[0]
        try:
            recent_limit = int((query_values.get("recent_limit") or ["30"])[0])
        except (TypeError, ValueError):
            recent_limit = 30
        handler._send_json(200, ctx.LEARNING_STATE.bootstrap(str(article_uid or ""), recent_limit=recent_limit))
        return True
    if path == "/api/dashboard/overview":
        handler._send_json(200, ctx._dashboard_overview())
        return True
    if path == "/api/plan/today":
        query = urllib.parse.parse_qs(parsed.query)
        result = ctx._today_plan(
            local_date=(query.get("date") or [""])[0],
            timezone_name=(query.get("timezone") or ["UTC"])[0],
        )
        handler._send_json(200, result)
        return True
    if path == "/api/notebook/items":
        items = ctx.NOTEBOOK.items()
        vocabulary = {
            str(entry.get("normalized") or "").strip().casefold(): entry
            for entry in ctx.LIBRARY.vocabulary_entries()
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
        handler._send_json(200, {"items": items, "summary": ctx.NOTEBOOK.summary()})
        return True
    if path == "/api/notebook/patterns":
        handler._send_json(200, {"patterns": ctx.NOTEBOOK.patterns()})
        return True
    if path.startswith("/api/notebook/patterns/") and path.endswith("/history"):
        pattern_id = path[len("/api/notebook/patterns/") : -len("/history")].strip("/")
        if not pattern_id or "/" in pattern_id:
            raise ctx.LibraryError("无效的句型 ID。", 400)
        handler._send_json(200, {"attempts": ctx.NOTEBOOK.pattern_history(pattern_id)})
        return True
    if path == "/api/notebook/review":
        query = urllib.parse.parse_qs(parsed.query)
        try:
            limit = int((query.get("limit") or ["30"])[0])
        except (TypeError, ValueError):
            limit = 30
        queue, due = ctx.NOTEBOOK.review_queue(limit)
        handler._send_json(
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
        return True
    if path == "/api/notebook/export":
        query = urllib.parse.parse_qs(parsed.query)
        kind = str((query.get("format") or ["tsv"])[0])
        if kind not in {"tsv", "anki"}:
            raise ctx.LibraryError("导出格式只支持 tsv 或 anki。", 400)
        content, filename = ctx.NOTEBOOK.export(kind=kind)
        handler._send_download_text(
            content,
            content_type="text/tab-separated-values; charset=utf-8",
            filename=filename,
        )
        return True
    if path == "/api/stats/weekly-report":
        query = urllib.parse.parse_qs(parsed.query)
        library, _ = ctx._get_library()
        report = ctx.WEEKLY.report(
            library=library,
            stats=ctx.STATS,
            notebook=ctx.NOTEBOOK,
            learning_state=ctx.LEARNING_STATE,
            report_date=str((query.get("date") or [""])[0]),
            timezone_name=str((query.get("timezone") or ["UTC"])[0]),
        )
        handler._send_json(200, report)
        return True
    if path == "/api/stats/overview":
        library, _ = ctx._get_library()
        entries = ctx._synced_article_records(library)
        series = ctx.STATS.series(30)
        last_7 = series[-7:]
        last_30 = series[-30:]
        handler._send_json(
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
                        "streak_days": ctx.STATS.streak(),
                        "active_days_30": sum(1 for day in last_30 if day.get("active")),
                        "articles_7d": sum(day.get("articles_read") or 0 for day in last_7),
                        "reading_minutes_7d": sum(day.get("reading_minutes") or 0 for day in last_7),
                        "exercises_7d": sum(day.get("exercises_done") or 0 for day in last_7),
                        "vocab_reviewed_7d": sum(day.get("vocab_reviewed") or 0 for day in last_7),
                    },
                    "notebook": ctx.NOTEBOOK.summary(),
                    "series_30d": series,
                    "accuracy_by_type_7d": ctx.STATS.accuracy_by_type(7),
                    "rank": ctx.PROFILE.view()["rank"],
                    "weekly_report": {
                        "week_start": last_7[0]["date"] if last_7 else ctx.utc_date(),
                        "articles": sum(day.get("articles_read") or 0 for day in last_7),
                        "exercises": sum(day.get("exercises_done") or 0 for day in last_7),
                        "correct": sum(day.get("exercises_correct") or 0 for day in last_7),
                        "vocab_reviewed": sum(day.get("vocab_reviewed") or 0 for day in last_7),
                        "reading_minutes": sum(day.get("reading_minutes") or 0 for day in last_7),
                    },
                }
            },
        )
        return True
    if path == "/api/stats/trend":
        query = urllib.parse.parse_qs(parsed.query)
        try:
            days = int((query.get("days") or ["30"])[0])
        except (TypeError, ValueError):
            days = 30
        handler._send_json(
            200,
            {
                "series": ctx.STATS.series(days),
                "score_history": ctx.PROFILE.score_history(days),
            },
        )
        return True
    return False


def _get_assessment_and_rank(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    if path == "/api/assessment/profile":
        handler._send_json(200, {"profile": ctx.PROFILE.view()})
        return True
    if path == "/api/assessment/next":
        try:
            handler._send_json(200, ctx.ASSESSMENT.next())
        except ctx.AssessmentError as exc:
            handler._send_error_json(exc.status, str(exc))
        return True
    if path == "/api/assessment/result":
        handler._send_json(200, {"result": ctx.ASSESSMENT.result()})
        return True
    if path == "/api/assessment/bank":
        handler._send_json(200, ctx.ASSESSMENT.bank_summary())
        return True
    if path in {"/api/assessment/archive", "/api/assessment/archive/export"}:
        query_values = urllib.parse.parse_qs(parsed.query)
        try:
            limit = int((query_values.get("limit") or ["30"])[0])
        except (TypeError, ValueError):
            limit = 30
        try:
            offset = int((query_values.get("offset") or ["0"])[0])
        except (TypeError, ValueError):
            offset = 0
        archive = ctx.ASSESSMENT.archive(
            limit=100_000 if path.endswith("/export") else limit,
            offset=0 if path.endswith("/export") else offset,
            query=(query_values.get("q") or [""])[0],
            question_type=(query_values.get("type") or [""])[0],
            difficulty_min=(query_values.get("difficulty_min") or [None])[0],
            difficulty_max=(query_values.get("difficulty_max") or [None])[0],
        )
        if path != "/api/assessment/archive/export":
            handler._send_json(200, archive)
            return True
        export_format = str((query_values.get("format") or ["csv"])[0]).lower()
        if export_format not in {"csv", "json"}:
            raise ctx.LibraryError("导出格式必须是 csv 或 json。", 400)
        if export_format == "json":
            encoded = (
                json.dumps(
                    {
                        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "count": len(archive["items"]),
                        "items": archive["items"],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            ).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        else:
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(
                [
                    "id", "题型", "难度", "区分度", "测试类型", "中文题干", "英文题干",
                    "划线目标词", "选项", "正确答案", "解析", "最近答案",
                    "最近是否答对", "最近作答时间", "归档时间",
                ]
            )
            for row in archive["items"]:
                question = row.get("question") or {}
                last = row.get("last_result") or {}
                option_values = question.get("options") if isinstance(question.get("options"), list) else []
                options = "\n".join(
                    f"{option.get('id')}. {option.get('text')}"
                    for option in option_values
                    if isinstance(option, dict)
                )
                writer.writerow(
                    [
                        question.get("id") or "",
                        question.get("type") or "",
                        question.get("difficulty") or "",
                        question.get("discrimination") or "",
                        row.get("session_kind") or "",
                        question.get("prompt_cn") or "",
                        question.get("prompt_en") or "",
                        question.get("target") or "",
                        options,
                        question.get("answer") or "",
                        question.get("explanation") or "",
                        last.get("answer_given") if last else "",
                        "是" if last.get("correct") else "否" if last else "",
                        last.get("answered_at") if last else "",
                        row.get("archived_at") or "",
                    ]
                )
            encoded = ("\ufeff" + output.getvalue()).encode("utf-8")
            content_type = "text/csv; charset=utf-8"
        stamp = time.strftime("%Y-%m-%d", time.gmtime())
        filename = f"assessment-question-archive-{stamp}.{export_format}"
        handler._send_bytes(
            HTTPStatus.OK,
            encoded,
            content_type=content_type,
            cache_control="no-store",
            extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
        return True
    if path == "/api/assessment/mistakes":
        handler._send_json(200, {"mistakes": ctx.ASSESSMENT.mistakes()})
        return True
    if path == "/api/rank/transitions":
        handler._send_json(200, {"transitions": ctx.PROFILE.view().get("transitions", [])})
        return True
    if path == "/api/rank/evidence":
        handler._send_json(200, {"evidence": ctx.PROFILE.evidence_summary(7)})
        return True
    return False


def _get_search_and_export(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    if path == "/api/search":
        query = urllib.parse.parse_qs(parsed.query)
        library, _ = ctx._get_library()
        sync = ctx._sync_search_index(library)
        query_text = str((query.get("q") or [""])[0])
        limit = ctx._query_int((query.get("limit") or ["20"])[0], 20, 1, 50)
        result = ctx.SEARCH_INDEX.search(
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
            dictionary_result = ctx._live_dictionary_search_result(query_text)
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
        handler._send_json(200, result)
        return True
    if path == "/api/search/suggest":
        query = urllib.parse.parse_qs(parsed.query)
        library, _ = ctx._get_library()
        sync = ctx._sync_search_index(library)
        result = ctx.SEARCH_INDEX.suggest(
            str((query.get("q") or [""])[0]),
            limit=ctx._query_int((query.get("limit") or ["8"])[0], 8, 1, 20),
        )
        result["sync"] = sync
        handler._send_json(200, result)
        return True
    if path == "/api/search/status":
        handler._send_json(200, ctx.SEARCH_INDEX.health())
        return True
    if path == "/api/dictionaries":
        handler._send_json(
            200,
            {
                "builtin": ctx.DICTIONARY_REGISTRY.builtin_info(),
                "dictionaries": ctx.DICTIONARY_REGISTRY.list(),
            },
        )
        return True
    if path == "/api/export/html/options":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        if not article_uid:
            raise ctx.HtmlExportError("缺少 article_uid。", 400)
        library, _ = ctx._get_library()
        handler._send_json(200, ctx.HTML_EXPORT.options(article_uid, library))
        return True
    if path.startswith("/api/export/html/tasks/"):
        remainder = path.removeprefix("/api/export/html/tasks/").strip("/")
        if remainder.endswith("/download"):
            task_id = remainder.removesuffix("/download")
            if not task_id or "/" in task_id:
                raise ctx.HtmlExportError("导出任务 ID 无效。", 400)
            file_path, task = ctx.HTML_EXPORT.task_file(task_id)
            encoded = file_path.read_bytes()
            safe_ascii = task["filename"].encode("ascii", "ignore").decode("ascii")
            handler._send_bytes(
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
            return True
        if not remainder or "/" in remainder:
            raise ctx.HtmlExportError("导出任务 ID 无效。", 400)
        handler._send_json(200, {"task": ctx.HTML_EXPORT.task(remainder)})
        return True
    return False


def _get_qa_and_annotations(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    if path == "/api/qa/thread":
        query = urllib.parse.parse_qs(parsed.query)
        thread_id = str((query.get("thread_id") or [""])[0]).strip()
        handler._send_json(200, {"thread": ctx.QA.thread(thread_id)})
        return True
    if path == "/api/qa/history":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        limit = ctx._query_int((query.get("limit") or ["100"])[0], 100, 1, 200)
        offset = ctx._query_int((query.get("offset") or ["0"])[0], 0, 0, 1_000_000)
        handler._send_json(
            200,
            ctx.QA.history_page(article_uid, limit=limit, offset=offset),
        )
        return True
    if path == "/api/annotations":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        if not article_uid:
            raise ctx.AnnotationError("缺少 article_uid。", 400)
        library, _ = ctx._get_library()
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        rows = ctx.ANNOTATIONS.list_for_article(canonical_uid, data)
        handler._send_json(200, {"article_uid": canonical_uid, "annotations": rows, "count": len(rows)})
        return True
    if path == "/api/annotations/all":
        rows = ctx.ANNOTATIONS.all()
        query = urllib.parse.parse_qs(parsed.query)
        total = len(rows)
        offset = ctx._query_int((query.get("offset") or ["0"])[0], 0, 0, 1_000_000)
        limit = (
            ctx._query_int((query.get("limit") or ["200"])[0], 200, 1, 200)
            if query.get("limit")
            else None
        )
        page = rows[offset : offset + limit] if limit else rows[offset:]
        handler._send_json(
            200,
            {
                "annotations": page,
                "count": len(page),
                "total": total,
                "limit": limit,
                "offset": offset,
            },
        )
        return True
    if path == "/api/annotations/export":
        query = urllib.parse.parse_qs(parsed.query)
        article_uid = str((query.get("article_uid") or [""])[0]).strip()
        if not article_uid:
            raise ctx.AnnotationError("缺少 article_uid。", 400)
        library, _ = ctx._get_library()
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        markdown = ctx.ANNOTATIONS.export_markdown(canonical_uid, data)
        handler._send_download_text(
            markdown,
            content_type="text/markdown; charset=utf-8",
            filename=f"annotations-{canonical_uid}.md",
        )
        return True
    return False


def dispatch_get(handler: Any, parsed: Any, path: str, ctx: Any) -> bool:
    for fn in (
        _get_system_and_jobs,
        _get_articles_and_library,
        _get_learning_and_stats,
        _get_assessment_and_rank,
        _get_search_and_export,
        _get_qa_and_annotations,
    ):
        if fn(handler, parsed, path, ctx):
            return True
    return False


def _post_system_and_data(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    if path == "/api/secrets/keychain":
        result = ctx.SECRET_STORE.store(str(body.get("model_id") or ""), str(body.get("api_key") or ""))
        handler._send_json(201, {"secret": result})
        return True
    if path.startswith("/api/data/snapshots/"):
        parts = [part for part in path.removeprefix("/api/data/snapshots/").split("/") if part]
        if len(parts) == 2 and parts[1] == "delete":
            result = ctx.DATA_SAFETY.delete_snapshot(parts[0], confirmation=body.get("confirmation"))
            handler._send_json(200, result)
            return True
        raise ctx.LibraryError("未知的快照操作。", 404)
    if path == "/api/data/snapshot":
        snapshot = ctx.DATA_SAFETY.create_snapshot(
            label=str(body.get("label") or "manual"),
            include_articles=bool(body.get("include_articles", True)),
        )
        handler._send_json(201, {"snapshot": snapshot})
        return True
    if path == "/api/data/restore/preview":
        handler._send_json(200, ctx.DATA_SAFETY.preview_restore(body.get("snapshot_id")))
        return True
    if path == "/api/data/restore":
        restored = ctx.DATA_SAFETY.restore(
            snapshot_id=body.get("snapshot_id"),
            token=body.get("token"),
            confirmation=body.get("confirmation"),
        )
        ctx._reload_persistent_state_services()
        handler._send_json(
            200,
            {**restored, "reloaded": True, "message": "数据已恢复，持久化服务已重新载入。"},
        )
        return True
    if path == "/api/data/migrations/preview":
        handler._send_json(200, ctx.DATA_SAFETY.migration_preview(body.get("target_schema")))
        return True
    if path == "/api/data/migrations/apply":
        applied = ctx.DATA_SAFETY.migration_apply(
            token=body.get("token"),
            target_schema=body.get("target_schema"),
        )
        ctx._reload_persistent_state_services()
        handler._send_json(200, applied)
        return True
    if path.startswith("/api/trash/"):
        parts = [part for part in path.removeprefix("/api/trash/").split("/") if part]
        if len(parts) != 2:
            raise ctx.LibraryError("回收区操作无效。", 400)
        trash_id, action = parts
        library, _ = ctx._get_library()
        if action == "restore":
            handler._send_json(200, library.restore_trash(trash_id))
            return True
        if action == "delete":
            if str(body.get("confirmation") or "") != "DELETE":
                raise ctx.LibraryError("永久删除需要明确确认。", 400)
            ctx.DATA_SAFETY.create_snapshot(label="pre-permanent-delete", include_articles=False)
            handler._send_json(200, library.permanently_delete_trash(trash_id))
            return True
        raise ctx.LibraryError("未知的回收区操作。", 404)
    if path == "/api/search/rebuild":
        library, _ = ctx._get_library()
        ctx.SEARCH_INDEX.clear()
        sync = ctx._sync_search_index(library, force=True)
        handler._send_json(200, {"rebuilt": True, "sync": sync, "index": ctx.SEARCH_INDEX.health()})
        return True
    if path == "/api/library-settings":
        _, updated = ctx._configure_library(body.get("library_dir"), bool(body.get("include_legacy", True)))
        handler._send_json(200, {"settings": updated, "config": handler._config_payload()})
        return True
    if path == "/api/choose-directory":
        selected = ctx._choose_directory()
        handler._send_json(200, {"canceled": not selected, "path": selected or ""})
        return True
    if path == "/api/choose-file":
        selected = ctx._choose_file()
        handler._send_json(200, {"canceled": not selected, "path": selected or ""})
        return True
    if path == "/api/dictionaries/select":
        selected = ctx._choose_file()
        if not selected:
            handler._send_json(200, {"canceled": True, "path": ""})
        else:
            handler._send_json(
                200,
                {
                    "canceled": False,
                    "path": selected,
                    "format": Path(selected).suffix.lower().lstrip("."),
                },
            )
        return True
    if path == "/api/dictionaries/register":
        row = ctx.DICTIONARY_REGISTRY.register(body)
        handler._send_json(201 if row.get("status") == "pending" else 200, {"dictionary": row})
        return True
    if path.startswith("/api/dictionaries/") and path.endswith("/prepare"):
        dictionary_id = path[len("/api/dictionaries/") : -len("/prepare")].strip("/")
        if not dictionary_id or "/" in dictionary_id:
            raise ctx.HtmlExportError("词典 ID 无效。", 400)
        collins = ctx.HTML_EXPORT._load_skill_module("collins", "collins_dict.py")
        prepared = ctx.DICTIONARY_REGISTRY.prepare(dictionary_id, collins)
        handler._send_json(200, {"dictionary": prepared})
        return True
    if path == "/api/export/html":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise ctx.HtmlExportError("缺少 article_uid。", 400)
        library, _ = ctx._get_library()
        library.read(article_uid)
        result = ctx.HTML_EXPORT.create_task(article_uid, body, library)
        task = dict(result)
        task.pop("html", None)
        handler._send_json(201, {"task": task})
        return True
    return False


def _post_articles_and_imports(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    if path == "/api/articles":
        data = body.get("data", body.get("study"))
        filename = str(body.get("filename") or "")
        library, _ = ctx._get_library()
        entry = library.save(data, filename_hint=filename, metadata={"generator": "manual-import"})
        handler._send_json(201, {"article": entry})
        return True
    if path == "/api/articles/duplicate-check":
        data = body.get("data", body.get("study"))
        library, _ = ctx._get_library()
        handler._send_json(200, library.find_duplicates(data))
        return True
    if path == "/api/import/url":
        library, _ = ctx._get_library()
        record = ctx.IMPORT_SERVICE.preview_url(body, library)
        handler._send_json(200, {"preview": record["preview"]})
        return True
    if path == "/api/import/epub/preview":
        library, _ = ctx._get_library()
        record = ctx.IMPORT_SERVICE.preview_epub(body, library)
        handler._send_json(200, {"preview": record["preview"]})
        return True
    if path == "/api/import/rss":
        library, _ = ctx._get_library()
        record = ctx.IMPORT_SERVICE.preview_rss(body, library)
        handler._send_json(200 if record["status"] == "preview" else 422, {"import": record})
        return True
    if path.startswith("/api/import/") and path.endswith("/retry"):
        import_id = path[len("/api/import/") : -len("/retry")].strip("/")
        if not import_id or "/" in import_id:
            raise ctx.ImportServiceError("导入记录 ID 无效。", 400)
        handler._send_json(200, {"import": ctx.IMPORT_SERVICE.retry(import_id)})
        return True
    return False


def _post_jobs_and_analyze(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    if path == "/api/estimate":
        article = body.get("article")
        if not isinstance(article, dict):
            raise ctx.LibraryError("缺少 article 输入。", 400)
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        _chain, estimate = ctx._submission_chain(body, options)
        handler._send_json(200, {"estimate": estimate})
        return True
    if path == "/api/test":
        with ctx._BUDGET_LOCK:
            result = ctx.test_model(body.get("api") or body)
        handler._send_json(200, result)
        return True
    if path == "/api/analyze-jobs":
        article = body.get("article")
        if not isinstance(article, dict):
            raise ctx.LibraryError("缺少 article 输入。", 400)
        article_text = str(article.get("text") or "").strip()
        if len(article_text) < 120:
            raise ctx.LibraryError("文章内容太短，至少需要一段完整的英文正文。", 400)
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
        chain, estimate = ctx._submission_chain(body, options)
        library, _ = ctx._get_library()
        with ctx._BUDGET_LOCK:
            ctx._enforce_budget(chain, estimate, options, body)
            job = ctx.JOBS.submit(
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
        handler._send_json(202, {"job": job, "estimate": estimate})
        return True
    if path == "/api/batches":
        articles = body.get("articles")
        if not isinstance(articles, list) or not articles:
            raise ctx.LibraryError("批量任务缺少 articles 数组。", 400)
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        shared_chain = body.get("models") or body.get("model_chain") or body.get("api")
        fallback_limit = int(options.get("fallback_limit") or 2)
        max_attempts = int(options.get("max_attempts") or 3)
        library, _ = ctx._get_library()
        with ctx._BUDGET_LOCK:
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
                chain_rows, estimate = ctx._submission_chain(pseudo_body, row_options)
                ctx._enforce_budget(chain_rows, estimate, row_options, body)
                estimated_rows.append(estimate)
                estimate_chains.append(chain_rows)
            confirmed = options.get("budget_confirmed", body.get("budget_confirmed")) is True
            if not confirmed and estimate_chains:
                currencies, violations = ctx._batch_budget_violations(estimated_rows, estimate_chains, options)
                if violations:
                    raise ctx.ModelError(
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
            batch = ctx.BATCHES.create(
                articles=articles,
                api_chain=shared_chain,
                options={**options, "fallback_limit": fallback_limit, "max_attempts": max_attempts},
                library=library,
                save_raw_input=body.get("save_raw_input") is True,
            )
        handler._send_json(202, {"batch": batch, "estimates": estimated_rows, "jobs": ctx.JOBS.list()})
        return True
    if path.startswith("/api/batches/"):
        parts = [part for part in path.removeprefix("/api/batches/").split("/") if part]
        if len(parts) >= 2 and parts[1] in {"pause", "resume", "cancel"}:
            batch_id, action = parts[0], parts[1]
            if action == "pause":
                batch = ctx.BATCHES.pause(batch_id)
            elif action == "resume":
                batch = ctx.BATCHES.resume(batch_id)
            else:
                batch = ctx.BATCHES.cancel_unstarted(batch_id)
            handler._send_json(200, {"batch": batch, "jobs": ctx.JOBS.list()})
            return True
        if len(parts) == 4 and parts[1] == "children" and parts[3] == "retry":
            library, _ = ctx._get_library()
            batch = ctx.BATCHES.retry_child(
                parts[0],
                parts[2],
                api_chain=body.get("models") or body.get("api"),
                library=library,
            )
            handler._send_json(200, {"batch": batch, "jobs": ctx.JOBS.list()})
            return True
        raise ctx.LibraryError("未知的批次操作。", 404)
    if path.startswith("/api/analyze-jobs/"):
        parts = [part for part in path.removeprefix("/api/analyze-jobs/").split("/") if part]
        if len(parts) == 2 and parts[1] == "retry":
            library, _ = ctx._get_library()
            job = ctx.JOBS.retry(parts[0], api_config=body.get("models") or body.get("api"), library=library)
            handler._send_json(200, {"job": job, "jobs": ctx.JOBS.list()})
            return True
        if len(parts) == 2 and parts[1] == "resolve-repair":
            job = ctx.JOBS.resolve_repair(parts[0], accept=body.get("accept") is True)
            handler._send_json(200, {"job": job, "jobs": ctx.JOBS.list()})
            return True
        raise ctx.LibraryError("未知的后台任务操作。", 404)
    if path == "/api/analyze":
        article = body.get("article")
        if not isinstance(article, dict):
            raise ctx.LibraryError("缺少 article 输入。", 400)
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
        with ctx._BUDGET_LOCK:
            chain, estimate = ctx._submission_chain(body, options)
            ctx._enforce_budget(chain, estimate, options, body)
            data, warnings, api_meta = ctx.analyze_article(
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
        library, _ = ctx._get_library()
        entry = library.save(
            data,
            metadata={
                "generator": "study-workbench",
                "prompt_version": ctx.PROMPT_VERSION,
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
        handler._send_json(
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
        return True
    return False


def _post_assessment_and_rank(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    if path == "/api/assessment/archive/delete":
        question_ids = body.get("question_ids")
        if not isinstance(question_ids, list) or not question_ids:
            raise ctx.LibraryError("缺少要删除的题目 ID。", 400)
        ctx.DATA_SAFETY.create_snapshot(label="pre-assessment-delete", include_articles=False)
        try:
            result = ctx.ASSESSMENT.delete_questions(question_ids)
        except ctx.AssessmentError as exc:
            handler._send_error_json(exc.status, str(exc))
            return True
        handler._send_json(200, {"result": result})
        return True
    if path == "/api/assessment/archive/clear":
        ctx.DATA_SAFETY.create_snapshot(label="pre-assessment-clear", include_articles=False)
        handler._send_json(200, {"result": ctx.ASSESSMENT.clear_archive()})
        return True
    if path == "/api/assessment/start":
        kind = str(body.get("kind") or "standard")
        if kind not in ctx.TEST_LENGTHS:
            raise ctx.LibraryError("测试类型无效，可选 quick/standard/deep/article。", 400)
        question_source = str(body.get("question_source") or "auto")
        if question_source not in {"auto", "local", "model"}:
            raise ctx.LibraryError("题目来源无效，可选 auto/local/model。", 400)
        exam_article = None
        if kind == "article":
            article_id = str(body.get("article_id") or "")
            library, _ = ctx._get_library()
            data, entry = library.read(article_id)
            canonical_id = str(entry.get("id") or article_id)
            exam_article = {
                "article_id": canonical_id,
                "article_title": entry.get("title") or "",
                "questions": ctx._article_exam_questions(data, canonical_id, entry.get("title") or ""),
            }
            if len(exam_article["questions"]) < 6:
                raise ctx.LibraryError("这篇文章可用于考试的选择/填空练习少于 6 道，无法开始文章挑战。", 409)
        models = None
        if kind != "article":
            models = body.get("models") or body.get("api")
            if question_source == "model" and not models:
                raise ctx.LibraryError("模型扩展模式需要配置模型；可改用本地题库继续。", 400)
        include_ai = bool(body.get("include_ai"))
        try:
            max_generation_calls = int(body.get("max_generation_calls") or 18)
        except (TypeError, ValueError):
            raise ctx.LibraryError("本场最大调用次数必须是整数。", 400)
        if not 1 <= max_generation_calls <= 64:
            raise ctx.LibraryError("本场最大调用次数必须在 1 到 64 之间。", 400)
        profile = ctx.PROFILE.view()
        session = ctx.ASSESSMENT.start(
            kind,
            include_ai=include_ai,
            exam_article=exam_article,
            models=models,
            question_source=question_source,
            max_generation_calls=max_generation_calls,
            allow_generation_repair=body.get("allow_generation_repair", True) is not False,
            initial_theta=float(profile.get("theta") or 0.0),
            initial_uncertainty=float(profile.get("uncertainty") or 1.0),
        )
        ctx._track_exam_job(session, kind)
        handler._send_json(201, session)
        return True
    if path == "/api/assessment/answer":
        ai_chain = body.get("models") or body.get("api")
        session = ctx.ASSESSMENT.answer(body.get("answer"), ai_chain=ai_chain)
        if session.get("status") == "finished":
            result = ctx.ASSESSMENT.result()
            session["rank_update"] = ctx._apply_exam_result(result)
            session["profile"] = ctx.PROFILE.view()
        handler._send_json(200, session)
        return True
    if path == "/api/assessment/next":
        models = body.get("models") or body.get("api")
        if models:
            ctx.ASSESSMENT.set_exam_chain(models)
        handler._send_json(200, ctx.ASSESSMENT.next())
        return True
    if path == "/api/assessment/abandon":
        handler._send_json(200, ctx.ASSESSMENT.abandon())
        return True
    if path == "/api/assessment/finish":
        result = ctx.ASSESSMENT.result()
        rank_result = ctx._apply_exam_result(result)
        handler._send_json(200, {"result": result, "rank_update": rank_result, "profile": ctx.PROFILE.view()})
        return True
    if path == "/api/rank/check":
        kind = str(body.get("kind") or "standard")
        if kind not in ctx.TEST_LENGTHS:
            raise ctx.LibraryError("考试类型无效。", 400)
        exam_article = None
        if kind == "article":
            article_id = str(body.get("article_id") or "")
            library, _ = ctx._get_library()
            data, entry = library.read(article_id)
            canonical_id = str(entry.get("id") or article_id)
            exam_article = {
                "article_id": canonical_id,
                "article_title": entry.get("title") or "",
                "questions": ctx._article_exam_questions(data, canonical_id, entry.get("title") or ""),
            }
        models = None
        if kind != "article":
            models = body.get("models") or body.get("api")
            if not models:
                raise ctx.LibraryError("实时出题需要模型配置。请先在设置中配置模型。", 400)
        profile = ctx.PROFILE.view()
        session = ctx.ASSESSMENT.start(
            kind,
            include_ai=bool(body.get("include_ai")),
            exam_article=exam_article,
            models=models,
            initial_theta=float(profile.get("theta") or 0.0),
            initial_uncertainty=float(profile.get("uncertainty") or 1.0),
        )
        ctx._track_exam_job(session, kind)
        handler._send_json(201, session)
        return True
    if path == "/api/rank/evidence":
        updated = ctx.PROFILE.record_evidence(body)
        daily = ctx.PROFILE.maybe_apply_daily()
        handler._send_json(200, {"evidence": updated, "daily": daily, "profile": ctx.PROFILE.view()})
        return True
    return False


def _post_learning_and_notebook(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    if path == "/api/plan/sessions":
        result = ctx._today_plan(
            local_date=body.get("date") or "",
            timezone_name=body.get("timezone") or "UTC",
            rebuild=bool(body.get("rebuild")),
        )
        handler._send_json(201, result)
        return True
    if path.startswith("/api/plan/sessions/"):
        parts = [part for part in path.removeprefix("/api/plan/sessions/").split("/") if part]
        if len(parts) == 2 and parts[1] == "start":
            handler._send_json(200, {"plan": ctx.PLAN.start(parts[0])})
            return True
        if len(parts) == 2 and parts[1] == "complete":
            plan, already = ctx.PLAN.complete_session(parts[0], actual_minutes=body.get("actual_minutes"))
            handler._send_json(200, {"plan": plan, "already_completed": already})
            return True
        if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "complete":
            plan, already = ctx.PLAN.complete_task(
                parts[0],
                parts[2],
                actual_minutes=body.get("actual_minutes"),
            )
            if not already:
                ctx._record_plan_task_completion(plan, parts[2])
            handler._send_json(200, {"plan": plan, "task_id": parts[2], "already_completed": already})
            return True
        raise ctx.LibraryError("未知的今日计划操作。", 404)
    if path == "/api/learning-stats":
        library, _ = ctx._get_library()
        progress = body.get("progress") if isinstance(body.get("progress"), dict) else {}
        state_payload = ctx.LEARNING_STATE.learning_payload(progress)
        handler._send_json(200, {"stats": library.learning_stats(state_payload)})
        return True
    if path == "/api/state/attempts":
        handler._send_json(201, ctx.LEARNING_STATE.record_attempt(body))
        return True
    if path == "/api/state/activity":
        handler._send_json(201, ctx.LEARNING_STATE.record_activity(body))
        return True
    if path == "/api/state/sync":
        handler._send_json(200, ctx.LEARNING_STATE.sync(body.get("operations")))
        return True
    if path == "/api/state/migrate-local":
        handler._send_json(200, ctx.LEARNING_STATE.migrate_local(body))
        return True
    if path == "/api/notebook/items":
        item = ctx.NOTEBOOK.add_item(body)
        handler._send_json(201, {"item": item, "summary": ctx.NOTEBOOK.summary()})
        return True
    if path == "/api/notebook/items/remove-batch":
        terms = body.get("terms")
        if not isinstance(terms, list) or not terms:
            raise ctx.LibraryError("缺少要移除的词汇列表。", 400)
        ctx.DATA_SAFETY.create_snapshot(label="pre-notebook-delete", include_articles=False)
        result = ctx.NOTEBOOK.remove_items(terms)
        handler._send_json(200, {"result": result, "summary": ctx.NOTEBOOK.summary()})
        return True
    if path == "/api/notebook/items/from-text":
        term = " ".join(str(body.get("term") or "").split())
        if not term:
            raise ctx.LibraryError("缺少要收藏的表达。", 400)
        context = body.get("context") if isinstance(body.get("context"), dict) else {}
        entry = ctx.find_headword(ctx._dictionary_index_path(), term)
        if not entry:
            raise ctx.LibraryError(f"柯林斯词典未收录“{term}”，无法自动添加释义。", 409)
        custom_example = ""
        if entry.get("example_en"):
            custom_example = entry["example_en"]
            if entry.get("example_cn"):
                custom_example += f"（{entry['example_cn']}）"
        article_id = str(context.get("article_id") or "")
        item = ctx.NOTEBOOK.add_item(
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
        ctx.STATS.record_activity({"vocab_saved": 1})
        handler._send_json(
            201,
            {"item": item, "dictionary": entry, "summary": ctx.NOTEBOOK.summary()},
        )
        return True
    if path == "/api/notebook/patterns":
        handler._send_json(201, {"pattern": ctx.NOTEBOOK.add_pattern(body)})
        return True
    if path.startswith("/api/notebook/patterns/") and path.endswith("/attempts"):
        pattern_id = path[len("/api/notebook/patterns/") : -len("/attempts")].strip("/")
        if not pattern_id or "/" in pattern_id:
            raise ctx.LibraryError("无效的句型 ID。", 400)
        user_sentence = " ".join(str(body.get("user_sentence") or "").split())
        if not user_sentence:
            raise ctx.NotebookError("请先写出仿写句子。", 400)
        pattern = next(
            (
                item
                for item in ctx.NOTEBOOK.patterns()
                if str(item.get("id") or "") == pattern_id
            ),
            None,
        )
        if not pattern:
            raise ctx.NotebookError("句型收藏中没有这个条目。", 404)
        raw_chain = body.get("models") or body.get("model_chain") or body.get("api")
        attempt_body = dict(body)
        if raw_chain:
            chain = ctx.normalize_model_chain(
                raw_chain,
                fallback_limit=0,
                max_attempts=1,
            )
            if not chain:
                raise ctx.ModelError(
                    "请先在设置中配置可用于评分的模型。",
                    400,
                    kind="config",
                )
            slots = [
                str(slot.get("name") if isinstance(slot, dict) else slot)
                for slot in (pattern.get("slots") or [])
                if str(slot.get("name") if isinstance(slot, dict) else slot).strip()
            ]
            verdict = ctx.judge_free_answer(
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
        attempt = ctx.NOTEBOOK.create_pattern_attempt(pattern_id, attempt_body)
        ctx.STATS.record_activity({"pattern_reviewed": 1})
        if attempt.get("ai_review"):
            ctx.PROFILE.record_evidence(
                {
                    "pattern_reviewed": 1,
                    "pattern_review_success": (
                        1 if attempt["ai_review"].get("correct") else 0
                    ),
                }
            )
        handler._send_json(201, {"attempt": attempt})
        return True
    if path == "/api/notebook/patterns/remove-batch":
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids:
            raise ctx.LibraryError("缺少要移除的句型列表。", 400)
        ctx.DATA_SAFETY.create_snapshot(label="pre-pattern-delete", include_articles=False)
        handler._send_json(200, {"result": ctx.NOTEBOOK.remove_patterns(ids)})
        return True
    if path == "/api/notebook/review":
        term = str(body.get("term") or "")
        quality = int(body.get("quality") or 0)
        if not term:
            raise ctx.LibraryError("缺少要复习的词汇。", 400)
        item = ctx.NOTEBOOK.review(term, quality)
        ctx.STATS.record_activity({"vocab_reviewed": 1})
        ctx.PROFILE.record_evidence({"vocab_reviewed": 1, "vocab_review_success": 1 if quality >= 3 else 0})
        handler._send_json(200, {"item": item})
        return True
    if path == "/api/notebook/patterns/review":
        pattern_id = str(body.get("id") or "")
        quality = int(body.get("quality") or 0)
        pattern = ctx.NOTEBOOK.review_pattern(pattern_id, quality)
        ctx.STATS.record_activity({"pattern_reviewed": 1})
        ctx.PROFILE.record_evidence({"pattern_reviewed": 1, "pattern_review_success": 1 if quality >= 3 else 0})
        handler._send_json(200, {"pattern": pattern})
        return True
    if path == "/api/stats/activity":
        recorded = ctx.STATS.record_activity(body)
        ctx.PROFILE.record_evidence(
            {
                key: body.get(key)
                for key in (
                    "articles_read",
                    "comprehension_done",
                    "comprehension_correct",
                    "practice_done",
                    "practice_correct",
                    "vocab_reviewed",
                    "pattern_reviewed",
                    "hints_used",
                    "writing_score",
                )
                if body.get(key) is not None
            }
        )
        handler._send_json(200, {"recorded": recorded, "streak_days": ctx.STATS.streak()})
        return True
    return False


def _post_qa_and_annotations(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    if path == "/api/qa":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise ctx.QAServiceError("缺少 article_uid。", 400)
        raw_chain = body.get("models") or body.get("model_chain") or body.get("api")
        if not raw_chain:
            raise ctx.QAServiceError("原文问答需要先配置模型。", 400, kind="config")
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        chain = ctx.normalize_model_chain(
            raw_chain,
            fallback_limit=ctx._query_int(options.get("fallback_limit", body.get("fallback_limit", 2)), 2, 0, 8),
            max_attempts=ctx._query_int(options.get("max_attempts", body.get("max_attempts", 3)), 3, 1, 9),
        )
        library, _ = ctx._get_library()
        data, entry = library.read(article_uid)
        article_uid = str(entry.get("article_uid") or entry.get("id") or article_uid)
        article_hash = str(entry.get("content_hash") or "")
        selection = body.get("selection") if isinstance(body.get("selection"), dict) else None
        estimate = ctx.QA.estimate(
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
            handler._send_json(200, estimate)
            return True
        ctx._enforce_budget(chain, estimate, options, body)
        answer = ctx.QA.answer(
            article_uid,
            article_hash,
            data,
            body.get("paragraph_index"),
            body.get("question"),
            chain,
            thread_id=str(body.get("thread_id") or ""),
            selection=selection,
        )
        handler._send_json(
            200 if answer.get("cache_hit") else 201,
            {**answer, "article_uid": article_uid, "estimate": estimate},
        )
        return True
    if path == "/api/annotations":
        article_uid = str(body.get("article_uid") or "").strip()
        if not article_uid:
            raise ctx.AnnotationError("缺少 article_uid。", 400)
        library, _ = ctx._get_library()
        data, entry = library.read(article_uid)
        canonical_uid = str(entry.get("article_uid") or entry.get("id") or "")
        annotation = ctx.ANNOTATIONS.create({**body, "article_uid": canonical_uid}, data)
        handler._send_json(201, {"annotation": annotation})
        return True
    return False


def dispatch_post(handler: Any, path: str, body: dict, ctx: Any) -> bool:
    for fn in (
        _post_system_and_data,
        _post_articles_and_imports,
        _post_jobs_and_analyze,
        _post_assessment_and_rank,
        _post_learning_and_notebook,
        _post_qa_and_annotations,
    ):
        if fn(handler, path, body, ctx):
            return True
    return False


def dispatch_patch(handler: Any, path: str, ctx: Any) -> bool:
    if path.startswith("/api/annotations/"):
        annotation_id = path.removeprefix("/api/annotations/").strip("/")
        if not annotation_id or "/" in annotation_id:
            raise ctx.AnnotationError("批注 ID 无效。", 400)
        body = handler._read_json_body()
        current = ctx.ANNOTATIONS.get(annotation_id)
        library, _ = ctx._get_library()
        data, _entry = library.read(str(current.get("article_uid") or ""))
        updated = ctx.ANNOTATIONS.update(annotation_id, body, data)
        handler._send_json(200, {"annotation": updated})
        return True
    if path == "/api/plan/preferences":
        body = handler._read_json_body()
        preferences = ctx.PLAN.update_preferences(body)
        result: dict[str, Any] = {"preferences": preferences}
        if body.get("rebuild_today"):
            result.update(
                ctx._today_plan(
                    local_date=body.get("date") or "",
                    timezone_name=body.get("timezone") or "UTC",
                    rebuild=True,
                )
            )
        handler._send_json(200, result)
        return True
    if path == "/api/stats/weekly-goals":
        body = handler._read_json_body()
        handler._send_json(200, {"goals": ctx.WEEKLY.update_goals(body)})
        return True
    if path.startswith("/api/state/articles/"):
        article_uid = path.removeprefix("/api/state/articles/").strip("/")
        if not article_uid or "/" in article_uid:
            raise ctx.LearningStateError("无效的 article_uid。", 400)
        body = handler._read_json_body()
        handler._send_json(200, ctx.LEARNING_STATE.patch_article(article_uid, body))
        return True
    return False


def dispatch_delete(handler: Any, path: str, ctx: Any) -> bool:
    if path.startswith("/api/secrets/keychain/"):
        model_id = path.removeprefix("/api/secrets/keychain/").strip("/")
        handler._send_json(200, {"secret": ctx.SECRET_STORE.delete(model_id)})
        return True
    if path == "/api/analyze-jobs":
        handler._send_json(200, {"cleared": ctx.JOBS.clear_finished()})
        return True
    if path.startswith("/api/qa/threads/"):
        thread_id = path.removeprefix("/api/qa/threads/").strip("/")
        if not thread_id or "/" in thread_id:
            raise ctx.QAServiceError("问答会话 ID 无效。", 400)
        handler._send_json(200, ctx.QA.delete_thread(thread_id))
        return True
    if path.startswith("/api/annotations/"):
        annotation_id = path.removeprefix("/api/annotations/").strip("/")
        if not annotation_id or "/" in annotation_id:
            raise ctx.AnnotationError("批注 ID 无效。", 400)
        handler._send_json(200, ctx.ANNOTATIONS.delete(annotation_id))
        return True
    if path.startswith("/api/notebook/items/"):
        term = urllib.parse.unquote(path.removeprefix("/api/notebook/items/")).strip("/")
        if not term:
            raise ctx.LibraryError("缺少要移除的词汇。", 400)
        ctx.DATA_SAFETY.create_snapshot(label="pre-notebook-delete", include_articles=False)
        handler._send_json(200, ctx.NOTEBOOK.remove_item(term))
        return True
    if path.startswith("/api/notebook/patterns/"):
        pattern_id = path.removeprefix("/api/notebook/patterns/").strip("/")
        if not pattern_id or "/" in pattern_id:
            raise ctx.LibraryError("无效的句型 ID。", 400)
        ctx.DATA_SAFETY.create_snapshot(label="pre-pattern-delete", include_articles=False)
        handler._send_json(200, ctx.NOTEBOOK.remove_pattern(pattern_id))
        return True
    prefix = "/api/articles/"
    if path.startswith(prefix):
        article_id = path.removeprefix(prefix).strip("/")
        if not article_id or "/" in article_id:
            raise ctx.LibraryError("无效的文章 ID。", 400)
        library, _ = ctx._get_library()
        ctx.DATA_SAFETY.create_snapshot(label="pre-article-delete", include_articles=False)
        handler._send_json(200, library.delete(article_id))
        return True
    return False
