#!/usr/bin/env python3
"""Local web server for the Periodical multi-study workbench."""

from __future__ import annotations

import argparse
import errno
import hashlib
import html
import importlib.util
import json
import mimetypes
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import workbench.api.http as api_http
import workbench.api.routes as api_routes
import workbench.api.study_bridge as study_bridge
from workbench.app.context import AppContext
from workbench.app.services import (
    dictionary_index_path,
    get_library,
    hydrate_request_models,
)
from workbench.core.paths import (
    APP_DIR,
    BUNDLED_SKILL_DIR,
    DATA_ROOT,
    RUNTIME_PACKAGE_DIR,
    STUDY_DIR,
    WEB_ROOT,
    WORKSPACE_ROOT,
    WORKSPACE_SETTINGS_FILE,
)
from workbench.core.persistence import StateStorageError, UsageLedger
from workbench.jobs.analysis import AnalysisJobManager
from workbench.jobs.batches import BatchManager
from workbench.learner.levels import MAX_LEVEL, xp_for_level
from workbench.learner.plan import StudyPlanError, TodayPlanManager
from workbench.learner.retest import RetestError
from workbench.learner.profile import LearnerProfile, ProfileError
from workbench.learner.state import LearningStateError, LearningStateStore
from workbench.learner.stats import StatsAggregator
from workbench.learner.weekly import WeeklyGuidance, WeeklyGuidanceError
from workbench.library.difficulty import DifficultyIndex
from workbench.library.exporter import DictionaryRegistry, HtmlExportError, HtmlExportService
from workbench.library.importer import ImportService, ImportServiceError
from workbench.library.index import ArticleIndex
from workbench.library.store import LibraryError, StudyLibrary
from workbench.llm.client import ModelError, assign_exercise_paragraphs
from workbench.llm.prompts import PROMPT_VERSION
from workbench.notes.annotations import AnnotationError, AnnotationManager
from workbench.notes.notebook import Notebook, NotebookError
from workbench.platform.data_safety import DataSafetyError, DataSafetyManager
from workbench.platform.security import (
    KeychainSecretStore,
    LocalRequestGuard,
    SecretStoreError,
    SecurityError,
)
from workbench.qa.service import QAService, QAServiceError
from workbench.search.index import SearchIndex, SearchIndexError


def _code_fingerprint() -> str:
    digest = hashlib.sha256()
    runtime_paths = list(APP_DIR.glob("*.py"))
    runtime_paths.extend(RUNTIME_PACKAGE_DIR.rglob("*.py"))
    runtime_paths.extend((BUNDLED_SKILL_DIR / "scripts").glob("*.py"))
    runtime_paths.extend((BUNDLED_SKILL_DIR / "assets").glob("*"))
    for path in sorted(runtime_paths):
        try:
            digest.update(path.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()


SERVER_CODE_FINGERPRINT = _code_fingerprint()
MAX_REQUEST_BYTES = 30 * 1024 * 1024
REQUEST_GUARD = LocalRequestGuard()
SECRET_STORE = KeychainSecretStore()


def _locate_skill_dir() -> Path | None:
    """Return the renderer bundled with this checkout.

    Study rendering must not depend on a developer's Codex installation. The
    runtime is versioned with the workbench so downloaded projects behave the
    same on every machine.
    """
    try:
        required = (
            BUNDLED_SKILL_DIR / "scripts" / "generate_html.py",
            BUNDLED_SKILL_DIR / "assets" / "study.js",
            BUNDLED_SKILL_DIR / "assets" / "study.css",
        )
        if all(path.is_file() for path in required):
            return BUNDLED_SKILL_DIR.resolve()
    except OSError:
        pass
    return None


class SkillRenderer:
    """Render with the project-bundled study runtime without writing HTML files."""

    def __init__(self) -> None:
        self.skill_dir = _locate_skill_dir()
        self._module: Any = None
        self._lock = threading.Lock()
        self._render_cache: OrderedDict[tuple[str, int, int, str, str], str] = OrderedDict()
        self._render_cache_limit = 32
        self.error = ""
        if not self.skill_dir:
            self.error = "项目内置精读渲染器不完整。"

    @property
    def dictionary_script(self) -> Path | None:
        if not self.skill_dir:
            return None
        candidates = [
            self.skill_dir / "dict" / "柯林斯高阶英汉词典.mdx.browser-index.js",
            self.skill_dir / "dict" / "collins.sqlite.browser-index.js",
        ]
        for path in candidates:
            try:
                if path.exists():
                    return path
            except OSError:
                continue
        return None

    def _load_module(self):
        if self._module is not None:
            return self._module
        if not self.skill_dir:
            raise RuntimeError(self.error)
        with self._lock:
            if self._module is not None:
                return self._module
            scripts_dir = str(self.skill_dir / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            source = self.skill_dir / "scripts" / "generate_html.py"
            spec = importlib.util.spec_from_file_location("periodical_generate_html", source)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"无法载入精读渲染器：{source}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            self._module = module
            return module

    def render(self, data: dict) -> str:
        module = self._load_module()
        dictionary = self.dictionary_script
        if dictionary:
            return module.build_html(
                data,
                dictionary_mode="external",
                dictionary_source_path=str(dictionary),
                dictionary_source_url="/api/dictionary.js",
            )
        return module.build_html(data, dictionary_mode="none")

    def get_cached(self, key: tuple[str, int, int, str, str]) -> str | None:
        with self._lock:
            cached = self._render_cache.get(key)
            if cached is not None:
                self._render_cache.move_to_end(key)
            return cached

    def put_cached(self, key: tuple[str, int, int, str, str], html_text: str) -> None:
        with self._lock:
            self._render_cache[key] = html_text
            self._render_cache.move_to_end(key)
            while len(self._render_cache) > self._render_cache_limit:
                self._render_cache.popitem(last=False)


def _make_library(library_dir: Path) -> StudyLibrary:
    return StudyLibrary(WORKSPACE_ROOT, library_dir)


def _load_workspace_settings() -> dict:
    default = {
        "library_dir": str(STUDY_DIR),
    }
    try:
        stored = json.loads(WORKSPACE_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return default
    if not isinstance(stored, dict):
        return default
    raw_path = str(stored.get("library_dir") or "").strip()
    if raw_path:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = WORKSPACE_ROOT / path
        path = path.resolve()
        if path.is_dir() and path != Path("/"):
            default["library_dir"] = str(path)
    return default


def _desktop_notification(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    script = (
        "on run argv\n"
        "display notification (item 2 of argv) with title (item 1 of argv)\n"
        "end run"
    )
    subprocess.run(
        ["osascript", "-e", script, title, message],
        check=False,
        capture_output=True,
        timeout=4,
    )


def _dictionary_index_path_for_renderer(renderer: SkillRenderer) -> Path | None:
    return dictionary_index_path(SimpleNamespace(renderer=renderer))


def build_context() -> AppContext:
    """Assemble every runtime service into one explicit application context."""
    settings = _load_workspace_settings()
    library = _make_library(Path(settings["library_dir"]))
    usage_ledger = UsageLedger(DATA_ROOT / "usage" / "ledger.json")
    jobs = AnalysisJobManager(
        notify_callback=_desktop_notification,
        persist_path=DATA_ROOT / "jobs" / "jobs.json",
        usage_ledger=usage_ledger,
    )
    renderer = SkillRenderer()
    dictionary_registry = DictionaryRegistry(
        DATA_ROOT,
        builtin_script=renderer.dictionary_script,
        builtin_index=_dictionary_index_path_for_renderer(renderer),
    )
    return AppContext(
        library=library,
        settings=settings,
        usage_ledger=usage_ledger,
        jobs=jobs,
        batches=BatchManager(jobs, DATA_ROOT / "batches"),
        profile=LearnerProfile(DATA_ROOT),
        difficulty=DifficultyIndex(DATA_ROOT),
        article_index=ArticleIndex(DATA_ROOT),
        search_index=SearchIndex(DATA_ROOT),
        notebook=Notebook(DATA_ROOT),
        annotations=AnnotationManager(DATA_ROOT),
        stats=StatsAggregator(DATA_ROOT),
        learning_state=LearningStateStore(DATA_ROOT),
        data_safety=DataSafetyManager(WORKSPACE_ROOT),
        import_service=ImportService(DATA_ROOT),
        dictionary_registry=dictionary_registry,
        html_export=HtmlExportService(
            DATA_ROOT,
            dictionary_registry,
            skill_dir=renderer.skill_dir,
        ),
        plan=TodayPlanManager(DATA_ROOT),
        weekly=WeeklyGuidance(DATA_ROOT),
        qa=QAService(DATA_ROOT, usage_ledger=usage_ledger),
        renderer=renderer,
        secret_store=SECRET_STORE,
        locks={
            "library": threading.RLock(),
            "budget": threading.RLock(),
        },
    )


CTX = build_context()


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _inject_notebook_collector(study_html: str, data: dict, article_id: str) -> str:
    """Add a collect-to-notebook button on every vocabulary card."""
    items = []
    patterns = []
    for paragraph in data.get("paragraphs") if isinstance(data.get("paragraphs"), list) else []:
        if not isinstance(paragraph, dict):
            continue
        for item in paragraph.get("vocab") or []:
            if not isinstance(item, dict) or not str(item.get("term") or "").strip():
                continue
            items.append(
                {
                    "term": str(item.get("term") or "").strip(),
                    "meaning": str(item.get("meaning") or "").strip(),
                    "pos": str(item.get("pos") or "").strip(),
                    "phonetic": str(item.get("phonetic") or "").strip(),
                    "tier": str(item.get("tier") or "must_master"),
                    "writing_alt": item.get("writing_alt") if isinstance(item.get("writing_alt"), dict) else {},
                    "spoken_alt": item.get("spoken_alt") if isinstance(item.get("spoken_alt"), dict) else {},
                }
            )
        for item in paragraph.get("grammar") or []:
            if not isinstance(item, dict):
                continue
            pattern = str(item.get("point") or item.get("pattern") or "").strip()
            if not pattern:
                continue
            patterns.append(
                {
                    "pattern": pattern,
                    "quote": str(item.get("quote") or "").strip(),
                    "explanation": str(item.get("explanation") or "").strip(),
                }
            )
    if not items and not patterns:
        return study_html
    payload = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    patterns_payload = json.dumps(patterns, ensure_ascii=False).replace("</", "<\\/")
    script = f"""
<script>
(function () {{
  var items = {payload};
  var patterns = {patterns_payload};
  var vocabMap = Object.create(null);
  var patternMap = Object.create(null);
  for (var vi = 0; vi < items.length; vi++) {{
    if (!vocabMap[items[vi].term]) vocabMap[items[vi].term] = items[vi];
  }}
  for (var pi = 0; pi < patterns.length; pi++) {{
    if (!patternMap[patterns[pi].pattern]) patternMap[patterns[pi].pattern] = patterns[pi];
  }}
  var attachScheduled = false;
  var attach = function () {{
    attachScheduled = false;
    document.querySelectorAll('.reading-card, .analysis-card').forEach(function (card) {{
      if (card.getAttribute('aria-keyshortcuts')) return;
      card.setAttribute('aria-keyshortcuts', 'Alt+Shift+K');
      card.setAttribute('aria-description', '选中英文后按 Alt+Shift+K 打开收藏菜单。');
    }});
    document.querySelectorAll('.analysis-card[data-kind^="vocab-"]').forEach(function (card) {{
      if (card.getAttribute('data-collect-bound')) return;
      var termEl = card.querySelector('.analysis-term');
      if (!termEl) return;
      var term = (termEl.textContent || '').trim();
      var item = vocabMap[term] || null;
      if (!item) return;
      var side = card.querySelector('.analysis-summary-side');
      if (!side) return;
      var paraLink = card.querySelector('.para-link');
      var paragraph = 0;
      if (paraLink) {{ paragraph = parseInt(String(paraLink.textContent).replace(/\\D/g, ''), 10) || 0; }}
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'collect-vocab-button';
      button.title = '收藏到词汇本';
      button.textContent = '☆ 收藏';
      button.addEventListener('click', function (event) {{
        event.preventDefault();
        event.stopPropagation();
        button.textContent = '★ 已收藏';
        button.classList.add('collected');
        window.parent.postMessage({{
          type: 'periodical-collect-vocab',
          payload: {{
            term: item.term,
            meaning: item.meaning,
            pos: item.pos,
            phonetic: item.phonetic,
            tier: item.tier,
            writing_alt: item.writing_alt,
            spoken_alt: item.spoken_alt,
            context: {{ article_id: '{article_id}', paragraph: paragraph }}
          }}
        }}, window.location.origin);
      }});
      side.appendChild(button);
      card.setAttribute('data-collect-bound', '1');
    }});
    document.querySelectorAll('.analysis-card.pattern-card').forEach(function (card) {{
      if (card.getAttribute('data-pattern-bound')) return;
      var titleEl = card.querySelector('.pattern-title');
      if (!titleEl) return;
      var title = (titleEl.textContent || '').trim();
      var patternItem = patternMap[title] || null;
      if (!patternItem) return;
      var side = card.querySelector('.analysis-summary-side');
      if (!side) return;
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'collect-vocab-button';
      button.title = '收藏句型到句型收藏夹';
      button.textContent = '☆ 收藏句式';
      button.addEventListener('click', function (event) {{
        event.preventDefault();
        event.stopPropagation();
        button.textContent = '★ 已收藏';
        button.classList.add('collected');
        window.parent.postMessage({{
          type: 'periodical-collect-pattern',
          payload: {{
            pattern: patternItem.pattern,
            source_sentence: patternItem.quote,
            usage: patternItem.explanation,
            source_article_id: '{article_id}'
          }}
        }}, window.location.origin);
      }});
      side.appendChild(button);
      card.setAttribute('data-pattern-bound', '1');
    }});
  }};
  document.addEventListener('DOMContentLoaded', attach);
  attach();
  if (window.MutationObserver) {{
    var observer = new MutationObserver(function (mutations) {{
      if (attachScheduled) return;
      for (var mi = 0; mi < mutations.length; mi++) {{
        var added = mutations[mi].addedNodes;
        for (var ni = 0; ni < added.length; ni++) {{
          var node = added[ni];
          if (node.nodeType === 1 && (node.matches('.analysis-card, .reading-card') || node.querySelector('.analysis-card, .reading-card'))) {{
            attachScheduled = true;
            window.requestAnimationFrame(attach);
            return;
          }}
        }}
      }}
    }});
    observer.observe(document.body, {{ childList: true, subtree: true }});
  }}
  var collectMenu = null;
  var collectReturnTarget = null;
  var closeCollectMenu = function () {{
    if (collectMenu) {{
      var hadFocus = collectMenu.contains(document.activeElement);
      collectMenu.remove();
      collectMenu = null;
      if (hadFocus && collectReturnTarget && collectReturnTarget.focus) {{
        collectReturnTarget.focus({{ preventScroll: true }});
      }}
      collectReturnTarget = null;
    }}
  }};
  document.addEventListener('contextmenu', function (event) {{
    var node = event.target && event.target.nodeType === 3
      ? event.target.parentElement
      : event.target;
    var card = node && node.closest
      ? (node.closest('.reading-card') || node.closest('.analysis-card'))
      : null;
    if (!card) {{ closeCollectMenu(); return; }}
    var selection = String(window.getSelection ? window.getSelection().toString() : '').trim();
    var text = selection;
    if (!text) {{
      var range = document.caretRangeFromPoint
        ? document.caretRangeFromPoint(event.clientX, event.clientY)
        : null;
      var textNode = range && range.startContainer;
      if (textNode && textNode.nodeType === 3) {{
        var offset = range.startOffset;
        var value = textNode.textContent || '';
        var start = offset;
        var end = offset;
        while (start > 0 && /[A-Za-z'’\\-]/.test(value[start - 1])) start--;
        while (end < value.length && /[A-Za-z'’\\-]/.test(value[end])) end++;
        text = value.slice(start, end).trim();
      }}
    }}
    text = String(text || '').replace(/\\s+/g, ' ').trim();
    if (text.length > 80 || !/^[A-Za-z][A-Za-z'’\\- ]*$/.test(text)) {{ closeCollectMenu(); return; }}
    event.preventDefault();
    event.stopPropagation();
    closeCollectMenu();
    var menu = document.createElement('div');
    menu.className = 'collect-menu';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', '收藏选中文本');
    menu.style.left = event.clientX + 'px';
    menu.style.top = event.clientY + 'px';
    var button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('role', 'menuitem');
    button.textContent = '收藏“' + text + '”到词汇本';
    button.addEventListener('click', function () {{
      var paraLink = card.querySelector('.para-link');
      var paragraph = 0;
      if (paraLink) paragraph = parseInt(String(paraLink.textContent).replace(/\\D/g, ''), 10) || 0;
      window.parent.postMessage({{
        type: 'periodical-collect-text',
        payload: {{
          text: text,
          paragraph: paragraph,
          context: {{ article_id: '{article_id}', paragraph: paragraph, sentence: text }}
        }}
      }}, window.location.origin);
      closeCollectMenu();
    }});
    menu.appendChild(button);
    document.body.appendChild(menu);
    collectMenu = menu;
    collectReturnTarget = card.querySelector('.para-link') || card;
    button.focus({{ preventScroll: true }});
  }});
  document.addEventListener('click', function (event) {{
    if (collectMenu && !collectMenu.contains(event.target)) closeCollectMenu();
  }});
  document.addEventListener('scroll', closeCollectMenu, true);
  document.addEventListener('keydown', function (event) {{
    if (event.key === 'Escape') {{
      closeCollectMenu();
      return;
    }}
    if (!(event.altKey && event.shiftKey && String(event.key).toLowerCase() === 'k')) return;
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !selection.rangeCount || !String(selection).trim()) return;
    var node = selection.anchorNode && selection.anchorNode.nodeType === 3
      ? selection.anchorNode.parentElement
      : selection.anchorNode;
    var card = node && node.closest
      ? (node.closest('.reading-card') || node.closest('.analysis-card'))
      : null;
    if (!card) return;
    var rect = selection.getRangeAt(0).getBoundingClientRect();
    event.preventDefault();
    card.dispatchEvent(new MouseEvent('contextmenu', {{
      bubbles: true,
      cancelable: true,
      clientX: Math.max(12, rect.left),
      clientY: Math.max(12, rect.bottom)
    }}));
  }});
}})();
</script>
<style>
.collect-vocab-button {{
  font: inherit; font-size: 11px; cursor: pointer; border: 1px solid var(--line, #ddd9cf);
  background: var(--surface-raised, #fcfbf7); color: var(--ink-soft, #3e485d); border-radius: 8px; padding: 3px 8px;
}}
.collect-vocab-button.collected {{
  background: var(--gold-soft, #f6ead1);
  color: var(--gold, #7a5412);
  border-color: color-mix(in srgb, var(--gold, #94601a) 35%, var(--line, #ddd9cf));
}}
.collect-menu {{
  position: fixed; z-index: 9999; min-width: 210px;
  background: var(--surface-raised, #fcfbf7); border: 1px solid var(--line-strong, #ddd9cf); border-radius: 10px;
  box-shadow: 0 12px 30px rgba(13, 20, 34, 0.22); padding: 5px;
}}
.collect-menu button {{
  display: block; width: 100%; text-align: left; font: inherit; font-size: 12px;
  color: var(--ink, #182238); background: transparent; border: 0; border-radius: 7px;
  padding: 9px 11px; cursor: pointer;
}}
.collect-menu button:hover,
.collect-menu button:focus-visible {{
  background: var(--surface-soft, #f0ece2);
  outline: 2px solid var(--teal, #2d6f61);
  outline-offset: -2px;
}}
.collect-vocab-button:focus-visible {{
  outline: 2px solid var(--teal, #2d6f61);
  outline-offset: 2px;
}}
</style>
"""
    if "</body>" in study_html:
        return study_html.replace("</body>", script + "</body>", 1)
    return study_html + script


def _inject_annotation_bridge(study_html: str, entry: dict) -> str:
    """Add selection capture and non-destructive range highlighting to study HTML."""
    return study_bridge.inject_annotation_bridge(study_html, entry)


def _inject_stable_study_storage(study_html: str, data: dict, entry: dict) -> str:
    """Point the rendered study page at an article UID and migrate old keys."""
    return study_bridge.inject_stable_study_storage(study_html, data, entry)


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
        self.send_header("Set-Cookie", REQUEST_GUARD.cookie_header())

    def _guard_request(self) -> bool:
        try:
            REQUEST_GUARD.validate_request(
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
            self._send_error_json(exc.status, str(exc))
            return False

    def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
        encoded = json.dumps(_json_safe(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(encoded)

    def _send_response(self, response: api_http.Response) -> None:
        if response.handled:
            return
        if response.body is not None:
            cache_control = response.headers.pop("Cache-Control", "no-store")
            self._send_bytes(
                response.status,
                response.body,
                content_type=response.content_type,
                cache_control=cache_control,
                extra_headers=response.headers,
            )
            return
        self._send_json(response.status, response.payload, extra_headers=response.headers)

    def _send_error_json(
        self,
        status: int,
        message: str,
        *,
        details: str | dict[str, Any] = "",
    ) -> None:
        payload = {"error": message}
        if details:
            payload["details"] = (
                details if isinstance(details, dict) else details[:12000]
            )
        self._send_json(status, payload)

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

    def _send_file(self, path: Path, *, cache_control: str = "no-cache", download_name: str = "") -> None:
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise LibraryError("文件不存在。", 404) from exc
        size = resolved.stat().st_size
        content_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", cache_control)
        self._common_headers()
        if download_name:
            safe_ascii = download_name.encode("ascii", "ignore").decode("ascii") or "study.json"
            quoted = urllib.parse.quote(download_name)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{quoted}",
            )
        self.end_headers()
        with resolved.open("rb") as handle:
            while chunk := handle.read(1024 * 128):
                self.wfile.write(chunk)

    def _send_html(self, content: str, status: int = 200) -> None:
        self._send_bytes(
            status,
            content.encode("utf-8"),
            content_type="text/html; charset=utf-8",
        )

    def _send_bytes(
        self,
        status: int,
        encoded: bytes,
        *,
        content_type: str,
        cache_control: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", cache_control)
        self._common_headers()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(encoded)

    def _send_download_text(
        self,
        content: str,
        *,
        content_type: str,
        filename: str,
    ) -> None:
        safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "download.txt"
        self._send_bytes(
            200,
            content.encode("utf-8"),
            content_type=content_type,
            extra_headers={
                "Content-Disposition": (
                    f"attachment; filename=\"{safe_ascii}\"; "
                    f"filename*=UTF-8''{urllib.parse.quote(filename)}"
                )
            },
        )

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

    def _serve_static(self, request_path: str) -> None:
        relative = "index.html" if request_path in {"", "/"} else request_path.lstrip("/")
        if relative.startswith("assets/"):
            relative = relative.removeprefix("assets/")
        candidate = (WEB_ROOT / relative).resolve()
        if WEB_ROOT.resolve() not in candidate.parents and candidate != WEB_ROOT.resolve():
            raise LibraryError("无效的资源路径。", 404)
        if not candidate.is_file():
            raise LibraryError("页面或资源不存在。", 404)
        self._send_file(candidate)

    def _config_payload(self) -> dict:
        ctx = self.server.ctx
        dictionary = ctx.renderer.dictionary_script
        _, settings = get_library(ctx)
        return {
            "app": "Periodical Study Workbench",
            "brand": "Margin",
            "product_name": "Margin 深读工作台",
            "version": "2.0.0",
            "code_fingerprint": SERVER_CODE_FINGERPRINT,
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
                "keychain_available": SECRET_STORE.available,
                "keychain_service": SECRET_STORE.service,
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
                    "description": "入门到初级：完整直译、高频词与基础句型也讲、约 10 道选择题型练习。",
                },
                {
                    "value": "standard",
                    "label": "标准解析",
                    "description": "中级：只挑值得掌握的表达、自然译文、约 14 道混合练习。",
                },
                {
                    "value": "advanced",
                    "label": "高阶解析",
                    "description": "中高级以上：只讲抽象表达与复杂句式、英文优先、16-18 道产出型练习。",
                },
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
            self._send_html(cached)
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
            self._send_html(fallback, 503)
            return
        study_html = _inject_stable_study_storage(study_html, data, entry)
        study_html = _inject_notebook_collector(
            study_html,
            data,
            str(entry.get("id") or article_id),
        )
        study_html = _inject_annotation_bridge(study_html, entry)
        ctx.renderer.put_cached(cache_key, study_html)
        self._send_html(study_html)

    def do_GET(self) -> None:
        if not self._guard_request():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path.startswith("/api/"):
                response = api_routes.dispatch_get(self, parsed, path, self.server.ctx)
                if response is not None:
                    self._send_response(response)
                    return
            self._serve_static(path)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except HtmlExportError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            self._send_error_json(exc.status, str(exc))
        except WeeklyGuidanceError as exc:
            self._send_error_json(exc.status, str(exc))
        except SearchIndexError as exc:
            self._send_error_json(exc.status, str(exc))
        except QAServiceError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except LearningStateError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except (
            ProfileError,
            RetestError,
            NotebookError,
            AnnotationError,
        ) as exc:
            self._send_error_json(getattr(exc, "status", 400), str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "服务端发生意外错误。", details=str(exc))

    def do_POST(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            body = hydrate_request_models(self.server.ctx, self._read_json_body())
            response = api_routes.dispatch_post(self, path, body, self.server.ctx)
            if response is not None:
                self._send_response(response)
                return
            raise LibraryError("接口不存在。", 404)
        except ModelError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except HtmlExportError as exc:
            self._send_error_json(exc.status, str(exc))
        except ImportServiceError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            self._send_error_json(exc.status, str(exc))
        except LearningStateError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except (
            ProfileError,
            RetestError,
            NotebookError,
            AnnotationError,
            SearchIndexError,
            QAServiceError,
        ) as exc:
            self._send_error_json(getattr(exc, "status", 400), str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "处理请求时发生意外错误。", details=str(exc))

    def do_PATCH(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            response = api_routes.dispatch_patch(self, path, self.server.ctx)
            if response is not None:
                self._send_response(response)
                return
            raise LibraryError("接口不存在。", 404)
        except LearningStateError as exc:
            self._send_error_json(exc.status, str(exc), details=exc.details)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except StudyPlanError as exc:
            self._send_error_json(exc.status, str(exc))
        except WeeklyGuidanceError as exc:
            self._send_error_json(exc.status, str(exc))
        except AnnotationError as exc:
            self._send_error_json(exc.status, str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "处理请求时发生意外错误。", details=str(exc))

    def do_DELETE(self) -> None:
        if not self._guard_request():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            response = api_routes.dispatch_delete(self, path, self.server.ctx)
            if response is not None:
                self._send_response(response)
                return
            raise LibraryError("接口不存在。", 404)
        except LibraryError as exc:
            self._send_error_json(exc.status, str(exc))
        except NotebookError as exc:
            self._send_error_json(exc.status, str(exc))
        except AnnotationError as exc:
            self._send_error_json(exc.status, str(exc))
        except SecretStoreError as exc:
            self._send_error_json(exc.status, str(exc))
        except (DataSafetyError, StateStorageError) as exc:
            self._send_error_json(getattr(exc, "status", 409), str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            traceback.print_exc()
            self._send_error_json(500, "移除文章时发生意外错误。", details=str(exc))

    def do_OPTIONS(self) -> None:
        if not self._guard_request():
            return
        self._send_error_json(403, "本地工作台不支持跨域请求。")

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
            self._send_error_json(exc.status, str(exc))


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, request_handler, ctx: AppContext | None = None):
        super().__init__(server_address, request_handler)
        self.ctx = ctx if ctx is not None else CTX

    def server_bind(self) -> None:
        # HTTPServer.server_bind resolves the local address with getfqdn(), which
        # can block for many seconds under macOS mDNS. A local-only workbench
        # does not need reverse DNS, so bind directly and fill the two fields
        # used by BaseHTTPRequestHandler.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the Periodical study workbench.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host; defaults to localhost only.")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port; defaults to 8765.")
    parser.add_argument("--open", action="store_true", help="Open the workbench in the default browser.")
    args = parser.parse_args()
    startup_library, startup_settings = get_library(CTX)
    startup_library.refresh(force=True)
    try:
        CTX.data_safety.ensure_daily_snapshot()
        CTX.data_safety.prune_snapshots()
    except Exception as exc:
        print(f"Daily state snapshot skipped: {exc}", file=sys.stderr)
    url = f"http://{args.host}:{args.port}"
    try:
        server = WorkbenchServer((args.host, args.port), WorkbenchHandler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        try:
            with urllib.request.urlopen(f"{url}/api/config", timeout=1.5) as response:
                running = json.loads(response.read().decode("utf-8"))
        except Exception:
            running = {}
        if running.get("app") == "Periodical Study Workbench":
            print(f"Periodical Study Workbench is already running: {url}")
            if args.open:
                webbrowser.open(url)
            return
        raise SystemExit(
            f"Port {args.port} is already used by another application. "
            f"Choose another port with --port."
        )
    print(f"Periodical Study Workbench: {url}")
    print(f"Study library: {startup_settings['library_dir']}")
    print(f"Skill: {CTX.renderer.skill_dir or 'not found'}")
    print("Press Ctrl+C to stop.")
    if args.open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping workbench.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
