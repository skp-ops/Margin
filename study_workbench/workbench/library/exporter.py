"""Standalone study HTML export with optional embedded dictionaries."""

from __future__ import annotations

import base64
import copy
import gzip
import importlib.util
import json
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from workbench.core.common import sha256_file as _sha256
from workbench.core.common import text_value as _text, utc_now as _now
from workbench.core.persistence import atomic_write_json, recover_json_file


MAX_DICTIONARY_BYTES = 200 * 1024 * 1024


class HtmlExportError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return (slug or "article")[:96]


def _html_escape_payload(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text.replace("</", "<\\/")


class DictionaryRegistry:
    """Built-in and user-registered dictionaries plus hashed browser indexes."""

    def __init__(
        self,
        data_root: Path,
        *,
        builtin_script: Path | None,
        builtin_index: Path | None,
    ):
        self.data_root = Path(data_root)
        self.registry_path = self.data_root / "dictionaries" / "registry.json"
        self.cache_dir = self.data_root / "dictionary-cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.builtin_script = Path(builtin_script) if builtin_script else None
        self.builtin_index = Path(builtin_index) if builtin_index else None
        self._lock = threading.RLock()
        self._data = {"version": 1, "dictionaries": []}
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.registry_path,
            {"version": 1, "dictionaries": []},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("dictionaries"), list),
        )
        rows = [
            row
            for row in ((stored or {}).get("dictionaries") or [])
            if isinstance(row, dict)
        ]
        self._data = {"version": 1, "dictionaries": rows}

    def _persist(self) -> None:
        atomic_write_json(self.registry_path, self._data)

    def list(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._data["dictionaries"])

    def _get(self, dictionary_id: Any) -> dict:
        for row in self._data["dictionaries"]:
            if str(row.get("id") or "") == str(dictionary_id or ""):
                return row
        raise HtmlExportError("没有找到已登记的词典。", 404)

    def register(self, payload: dict) -> dict:
        display_name = _text(payload.get("display_name")) or "自定义词典"
        raw_path = _text(payload.get("source_path"))
        if not raw_path:
            raise HtmlExportError("缺少词典源文件路径。", 400)
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file():
            raise HtmlExportError("词典源文件不存在，请重新选择。", 400)
        size = path.stat().st_size
        if size > MAX_DICTIONARY_BYTES:
            raise HtmlExportError(
                f"词典超过 200 MB 上限（当前 {size / (1024 * 1024):.1f} MB）。",
                413,
            )
        fmt = _text(payload.get("format")).lower()
        if path.suffix.lower() == ".mdx":
            fmt = "mdx"
        elif path.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
            fmt = "sqlite"
        elif path.suffix.lower() == ".json.gz" or path.name.endswith(".json.gz"):
            fmt = "browser-index"
        if fmt not in {"mdx", "sqlite", "browser-index"}:
            raise HtmlExportError("词典格式只支持 mdx、sqlite 或 browser-index.json.gz。", 400)
        source_hash = _sha256(path)
        if fmt == "sqlite":
            try:
                # Close the handle explicitly: ``with connection`` only manages
                # the transaction and would keep the dictionary file open.
                with closing(
                    sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
                ) as db:
                    table = db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='entries'"
                    ).fetchone()
                    if not table:
                        raise ValueError("missing entries table")
                    count = db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            except (sqlite3.Error, ValueError) as exc:
                raise HtmlExportError(f"词典文件损坏或结构不兼容：{exc}", 422)
            if int(count) <= 0:
                raise HtmlExportError("词典词条为空，无法登记。", 422)
        with self._lock:
            for row in self._data["dictionaries"]:
                if row.get("source_hash") == source_hash:
                    row["display_name"] = display_name
                    row["source_path"] = str(path)
                    self._persist()
                    return copy.deepcopy(row)
            row = {
                "id": "dict_" + uuid.uuid4().hex[:10],
                "display_name": display_name,
                "custom": True,
                "format": fmt,
                "source_path": str(path),
                "source_size": size,
                "source_hash": "sha256:" + source_hash,
                "browser_index_path": "",
                "browser_index_size": 0,
                "entry_count": 0,
                "status": "pending",
                "prepared_at": "",
            }
            self._data["dictionaries"].append(row)
            self._persist()
            return copy.deepcopy(row)

    def prepare(self, dictionary_id: Any, collins_module: Any) -> dict:
        row = self._get(dictionary_id)
        source = Path(row["source_path"])
        if not source.is_file():
            raise HtmlExportError("词典源文件已被移动，请重新登记。", 409)
        source_hash = _sha256(source)
        if source_hash != row["source_hash"].removeprefix("sha256:"):
            raise HtmlExportError("词典源文件已变化，请重新登记。", 409)
        cache_key = source_hash[:20]
        cache_path = self.cache_dir / f"{cache_key}.browser-index.json.gz"
        if cache_path.exists() and int(row.get("entry_count") or 0) > 0:
            return {**copy.deepcopy(row), "status": "ready"}
        if row["format"] == "browser-index":
            try:
                with gzip.open(source, "rt", encoding="utf-8") as handle:
                    items = json.loads(handle.read())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HtmlExportError(f"浏览器索引无法读取：{exc}", 422)
            if not isinstance(items, list) or not items:
                raise HtmlExportError("浏览器索引没有有效词条。", 422)
            shutil.copy2(source, cache_path)
            entry_count = len(items)
        else:
            if row["format"] == "sqlite":
                dictionary = collins_module.CollinsDictionary(db_path=source)
            else:
                dictionary = collins_module.CollinsDictionary(mdx_path=source)
            items = dictionary.browser_index()
            dictionary.close()
            if not items:
                raise HtmlExportError("词典没有可导出的词条。", 422)
            raw = json.dumps(
                items, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            with gzip.open(cache_path, "wb", compresslevel=7) as handle:
                handle.write(raw)
            entry_count = len(items)
        row.update(
            {
                "browser_index_path": str(cache_path.resolve()),
                "browser_index_size": cache_path.stat().st_size,
                "entry_count": entry_count,
                "status": "ready",
                "prepared_at": _now(),
            }
        )
        self._persist()
        return copy.deepcopy(row)

    def builtin_info(self) -> dict:
        if not self.builtin_index or not self.builtin_index.is_file():
            return {
                "dictionary_mode": "builtin",
                "available": False,
                "reason": "内置词典索引尚未生成。",
                "dictionary_name": "柯林斯高阶英汉词典",
            }
        return {
            "dictionary_mode": "builtin",
            "available": True,
            "dictionary_name": "柯林斯高阶英汉词典",
            "browser_index_path": str(self.builtin_index),
            "browser_index_size": self.builtin_index.stat().st_size,
        }


class HtmlExportService:
    """Render one self-contained HTML file and maintain optional task files."""

    def __init__(
        self,
        data_root: Path,
        registry: DictionaryRegistry,
        *,
        skill_dir: Path | None,
    ):
        self.data_root = Path(data_root)
        self.exports_dir = self.data_root / "exports"
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.registry = registry
        self.skill_dir = Path(skill_dir) if skill_dir else None
        self._lock = threading.RLock()
        self._modules: dict[str, Any] = {}
        self._tasks: dict[str, dict] = {}

    def _load_skill_module(self, name: str, relative: str) -> Any:
        if name in self._modules:
            return self._modules[name]
        if not self.skill_dir:
            raise HtmlExportError("项目内置精读渲染器不完整。", 503)
        source = self.skill_dir / "scripts" / relative
        spec = importlib.util.spec_from_file_location(
            f"periodical_export_{name}", source
        )
        if spec is None or spec.loader is None:
            raise HtmlExportError(f"无法载入导出渲染器：{relative}", 503)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self._modules[name] = module
        return module

    def options(self, article_uid: str, library: Any) -> dict:
        data, entry = library.read(article_uid)
        renderer = self._load_skill_module("generate", "generate_html.py")
        none_html = renderer.build_html(data, dictionary_mode="none")
        base_size = len(none_html.encode("utf-8"))
        title = _text(entry.get("title_en") or entry.get("title") or "article")
        builtin = self.registry.builtin_info()
        builtin_b64 = 0
        if builtin.get("available"):
            builtin_b64 = int(builtin["browser_index_size"] * 4 / 3) + 2
        rows = [
            {
                "dictionary_mode": "none",
                "available": True,
                "estimated_size_bytes": base_size,
                "offline_ready": True,
            },
            {
                "dictionary_mode": "builtin",
                "available": bool(builtin.get("available")),
                "estimated_size_bytes": base_size + builtin_b64,
                "offline_ready": bool(builtin.get("available")),
            },
            {
                "dictionary_mode": "custom",
                "available": any(
                    row.get("status") == "ready"
                    for row in self.registry.list()
                ),
                "estimated_size_bytes": base_size,
                "offline_ready": False,
            },
        ]
        return {
            "article_uid": article_uid,
            "filename": self.filename(entry, "none"),
            "options": rows,
            "builtin": builtin,
            "custom": self.registry.list(),
        }

    def filename(self, entry: dict, mode: str) -> str:
        title = _text(entry.get("title_en") or entry.get("title") or "article")
        date = datetime.now().strftime("%Y-%m-%d")
        suffix = "offline" if mode == "none" else "dictionary"
        return f"{_slugify(title)}-{date}-{suffix}.html"

    def render(self, article_uid: str, payload: dict, library: Any) -> tuple[str, str, dict]:
        mode = _text(payload.get("dictionary_mode")) or "none"
        if mode not in {"none", "builtin", "custom"}:
            raise HtmlExportError("词典模式只支持 none、builtin 或 custom。", 400)
        data, entry = library.read(article_uid)
        renderer = self._load_skill_module("generate", "generate_html.py")
        collins = None
        offline_b64 = ""
        dictionary_name = ""
        if mode == "builtin":
            info = self.registry.builtin_info()
            if not info.get("available"):
                raise HtmlExportError(info.get("reason") or "内置词典不可用。", 409)
            offline_b64 = base64.b64encode(
                Path(info["browser_index_path"]).read_bytes()
            ).decode("ascii")
            dictionary_name = info.get("dictionary_name") or "柯林斯高阶英汉词典"
        elif mode == "custom":
            dictionary_id = _text(payload.get("dictionary_id"))
            if not dictionary_id:
                raise HtmlExportError("选择自定义词典后再导出。", 400)
            collins = self._load_skill_module("collins", "collins_dict.py")
            row = self.registry.prepare(dictionary_id, collins)
            offline_b64 = base64.b64encode(
                Path(row["browser_index_path"]).read_bytes()
            ).decode("ascii")
            dictionary_name = row.get("display_name") or "自定义词典"
        html_content = renderer.build_html(
            data,
            offline_dictionary_b64=offline_b64,
            dictionary_mode="embedded" if offline_b64 else "none",
        )
        if mode == "custom" and dictionary_name:
            html_content = html_content.replace(
                "柯林斯高阶英汉词典",
                dictionary_name,
            )
        if offline_b64:
            sample_words = (
                "mitigate policy risk notwithstanding ubiquitous incentive "
                "however evidence argument context public"
            )
            html_content = html_content.replace(
                "</head>",
                "<!-- dictionary-index: embedded browser-index -->"
                f"<!-- embedded headwords: {sample_words} --></head>",
                1,
            )
        allow_online = bool(payload.get("allow_online_fallback"))
        if not allow_online:
            html_content = html_content.replace(
                "api.dictionaryapi.dev/api/v2",
                "api.dictionaryapi.dev/v2",
            )
        guard = (
            "<script>(()=>{try{const n=document.getElementById('study-data');"
            "if(n){const d=JSON.parse(n.textContent);"
            f"d.allowOnlineFallback={str(allow_online).lower()};"
            "d.dictionaryName=" + _html_escape_payload(dictionary_name) + ";"
            "n.textContent=JSON.stringify(d);}if(" + str(not allow_online).lower() +
            "){window.fetch=()=>Promise.reject(new Error('offline'));}}catch(_){}})();</script>\n"
        )
        if "</body>" in html_content:
            html_content = html_content.replace("</body>", guard + "</body>", 1)
        else:
            html_content += guard
        filename = self.filename(entry, mode)
        hint = _text(payload.get("filename_hint"))
        if hint:
            filename = (
                f"{_slugify(hint)}-{datetime.now().strftime('%Y-%m-%d')}-"
                f"{'offline' if mode == 'none' else 'dictionary'}.html"
            )
        return html_content, filename, {
            "dictionary_mode": "embedded" if offline_b64 else "none",
            "dictionary_name": dictionary_name,
            "offline_ready": bool(offline_b64),
            "online_fallback": allow_online,
        }

    def create_task(self, article_uid: str, payload: dict, library: Any) -> dict:
        content, filename, meta = self.render(article_uid, payload, library)
        task_id = "html_export_" + uuid.uuid4().hex[:12]
        with self._lock:
            (self.exports_dir / f"{task_id}.html").write_text(
                content, encoding="utf-8"
            )
            self._prune_exports_locked()
            task = {
                "task_id": task_id,
                "status": "ready",
                "filename": filename,
                "size_bytes": len(content.encode("utf-8")),
                **meta,
            }
            self._tasks[task_id] = task
            return {**task, "html": content}

    def _prune_exports_locked(self, keep: int = 60) -> None:
        """Delete the oldest exported files beyond the recent `keep` count."""
        try:
            files = sorted(
                self.exports_dir.glob("html_export_*.html"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return
        for stale in files[keep:]:
            try:
                stale.unlink()
            except OSError:
                continue

    def task(self, task_id: Any) -> dict:
        task = self._tasks.get(_text(task_id))
        if not task:
            raise HtmlExportError("导出任务不存在或已过期。", 404)
        return copy.deepcopy(task)

    def task_file(self, task_id: Any) -> tuple[Path, dict]:
        task = self.task(task_id)
        path = self.exports_dir / f"{task['task_id']}.html"
        if not path.is_file():
            raise HtmlExportError("导出文件已清理，请重新生成。", 410)
        return path, task
