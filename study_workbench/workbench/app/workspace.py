"""Workspace settings and library-directory lifecycle."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from workbench.core.errors import LibraryError
from workbench.core.paths import WORKSPACE_ROOT, WORKSPACE_SETTINGS_FILE, STUDY_DIR
from workbench.library.store import StudyLibrary


def load_workspace_settings() -> dict:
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


def make_library(library_dir: Path) -> StudyLibrary:
    return StudyLibrary(WORKSPACE_ROOT, library_dir)


def _normalize_library_dir(raw_path: Any) -> Path:
    value = str(raw_path or "").strip()
    if not value:
        raise LibraryError("请填写文章库文件夹路径。", 400)
    path = Path(os.path.expandvars(value)).expanduser()
    if not path.is_absolute():
        raise LibraryError("文章库路径必须是绝对路径，或使用“选择文件夹”。", 400)
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise LibraryError("文章库文件夹不存在，请重新选择。", 400) from exc
    if not path.is_dir():
        raise LibraryError("文章库路径必须指向一个文件夹。", 400)
    if path == Path("/"):
        raise LibraryError("不能把整个磁盘根目录作为文章库。", 400)
    if not os.access(path, os.R_OK | os.X_OK):
        raise LibraryError("没有权限读取这个文章库文件夹。", 403)
    return path


def _make_library(library_dir: Path) -> StudyLibrary:
    return make_library(library_dir)


def configure_library(ctx: Any, raw_path: Any) -> tuple[StudyLibrary, dict]:
    path = _normalize_library_dir(raw_path)
    with ctx.locks["library"]:
        candidate = _make_library(path)
        candidate.refresh(force=True)
        settings = {
            "library_dir": str(path),
        }
        WORKSPACE_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = WORKSPACE_SETTINGS_FILE.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, WORKSPACE_SETTINGS_FILE)
        ctx.library = candidate
        ctx.settings = settings
    return candidate, settings


# ----------------------------------------------------- submissions & budget


