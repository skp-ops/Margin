"""The HTTP handler: guards, streaming, and route dispatch wiring.

Route functions receive the request handler for streaming/file responses and
build framework-independent ``Response`` objects for everything else; this
module turns those responses back into ``http.server`` bytes.
"""

from __future__ import annotations

import html
import json
import mimetypes
import sys
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import workbench.api.routes as api_routes
import workbench.api.static as static
from workbench.app.services import get_library, hydrate_request_models
from workbench.core.paths import DATA_ROOT, WEB_ROOT, WORKSPACE_ROOT
from workbench.core.persistence import StateStorageError
from workbench.learner.levels import MAX_LEVEL, xp_for_level
from workbench.learner.plan import StudyPlanError
from workbench.learner.profile import ProfileError
from workbench.learner.retest import RetestError
from workbench.learner.state import LearningStateError
from workbench.learner.weekly import WeeklyGuidanceError
from workbench.library.exporter import HtmlExportError
from workbench.library.importer import ImportServiceError
from workbench.library.store import LibraryError
from workbench.llm.client import ModelError, assign_exercise_paragraphs
from workbench.llm.focus import FOCUS_PRESETS
from workbench.llm.prompts import (
    EXERCISE_LEVEL_LABELS,
    EXERCISE_LEVELS,
    PROMPT_VERSION,
)
from workbench.notes.annotations import AnnotationError
from workbench.notes.notebook import NotebookError
from workbench.platform.data_safety import DataSafetyError
from workbench.platform.security import SecurityError, SecretStoreError
from workbench.qa.service import QAServiceError
from workbench.render.inject import (
    inject_annotation_bridge,
    inject_notebook_collector,
    inject_stable_study_storage,
)
from workbench.search.index import SearchIndexError


MAX_REQUEST_BYTES = 30 * 1024 * 1024


class WorkbenchHandler(BaseHTTPRequestHandler):
    server_version = "PeriodicalWorkbench/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        message = fmt % args
        # Request bodies and authorization values are never included in this log.
        sys.stderr.write(f"[workbench] {self.log_date_time_string()} {message}\n")

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), bluetooth=()",
        )
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self' data:; connect-src 'self'; frame-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'self'",
        )
        self.send_header("Set-Cookie", self.server.ctx.request_guard.cookie_header())

    def _guard_request(self) -> bool:
        try:
            self.server.ctx.request_guard.validate_request(
                self.command,
                self.headers,
                int(self.server.server_port),
            )
            return True
        except SecurityError as exc:
            # Do not keep an unread JSON body on a persistent connection; it
            # would otherwise be parsed as the next request line and could
            # leak request content through the HTTP parser log.
            self.close_connection = True
            static.send_error_json(self, exc.status, str(exc))
            return False




    def _read_json_body(self) -> dict:
        content_type = self.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            raise LibraryError("请求必须使用 application/json。", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise LibraryError("无效的 Content-Length。", 400) from exc
        if length <= 0:
            raise LibraryError("请求体为空。", 400)
        if length > MAX_REQUEST_BYTES:
            raise LibraryError("请求体过大，文章或 JSON 超过 30 MB。", 413)
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LibraryError("请求体不是有效的 UTF-8 JSON。", 400) from exc
        if not isinstance(value, dict):
            raise LibraryError("请求体顶层必须是 JSON 对象。", 400)
        return value





    def _stream_jobs(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._common_headers()
        self.end_headers()
        self.close_connection = True
        ctx = self.server.ctx
        ctx = self.server.ctx
        previous = ""
        last_heartbeat = time.monotonic()
        while True:
            jobs = ctx.jobs.list()
            batches = ctx.batches.list()
            payload = json.dumps(
                {"jobs": jobs, "batches": batches, "queue_paused": ctx.jobs.paused},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if payload != previous:
                self.wfile.write(f"event: jobs\ndata: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                previous = payload
                last_heartbeat = time.monotonic()
            elif time.monotonic() - last_heartbeat >= 8:
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                last_heartbeat = time.monotonic()
            time.sleep(0.6)


    def _config_payload(self) -> dict:
        ctx = self.server.ctx
        dictionary = ctx.renderer.dictionary_script
        _, settings = get_library(ctx)
        return {
            "app": "Periodical Study Workbench",
            "brand": "Margin",
            "product_name": "Margin 深读工作台",
            "version": "2.0.0",
            "code_fingerprint": ctx.code_fingerprint,
            "prompt_version": PROMPT_VERSION,
            "skill_available": ctx.renderer.skill_dir is not None,
            "skill_path": str(ctx.renderer.skill_dir) if ctx.renderer.skill_dir else "",
            "dictionary_available": dictionary is not None,
            "dictionary_path": str(dictionary) if dictionary else "",
            "study_dir": settings["library_dir"],
            "library_dir": settings["library_dir"],
            "workspace_root": str(WORKSPACE_ROOT),
            "scan_roots": [
                str(path)
                for path in [Path(settings["library_dir"])]
                if path.exists()
            ],
            "api_modes": ["chat", "responses"],
            "key_storage": {
                "default": "session",
                "modes": ["session", "keychain", "none"],
                "keychain_available": ctx.secret_store.available,
                "keychain_service": ctx.secret_store.service,
            },
            "fallback_defaults": {
                "fallback_limit": 2,
                "max_attempts": 3,
                "local_repair_limit": 2,
                "whole_retry_limit": 1,
            },
            "analysis_depths": [
                {
                    "value": "basic",
                    "label": "基础解析",
                    "description": "入门到初级：完整直译、高频词与基础句型也讲；练习数量按所选档位由模型决定。",
                },
                {
                    "value": "standard",
                    "label": "标准解析",
                    "description": "中级：只挑值得掌握的表达、自然译文；练习数量与题型配比按所选档位。",
                },
                {
                    "value": "advanced",
                    "label": "高阶解析",
                    "description": "中高级以上：只讲抽象表达与复杂句式、英文优先；练习数量按所选档位。",
                },
            ],
            "exercise_levels": [
                {
                    "id": level,
                    "label": EXERCISE_LEVEL_LABELS[level],
                    "description": {
                        "few": "每 1000 词约 4–6 道，单次调用最多 12 道。",
                        "medium": "每 1000 词约 8–12 道，单次调用最多 24 道；默认档位。",
                        "many": "每 1000 词约 14–20 道，单次调用最多 40 道。",
                    }[level],
                }
                for level in EXERCISE_LEVELS
            ],
            "focus_presets": [
                {
                    "id": preset["id"],
                    "label": preset["label"],
                    "description": preset["description"],
                }
                for preset in FOCUS_PRESETS
            ],
            "levels": {
                "max_level": MAX_LEVEL,
                "xp_for_level": {
                    str(level): xp_for_level(level)
                    for level in (1, 2, 3, 5, 10, 20, 50, 100, 200, 500, MAX_LEVEL)
                },
            },
            "batch_dir": str(DATA_ROOT / "batches"),
            "job_persistence": str(DATA_ROOT / "jobs" / "jobs.json"),
        }

    def _send_study_html(self, article_id: str) -> None:
        ctx = self.server.ctx
        library, _ = get_library(ctx)
        data, entry = library.read(article_id)
        cache_key = (
            str(entry.get("article_uid") or entry.get("id") or article_id),
            int(entry.get("file_mtime_ns") or 0),
            int(entry.get("file_size") or 0),
            str(entry.get("content_hash") or ""),
            str(ctx.renderer.skill_dir or ""),
        )
        cached = ctx.renderer.get_cached(cache_key)
        if cached is not None:
            static.send_html(self, cached)
            return
        try:
            # Exercises without a paragraph anchor render as "P-?"; back-fill
            # anchors at render time so both old and new articles are covered.
            data = assign_exercise_paragraphs(data)
            study_html = ctx.renderer.render(data)
        except Exception as exc:
            message = html.escape(f"精读渲染器不可用：{exc}")
            fallback = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
            <title>精读渲染失败</title><body style="font-family:system-ui;padding:48px;background:#f4f1ea;color:#182238">
            <h1>精读渲染失败</h1><p>{message}</p>
            <p>请重新下载完整项目，确认 <code>study_workbench/skill/english-periodical-study</code> 未被删除。</p></body></html>"""
            static.send_html(self, fallback, 503)
            return
        study_html = inject_stable_study_storage(study_html, data, entry)
        study_html = inject_notebook_collector(
            study_html,
            data,
            str(entry.get("id") or article_id),
        )
        study_html = inject_annotation_bridge(study_html, entry)
        ctx.renderer.put_cached(cache_key, study_html)
        static.send_html(self, study_html)

    def do_GET(self) -> None:
        if not self._guard_request():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path.startswith("/api/"):
                response = api_routes.dispatch_get(self, parsed, path, self.server.ctx)
                if response is not None:
                    static.send_response(self, response)
                    return
            static.serve_static(self, path)
        except LibraryError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except HtmlExportError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            static.send_error_json(self, getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except WeeklyGuidanceError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except SearchIndexError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except QAServiceError as exc:
            static.send_error_json(self, exc.status, str(exc), details=exc.details)
        except LearningStateError as exc:
            static.send_error_json(self, exc.status, str(exc), details=exc.details)
        except (
            ProfileError,
            RetestError,
            NotebookError,
            AnnotationError,
        ) as exc:
            static.send_error_json(self, getattr(exc, "status", 400), str(exc))
        except SecretStoreError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            static.send_error_json(self, 500, "服务端发生意外错误。", details=str(exc))

    def do_POST(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            body = hydrate_request_models(self.server.ctx, self._read_json_body())
            response = api_routes.dispatch_post(self, path, body, self.server.ctx)
            if response is not None:
                static.send_response(self, response)
                return
            raise LibraryError("接口不存在。", 404)
        except ModelError as exc:
            static.send_error_json(self, exc.status, str(exc), details=exc.details)
        except LibraryError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except HtmlExportError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except ImportServiceError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            static.send_error_json(self, getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except LearningStateError as exc:
            static.send_error_json(self, exc.status, str(exc), details=exc.details)
        except QAServiceError as exc:
            static.send_error_json(self, exc.status, str(exc), details=exc.details)
        except (
            ProfileError,
            RetestError,
            NotebookError,
            AnnotationError,
            SearchIndexError,
        ) as exc:
            static.send_error_json(self, getattr(exc, "status", 400), str(exc))
        except SecretStoreError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            static.send_error_json(self, 500, "处理请求时发生意外错误。", details=str(exc))

    def do_PATCH(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            response = api_routes.dispatch_patch(self, path, self.server.ctx)
            if response is not None:
                static.send_response(self, response)
                return
            raise LibraryError("接口不存在。", 404)
        except LearningStateError as exc:
            static.send_error_json(self, exc.status, str(exc), details=exc.details)
        except LibraryError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            static.send_error_json(self, getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except WeeklyGuidanceError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except AnnotationError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except SecretStoreError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            static.send_error_json(self, 500, "处理请求时发生意外错误。", details=str(exc))

    def do_DELETE(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            response = api_routes.dispatch_delete(self, path, self.server.ctx)
            if response is not None:
                static.send_response(self, response)
                return
            raise LibraryError("接口不存在。", 404)
        except LibraryError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except NotebookError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except AnnotationError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except SecretStoreError as exc:
            static.send_error_json(self, exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            static.send_error_json(self, getattr(exc, "status", 409), str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            static.send_error_json(self, 500, "移除文章时发生意外错误。", details=str(exc))

    def do_OPTIONS(self) -> None:
        if not self._guard_request():
            return
        static.send_error_json(self, 403, "本地工作台不支持跨域请求。")

    def do_HEAD(self) -> None:
        """Support lightweight browser and proxy capability checks."""
        if not self._guard_request():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path == "/api/health":
                encoded = json.dumps(
                    {"ok": True, "renderer": self.server.ctx.renderer.skill_dir is not None},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self._common_headers()
                self.end_headers()
                return
            if path == "/api/dictionary.js":
                dictionary = self.server.ctx.renderer.dictionary_script
                if not dictionary:
                    raise LibraryError("未配置离线词典。", 404)
                size = dictionary.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript; charset=utf-8")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "public, max-age=3600")
                self._common_headers()
                self.end_headers()
                return
            relative = "index.html" if path in {"", "/"} else path.lstrip("/")
            if relative.startswith("assets/"):
                relative = relative.removeprefix("assets/")
            candidate = (WEB_ROOT / relative).resolve()
            if WEB_ROOT.resolve() not in candidate.parents and candidate != WEB_ROOT.resolve():
                raise LibraryError("无效的资源路径。", 404)
            if not candidate.is_file():
                raise LibraryError("页面或资源不存在。", 404)
            size = candidate.stat().st_size
            content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-cache")
            self._common_headers()
            self.end_headers()
        except LibraryError as exc:
            static.send_error_json(self, exc.status, str(exc))


