"""Local JSON study library for the Periodical study workbench."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import unicodedata
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workbench.core.common import list_value as _as_list, strict_text_value as eprint
from workbench.core.errors import LibraryError  # noqa: F401 - re-exported
from workbench.core.persistence import atomic_write_json, recover_json_file
from workbench.library.difficulty import compute_difficulty
from workbench.library.identity import _IdentityMixin, _new_article_uid, _normalized_fingerprint_text
from workbench.library.keys import legacy_study_storage_key, stable_study_storage_key
from workbench.library.text import (
    _normalize_vocabulary_alternative,
    _now_iso,
    _safe_float,
    _safe_int,
    _slugify,
    _word_count,
    is_study_data,
    validate_structure,
)
from workbench.library.vocabulary import _VocabularyMixin


_ARTICLE_UID_RE = re.compile(r"^art_[A-Za-z0-9]{8,48}$")


def _content_hash(data: dict) -> str:
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    canonical = {
        "title_en": _normalized_fingerprint_text(meta.get("title_en")),
        "title_cn": _normalized_fingerprint_text(meta.get("title_cn")),
        "source": _normalized_fingerprint_text(meta.get("source")),
        "paragraphs": [
            _normalized_fingerprint_text(paragraph.get("en"))
            for paragraph in _as_list(data.get("paragraphs"))
            if isinstance(paragraph, dict)
        ],
    }
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


class StudyLibrary(_IdentityMixin, _VocabularyMixin):
    """Index and persist valid study JSON files from configured workspace roots."""

    def __init__(self, workspace_root: Path, study_dir: Path, scan_roots: list[Path] | None = None):
        self.workspace_root = workspace_root.resolve()
        self.study_dir = study_dir.resolve()
        self.scan_roots = [root.resolve() for root in (scan_roots or [self.study_dir])]
        self.trash_dir = (self.workspace_root / "data" / "trash").resolve()
        self.trash_manifest_path = self.trash_dir / ".trash_manifest.json"
        self.trash_deletion_log_path = self.trash_dir / ".deletion_log.json"
        self.index_dir = (self.workspace_root / "data" / "index").resolve()
        self.registry_path = self.index_dir / "article_registry.json"
        self.study_dir.mkdir(parents=True, exist_ok=True)
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._entries: dict[str, dict] = {}
        self._alias_lookup: dict[str, str] = {}
        self._fingerprint: tuple | None = None
        self._last_errors: list[dict] = []
        self._learning_cache: dict | None = None
        self._learning_fingerprint: tuple | None = None
        self._vocab_file_cache: dict[str, dict] = {}
        self._path_entry_cache: dict[str, tuple[tuple[int, int], dict]] = {}
        self._registry: dict[str, Any] = {"version": 1, "articles": {}}
        self._registry_serialized = ""
        self._registry_error = ""
        self._registry_write_blocked = False
        self._load_registry()

    def _candidate_files(self) -> list[Path]:
        candidates: set[Path] = set()
        for root in self.scan_roots:
            if not root.exists():
                continue
            for path in root.rglob("*.json"):
                if not path.is_file():
                    continue
                if any(part in {"trash", "__pycache__", ".git", "node_modules"} for part in path.parts):
                    continue
                candidates.add(path.resolve())
        return sorted(candidates)

    @staticmethod
    def _file_fingerprint(paths: list[Path]) -> tuple:
        rows = []
        for path in paths:
            try:
                stat = path.stat()
                rows.append((str(path), stat.st_mtime_ns, stat.st_size))
            except OSError:
                continue
        return tuple(rows)

    @staticmethod
    def _exercise_count(data: dict) -> tuple[int, dict[str, int]]:
        total = 0
        types: dict[str, int] = {}
        for paragraph in _as_list(data.get("paragraphs")):
            for exercise in _as_list(paragraph.get("exercises")):
                if not isinstance(exercise, dict):
                    continue
                ex_type = eprint(exercise.get("type")) or "cloze"
                total += 1
                types[ex_type] = types.get(ex_type, 0) + 1
            total += len(_as_list(paragraph.get("c2e_practice")))
            if _as_list(paragraph.get("c2e_practice")):
                types["c2e"] = types.get("c2e", 0) + len(_as_list(paragraph.get("c2e_practice")))
        for exercise in _as_list(data.get("exercises")):
            if not isinstance(exercise, dict):
                continue
            ex_type = eprint(exercise.get("type")) or "cloze"
            total += 1
            types[ex_type] = types.get(ex_type, 0) + 1
        return total, types

    def _entry_from_path(self, path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._last_errors.append(
                {
                    "path": self._relative_path(path),
                    "error": str(exc),
                    "category": (
                        "invalid_json"
                        if isinstance(exc, json.JSONDecodeError)
                        else "unreadable"
                    ),
                }
            )
            return None
        if not is_study_data(data):
            return None
        meta = data.get("meta") or {}
        paragraphs = _as_list(data.get("paragraphs"))
        exercises, exercise_types = self._exercise_count(data)
        stat = path.stat()
        source = eprint(meta.get("source"))
        publisher = source.split("/", 1)[0].strip() if source else ""
        workspace_meta = data.get("_workspace") if isinstance(data.get("_workspace"), dict) else {}
        embedded_uid = eprint(workspace_meta.get("article_uid"))
        if embedded_uid and not _ARTICLE_UID_RE.fullmatch(embedded_uid):
            embedded_uid = ""
        title_en = eprint(meta.get("title_en"))
        title_cn = eprint(meta.get("title_cn"))
        legacy_id = self._make_id(path)
        difficulty = compute_difficulty(data)
        return {
            "id": legacy_id,
            "legacy_id": legacy_id,
            "article_uid": embedded_uid,
            "_embedded_uid": embedded_uid,
            "content_hash": _content_hash(data),
            "title_en": title_en,
            "title_cn": title_cn,
            "title": title_en or title_cn,
            "source": source,
            "publisher": publisher,
            "category": eprint(meta.get("category")),
            "difficulty": eprint(meta.get("difficulty")),
            "background": eprint(meta.get("background")),
            "reading_question": eprint(meta.get("reading_question")),
            "paragraph_count": len(paragraphs),
            "word_count": sum(_word_count(eprint(paragraph.get("en"))) for paragraph in paragraphs),
            "vocab_count": self._vocab_count(data),
            "exercise_count": exercises,
            "exercise_types": exercise_types,
            "file_name": path.name,
            "relative_path": self._relative_path(path),
            "file_mtime_ns": stat.st_mtime_ns,
            "file_size": stat.st_size,
            "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).replace(microsecond=0).isoformat(),
            "created_at": eprint(workspace_meta.get("created_at")),
            "workspace_schema_version": _safe_int(
                workspace_meta.get("schema_version"),
                1,
            ),
            "duplicate_of_uid": eprint(workspace_meta.get("duplicate_of_uid")),
            "generated_model": eprint(workspace_meta.get("model")),
            "batch_id": eprint(workspace_meta.get("batch_id")),
            "model_chain": _as_list(workspace_meta.get("model_chain")),
            "model_attempts": _as_list(workspace_meta.get("model_attempts")),
            "attempt_count": _safe_int(workspace_meta.get("attempt_count")),
            "usage": workspace_meta.get("usage") if isinstance(workspace_meta.get("usage"), dict) else {},
            "calls": _safe_int(workspace_meta.get("calls")),
            "estimated_cost": _safe_float(workspace_meta.get("estimated_cost")),
            "cost_by_currency": (
                workspace_meta.get("cost_by_currency")
                if isinstance(workspace_meta.get("cost_by_currency"), dict)
                else {}
            ),
            "currency": eprint(workspace_meta.get("currency")) or "USD",
            "analysis_depth": eprint(workspace_meta.get("analysis_depth")) or "standard",
            "repaired_fields": _as_list(workspace_meta.get("repaired_fields")),
            "repairs": _as_list(workspace_meta.get("repairs")),
            "_difficulty": difficulty,
        }

    def refresh(self, force: bool = False) -> list[dict]:
        with self._lock:
            paths = self._candidate_files()
            fingerprint = self._file_fingerprint(paths)
            if not force and fingerprint == self._fingerprint:
                return self.list_entries()
            entries: dict[str, dict] = {}
            errors: list[dict] = []
            self._last_errors = []
            current_paths = {self._relative_path(path) for path in paths}
            claimed_uids: set[str] = set()
            reused_path_cache: dict[str, tuple[tuple[int, int], dict]] = {}
            for path in paths:
                try:
                    stat = path.stat()
                    file_fingerprint = (stat.st_mtime_ns, stat.st_size)
                except OSError:
                    continue
                cached = self._path_entry_cache.get(str(path))
                if not force and cached and cached[0] == file_fingerprint:
                    entry = deepcopy(cached[1])
                else:
                    entry = self._entry_from_path(path)
                    if entry:
                        reused_path_cache[str(path)] = (
                            file_fingerprint,
                            deepcopy(entry),
                        )
                if entry:
                    if (
                        str(path) not in reused_path_cache
                        and cached
                        and cached[0] == file_fingerprint
                    ):
                        reused_path_cache[str(path)] = cached
                    self._identity_for_entry(
                        entry,
                        path=path,
                        current_paths=current_paths,
                        claimed_uids=claimed_uids,
                    )
                    existing = entries.get(entry["id"])
                    if existing:
                        self._last_errors.append(
                            {
                                "path": entry["relative_path"],
                                "error": f"文章身份与 {existing['relative_path']} 冲突。",
                                "category": "identity_conflict",
                            }
                        )
                    else:
                        entries[entry["id"]] = entry

            active_records = [
                record
                for record in self._registry_records().values()
                if isinstance(record, dict)
                and record.get("current_path") in current_paths
                and record.get("article_uid") in claimed_uids
            ]
            by_content: dict[str, list[dict]] = {}
            for record in active_records:
                record["duplicate_of_uid"] = ""
                content_hash = eprint(record.get("content_hash"))
                if content_hash:
                    by_content.setdefault(content_hash, []).append(record)
            for group in by_content.values():
                if len(group) < 2:
                    continue
                ordered = sorted(
                    group,
                    key=lambda item: (
                        str(item.get("first_seen_at") or ""),
                        str(item.get("article_uid") or ""),
                    ),
                )
                original_uid = str(ordered[0].get("article_uid") or "")
                for record in ordered[1:]:
                    record["duplicate_of_uid"] = original_uid
                    entry = entries.get(str(record.get("id") or ""))
                    if entry:
                        entry["duplicate_of_uid"] = original_uid

            alias_lookup: dict[str, str] = {}
            for canonical_id, entry in entries.items():
                for alias in [
                    canonical_id,
                    entry.get("article_uid"),
                    *(entry.get("aliases") if isinstance(entry.get("aliases"), list) else []),
                    *(entry.get("path_aliases") if isinstance(entry.get("path_aliases"), list) else []),
                    entry.get("relative_path"),
                ]:
                    if alias:
                        alias_lookup[str(alias)] = canonical_id
            errors.extend(self._last_errors)
            self._last_errors = errors
            self._entries = entries
            self._path_entry_cache = reused_path_cache
            self._alias_lookup = alias_lookup
            self._fingerprint = fingerprint
            self._learning_cache = None
            self._learning_fingerprint = None
            self._persist_registry()
            return self.list_entries()

    def list_entries(self) -> list[dict]:
        with self._lock:
            return sorted(
                (dict(entry) for entry in self._entries.values()),
                key=lambda entry: (entry.get("modified_at", ""), entry.get("title", "").casefold()),
                reverse=True,
            )

    def stats(self) -> dict:
        entries = self.list_entries()
        return {
            "article_count": len(entries),
            "paragraph_count": sum(entry["paragraph_count"] for entry in entries),
            "word_count": sum(entry["word_count"] for entry in entries),
            "vocab_count": sum(entry["vocab_count"] for entry in entries),
            "exercise_count": sum(entry["exercise_count"] for entry in entries),
            "invalid_json_count": len(
                [
                    error
                    for error in self._last_errors
                    if error.get("category") == "invalid_json"
                ]
            ),
        }

    def get_entry(self, article_id: str) -> dict:
        self.refresh()
        key = str(article_id or "")
        canonical_id = key if key in self._entries else self._alias_lookup.get(key, "")
        entry = self._entries.get(canonical_id)
        if not entry:
            raise LibraryError("没有找到这篇精读文件，可能已被移动或删除。", 404)
        return dict(entry)

    def find_duplicates(self, data: Any) -> dict:
        if not is_study_data(data):
            raise LibraryError("无法检查重复：这不是有效的精读 JSON。", 422)
        fingerprint = _content_hash(data)
        self.refresh()
        matches = [
            dict(entry)
            for entry in self._entries.values()
            if entry.get("content_hash") == fingerprint
        ]
        return {
            "content_hash": fingerprint,
            "duplicates": matches,
            "duplicate_count": len(matches),
        }

    def _path_for_id(self, article_id: str) -> Path:
        entry = self.get_entry(article_id)
        path = (self.workspace_root / entry["relative_path"]).resolve()
        if not path.exists():
            path = Path(entry["relative_path"]).resolve()
        if not path.exists():
            raise LibraryError("精读文件已不存在。", 404)
        return path

    def read(self, article_id: str) -> tuple[dict, dict]:
        entry = self.get_entry(article_id)
        path = self._path_for_id(article_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LibraryError(f"无法读取该精读文件：{exc}", 422) from exc
        errors = validate_structure(data)
        if errors:
            raise LibraryError("精读文件结构不完整：" + "；".join(errors), 422)
        return data, entry

    def _unique_destination(self, filename_hint: str, fallback_title: str) -> Path:
        stem = Path(filename_hint or "").stem
        if not stem:
            stem = _slugify(fallback_title, "study")
        stem = _slugify(stem, "study")
        candidate = self.study_dir / f"{stem}.json"
        counter = 2
        while candidate.exists():
            candidate = self.study_dir / f"{stem}-{counter}.json"
            counter += 1
        return candidate

    def save(
        self,
        data: Any,
        *,
        filename_hint: str = "",
        metadata: dict | None = None,
    ) -> dict:
        with self._lock:
            errors = validate_structure(data)
            if errors:
                raise LibraryError("无法保存精读 JSON：" + "；".join(errors), 422)
            stored = deepcopy(data)
            meta = stored.get("meta") or {}
            now = _now_iso()
            self.refresh()
            fingerprint = _content_hash(stored)
            duplicate_matches = [
                entry
                for entry in self._entries.values()
                if entry.get("content_hash") == fingerprint
            ]
            workspace = stored.get("_workspace")
            if not isinstance(workspace, dict):
                workspace = {}
            article_uid = eprint(workspace.get("article_uid"))
            if not _ARTICLE_UID_RE.fullmatch(article_uid):
                article_uid = _new_article_uid()
            elif any(
                entry.get("article_uid") == article_uid
                for entry in self._entries.values()
            ):
                article_uid = _new_article_uid()
            workspace["article_uid"] = article_uid
            workspace["content_hash"] = fingerprint
            workspace["schema_version"] = 2
            if duplicate_matches:
                workspace["duplicate_of_uid"] = str(
                    duplicate_matches[0].get("article_uid") or ""
                )
            else:
                workspace.pop("duplicate_of_uid", None)
            workspace.setdefault("created_at", now)
            workspace["updated_at"] = now
            if metadata:
                safe_metadata = {
                    key: value
                    for key, value in metadata.items()
                    if key
                    in {
                        "model",
                        "api_mode",
                        "generator",
                        "prompt_version",
                        "source_text_words",
                        "model_chain",
                        "model_attempts",
                        "attempt_count",
                        "usage",
                        "calls",
                        "estimated_cost",
                        "cost_by_currency",
                        "currency",
                        "analysis_depth",
                        "repaired_fields",
                        "repair_diffs",
                        "repairs",
                        "batch_id",
                    }
                }
                workspace.update(safe_metadata)
            stored["_workspace"] = workspace
            destination = self._unique_destination(filename_hint, meta.get("title_en") or meta.get("title_cn"))
            temporary = destination.with_suffix(".json.tmp")
            payload = json.dumps(stored, ensure_ascii=False, indent=2) + "\n"
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, destination)
            self.refresh(force=True)
            return self.get_entry(article_uid)

    def _trash_manifest(self) -> dict:
        stored, _diagnostic = recover_json_file(
            self.trash_manifest_path,
            {"version": 1, "items": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("items", {}), dict),
        )
        items = stored.get("items") if isinstance(stored, dict) else {}
        return {
            "version": 1,
            "items": {
                str(key): value
                for key, value in (items if isinstance(items, dict) else {}).items()
                if isinstance(value, dict)
            },
        }

    def _persist_trash_manifest(self, manifest: dict) -> None:
        atomic_write_json(self.trash_manifest_path, manifest)

    def _safe_trash_path(self, relative_path: Any) -> Path:
        relative = Path(str(relative_path or ""))
        if relative.is_absolute() or ".." in relative.parts:
            raise LibraryError("回收区路径无效。", 400)
        path = (self.workspace_root / relative).resolve()
        if self.trash_dir not in path.parents or not path.is_file():
            raise LibraryError("回收区文件不存在。", 404)
        return path

    @staticmethod
    def _legacy_trash_id(path: Path) -> str:
        return "legacy-" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]

    def _trash_entry(self, path: Path, metadata: dict | None = None) -> dict:
        metadata = metadata if isinstance(metadata, dict) else {}
        stat = path.stat()
        data = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            data = None
        meta = data.get("meta") if isinstance(data, dict) and isinstance(data.get("meta"), dict) else {}
        article = metadata.get("article") if isinstance(metadata.get("article"), dict) else {}
        return {
            "trash_id": str(metadata.get("trash_id") or self._legacy_trash_id(path)),
            "trash_path": self._relative_path(path),
            "file_name": path.name,
            "title": str(
                article.get("title")
                or metadata.get("title")
                or meta.get("title_en")
                or meta.get("title_cn")
                or path.stem
            ),
            "title_en": str(article.get("title_en") or meta.get("title_en") or ""),
            "title_cn": str(article.get("title_cn") or meta.get("title_cn") or ""),
            "source": str(article.get("source") or meta.get("source") or ""),
            "article_id": str(article.get("id") or metadata.get("article_id") or ""),
            "article_uid": str(
                article.get("article_uid")
                or metadata.get("article_uid")
                or ""
            ),
            "original_path": str(metadata.get("original_path") or ""),
            "deleted_at": str(
                metadata.get("deleted_at")
                or datetime.fromtimestamp(
                    stat.st_mtime,
                    timezone.utc,
                ).replace(microsecond=0).isoformat()
            ),
            "size": int(stat.st_size),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "recoverable": True,
        }

    def list_trash(self) -> list[dict]:
        with self._lock:
            manifest = self._trash_manifest()
            metadata_by_path = {
                str(item.get("trash_path") or ""): item
                for item in manifest["items"].values()
                if item.get("trash_path")
            }
            rows = []
            for path in self.trash_dir.rglob("*"):
                if not path.is_file() or path.name.startswith("."):
                    continue
                relative = self._relative_path(path)
                rows.append(self._trash_entry(path, metadata_by_path.get(relative)))
            rows.sort(key=lambda item: item.get("deleted_at", ""), reverse=True)
            return rows

    def _find_trash_entry(self, trash_id: str) -> tuple[dict, Path]:
        wanted = str(trash_id or "")
        for entry in self.list_trash():
            if entry["trash_id"] == wanted:
                return entry, self._safe_trash_path(entry["trash_path"])
        raise LibraryError("回收区中没有这个文件。", 404)

    def _restore_destination(self, entry: dict) -> Path:
        relative = str(entry.get("original_path") or "").strip()
        if relative:
            destination = (self.workspace_root / relative).resolve()
            if (
                destination != self.workspace_root
                and self.workspace_root in destination.parents
                and self.trash_dir not in destination.parents
                and "backups" not in destination.parts
            ):
                candidate = destination
            else:
                candidate = self.study_dir / Path(relative).name
        else:
            candidate = self.study_dir / str(entry.get("file_name") or "restored.json")
        stem = candidate.stem
        counter = 2
        while candidate.exists():
            candidate = candidate.with_name(f"{stem}-{counter}{candidate.suffix}")
            counter += 1
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def restore_trash(self, trash_id: str) -> dict:
        with self._lock:
            entry, source = self._find_trash_entry(trash_id)
            destination = self._restore_destination(entry)
            shutil.move(str(source), str(destination))
            manifest = self._trash_manifest()
            manifest["items"].pop(entry["trash_id"], None)
            self._persist_trash_manifest(manifest)
            self.refresh(force=True)
            identity_key = entry.get("article_uid") or entry.get("article_id")
            restored = self.get_entry(identity_key) if identity_key else None
            if restored is None:
                restored_id = self._make_id(destination)
                restored = self.get_entry(restored_id)
            return {
                "restored": True,
                "trash_id": entry["trash_id"],
                "from": entry["trash_path"],
                "to": restored["relative_path"],
                "article": restored,
            }

    def permanently_delete_trash(self, trash_id: str) -> dict:
        with self._lock:
            entry, source = self._find_trash_entry(trash_id)
            content_hash = entry["sha256"]
            source.unlink()
            manifest = self._trash_manifest()
            manifest["items"].pop(entry["trash_id"], None)
            self._persist_trash_manifest(manifest)
            stored, _diagnostic = recover_json_file(
                self.trash_deletion_log_path,
                {"version": 1, "records": []},
                lambda value: isinstance(value, dict)
                and isinstance(value.get("records", []), list),
            )
            records = (
                stored.get("records")
                if isinstance(stored, dict) and isinstance(stored.get("records"), list)
                else []
            )
            receipt = {
                "trash_id": entry["trash_id"],
                "deleted_at": _now_iso(),
                "title": entry["title"],
                "source": entry["source"],
                "article_id": entry["article_id"],
                "article_uid": entry["article_uid"],
                "original_path": entry["original_path"],
                "size": entry["size"],
                "sha256": content_hash,
            }
            atomic_write_json(
                self.trash_deletion_log_path,
                {
                    "version": 1,
                    "records": [receipt, *records][:500],
                },
            )
            return {
                "deleted_permanently": True,
                "receipt": receipt,
            }

    def delete(self, article_id: str) -> dict:
        with self._lock:
            entry = self.get_entry(article_id)
            path = self._path_for_id(article_id)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            trash_path = self.trash_dir / f"{stamp}-{path.name}"
            counter = 2
            while trash_path.exists():
                trash_path = self.trash_dir / f"{stamp}-{counter}-{path.name}"
                counter += 1
            size = path.stat().st_size
            deleted_at = _now_iso()
            trash_id = "trash_" + uuid.uuid4().hex[:20]
            shutil.move(str(path), str(trash_path))
            manifest = self._trash_manifest()
            manifest["items"][trash_id] = {
                "trash_id": trash_id,
                "trash_path": self._relative_path(trash_path),
                "original_path": entry["relative_path"],
                "deleted_at": deleted_at,
                "size": size,
                "title": entry.get("title") or "",
                "article_id": entry.get("id") or "",
                "article_uid": entry.get("article_uid") or "",
                "article": {
                    key: entry.get(key)
                    for key in (
                        "id",
                        "article_uid",
                        "title",
                        "title_en",
                        "title_cn",
                        "source",
                        "relative_path",
                    )
                },
            }
            self._persist_trash_manifest(manifest)
            self.refresh(force=True)
            return {
                "deleted": True,
                "trash_id": trash_id,
                "article": entry,
                "trash_path": self._relative_path(trash_path),
                "recoverable": True,
            }
