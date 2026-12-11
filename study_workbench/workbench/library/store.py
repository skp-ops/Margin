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
from workbench.library.difficulty import compute_difficulty
from workbench.core.persistence import atomic_write_json, recover_json_file


_ARTICLE_UID_RE = re.compile(r"^art_[A-Za-z0-9]{8,48}$")


class LibraryError(RuntimeError):
    """A user-facing error raised by the local study library."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", text or ""))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return number


def is_study_data(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    meta = data.get("meta")
    paragraphs = data.get("paragraphs")
    if not isinstance(meta, dict) or not isinstance(paragraphs, list) or not paragraphs:
        return False
    if not eprint(meta.get("title_en")) and not eprint(meta.get("title_cn")):
        return False
    return any(isinstance(paragraph, dict) and eprint(paragraph.get("en")) for paragraph in paragraphs)


def validate_structure(data: Any) -> list[str]:
    """Return structural errors that would make a study unusable."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["JSON 顶层必须是对象"]
    meta = data.get("meta")
    paragraphs = data.get("paragraphs")
    if not isinstance(meta, dict):
        errors.append("缺少 meta 对象")
    elif not eprint(meta.get("title_en")) and not eprint(meta.get("title_cn")):
        errors.append("meta 中至少需要 title_en 或 title_cn")
    if not isinstance(paragraphs, list) or not paragraphs:
        errors.append("paragraphs 必须是非空数组")
        return errors
    for number, paragraph in enumerate(paragraphs, 1):
        if not isinstance(paragraph, dict):
            errors.append(f"第 {number} 个段落不是对象")
            continue
        if not eprint(paragraph.get("en")):
            errors.append(f"第 {number} 个段落缺少英文原文")
    return errors


def _slugify(value: str, fallback: str = "study") -> str:
    value = value.replace("’", "'").replace("—", "-").replace("–", "-")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    slug = slug[:72].strip("-")
    return slug or fallback


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_article_uid() -> str:
    return "art_" + uuid.uuid4().hex[:24]


def _normalized_fingerprint_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", eprint(value))
    return re.sub(r"\s+", " ", text).strip().casefold()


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


def _normalize_vocabulary_alternative(value: Any) -> dict:
    """Keep writing and spoken alternatives compact and JSON-safe."""
    if isinstance(value, str):
        expression = eprint(value)
        return {"expr": expression, "usage": "", "example": ""} if expression else {}
    if not isinstance(value, dict):
        return {}
    alternative = {
        "expr": eprint(value.get("expr") or value.get("expression")),
        "usage": eprint(value.get("usage") or value.get("note")),
        "example": eprint(
            value.get("example")
            or value.get("example_en")
            or value.get("example_cn")
        ),
    }
    return alternative if any(alternative.values()) else {}


def legacy_study_storage_key(data: dict) -> str:
    """Reproduce the renderer's historical title-based localStorage key."""
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    title = str(meta.get("title_en") or "article")
    return "periodical_study_v2_" + re.sub(r"[^a-zA-Z0-9]+", "_", title)[:56]


def stable_study_storage_key(article_uid: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", str(article_uid or "article"))[:80]
    return f"periodical_study_v2_{safe}"


class StudyLibrary:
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

    def _relative_path(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.workspace_root).as_posix()
        except ValueError:
            return path.resolve().as_posix()

    def _make_id(self, path: Path) -> str:
        identity = self._relative_path(path)
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]

    @staticmethod
    def _append_identity_value(values: list, value: Any, limit: int = 64) -> None:
        text = eprint(value)
        if text and text not in values:
            values.append(text)
        if len(values) > limit:
            del values[:-limit]

    def _load_registry(self) -> None:
        self._registry = {"version": 1, "articles": {}}
        if not self.registry_path.is_file():
            return
        stored, diagnostic = recover_json_file(
            self.registry_path,
            {"version": 1, "articles": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("articles"), dict),
        )
        articles = stored.get("articles") if isinstance(stored, dict) else {}
        self._registry = {"version": 1, "articles": articles}
        self._registry_serialized = json.dumps(
            self._registry,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if not diagnostic.get("writable", True):
            self._registry_error = str(diagnostic.get("error") or "注册表需要修复")
            self._registry_write_blocked = True

    def _persist_registry(self) -> None:
        if self._registry_write_blocked:
            return
        serialized = json.dumps(
            self._registry,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if serialized == self._registry_serialized:
            return
        atomic_write_json(self.registry_path, self._registry)
        self._registry_serialized = serialized

    def _registry_records(self) -> dict[str, dict]:
        records = self._registry.get("articles")
        if not isinstance(records, dict):
            records = {}
            self._registry["articles"] = records
        return records

    def _new_identity_record(
        self,
        *,
        article_uid: str,
        canonical_id: str,
        relative_path: str,
        content_hash: str,
        title: str,
        source: str,
        legacy_id: str,
        now: str,
    ) -> dict:
        return {
            "article_uid": article_uid,
            "id": canonical_id,
            "current_path": relative_path,
            "paths": [relative_path],
            "legacy_ids": list(dict.fromkeys([canonical_id, legacy_id])),
            "content_hash": content_hash,
            "content_history": [content_hash],
            "titles": [title] if title else [],
            "sources": [source] if source else [],
            "first_seen_at": now,
            "updated_at": now,
            "duplicate_of_uid": "",
        }

    def _identity_for_entry(
        self,
        entry: dict,
        *,
        path: Path,
        current_paths: set[str],
        claimed_uids: set[str],
    ) -> dict:
        records = self._registry_records()
        relative_path = self._relative_path(path)
        legacy_id = str(entry["legacy_id"])
        embedded_uid = eprint(entry.get("_embedded_uid"))
        content_hash = str(entry["content_hash"])
        now = _now_iso()
        record: dict | None = None
        identity_match = "new"

        if embedded_uid:
            candidate = records.get(embedded_uid)
            duplicate_embedded = embedded_uid in claimed_uids
            if isinstance(candidate, dict) and embedded_uid not in claimed_uids:
                record = candidate
                identity_match = "embedded_uid"
            else:
                article_uid = embedded_uid
                if duplicate_embedded:
                    article_uid = _new_article_uid()
                record = self._new_identity_record(
                    article_uid=article_uid,
                    canonical_id=article_uid,
                    relative_path=relative_path,
                    content_hash=content_hash,
                    title=str(entry.get("title") or ""),
                    source=str(entry.get("source") or ""),
                    legacy_id=legacy_id,
                    now=now,
                )
                records[article_uid] = record
                identity_match = (
                    "duplicate_embedded_uid"
                    if duplicate_embedded
                    else "embedded_uid"
                )
        else:
            for candidate in records.values():
                if not isinstance(candidate, dict) or candidate.get("article_uid") in claimed_uids:
                    continue
                paths = candidate.get("paths") if isinstance(candidate.get("paths"), list) else []
                if candidate.get("current_path") == relative_path or relative_path in paths:
                    record = candidate
                    identity_match = "matched_path"
                    break

            if record is None:
                moved_candidates = []
                for candidate in records.values():
                    if not isinstance(candidate, dict) or candidate.get("article_uid") in claimed_uids:
                        continue
                    hashes = [
                        candidate.get("content_hash"),
                        *(
                            candidate.get("content_history")
                            if isinstance(candidate.get("content_history"), list)
                            else []
                        ),
                    ]
                    if content_hash not in hashes:
                        continue
                    if candidate.get("current_path") not in current_paths:
                        moved_candidates.append(candidate)
                if len(moved_candidates) == 1:
                    record = moved_candidates[0]
                    identity_match = "moved_by_content"

        if record is None:
            article_uid = _new_article_uid()
            record = self._new_identity_record(
                article_uid=article_uid,
                canonical_id=legacy_id,
                relative_path=relative_path,
                content_hash=content_hash,
                title=str(entry.get("title") or ""),
                source=str(entry.get("source") or ""),
                legacy_id=legacy_id,
                now=now,
            )
            records[article_uid] = record

        article_uid = eprint(record.get("article_uid")) or str(record.get("id") or "")
        record["article_uid"] = article_uid
        record["id"] = eprint(record.get("id")) or legacy_id
        record["current_path"] = relative_path
        paths = record.get("paths") if isinstance(record.get("paths"), list) else []
        legacy_ids = (
            record.get("legacy_ids")
            if isinstance(record.get("legacy_ids"), list)
            else []
        )
        content_history = (
            record.get("content_history")
            if isinstance(record.get("content_history"), list)
            else []
        )
        titles = record.get("titles") if isinstance(record.get("titles"), list) else []
        sources = record.get("sources") if isinstance(record.get("sources"), list) else []
        self._append_identity_value(paths, relative_path)
        self._append_identity_value(legacy_ids, legacy_id)
        self._append_identity_value(legacy_ids, article_uid)
        self._append_identity_value(content_history, content_hash)
        if entry.get("title"):
            self._append_identity_value(titles, entry.get("title"))
        if entry.get("source"):
            self._append_identity_value(sources, entry.get("source"))
        record.update(
            {
                "paths": paths,
                "legacy_ids": legacy_ids,
                "content_hash": content_hash,
                "content_history": content_history,
                "titles": titles,
                "sources": sources,
                "updated_at": now,
            }
        )
        claimed_uids.add(article_uid)

        aliases = list(
            dict.fromkeys(
                [
                    str(record["id"]),
                    article_uid,
                    *legacy_ids,
                    *(
                        hashlib.sha256(path_value.encode("utf-8")).hexdigest()[:20]
                        for path_value in paths
                    ),
                ]
            )
        )
        entry.update(
            {
                "id": str(record["id"]),
                "article_uid": article_uid,
                "aliases": aliases,
                "legacy_ids": list(legacy_ids),
                "path_aliases": list(paths),
                "content_hash": content_hash,
                "content_hashes": list(content_history),
                "identity_match": identity_match,
                "title_aliases": list(titles),
                "source_aliases": list(sources),
                "legacy_storage_keys": list(
                    dict.fromkeys(
                        legacy_study_storage_key({"meta": {"title_en": title}})
                        for title in titles
                        if title
                    )
                ),
            }
        )
        entry.pop("_embedded_uid", None)
        entry.pop("legacy_id", None)
        return record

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

    @staticmethod
    def _vocab_count(data: dict) -> int:
        seen: set[str] = set()
        for paragraph in _as_list(data.get("paragraphs")):
            for item in _as_list(paragraph.get("vocab")):
                if not isinstance(item, dict):
                    continue
                term = eprint(item.get("term")).casefold()
                if term:
                    seen.add(term)
        for item in _as_list((data.get("vocab_summary") or {}).get("extra_items")):
            if not isinstance(item, dict):
                continue
            term = eprint(item.get("term")).casefold()
            if term:
                seen.add(term)
        return len(seen)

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

    def vocabulary_entries(self) -> list[dict]:
        """Return cross-article vocabulary entries with writing/spoken variants."""
        self.refresh()
        return self._learning_vocabulary()

    @staticmethod
    def _normalize_vocab_term(value: Any) -> str:
        text = eprint(value).replace("’", "'").replace("‘", "'")
        return re.sub(r"\s+", " ", text).strip().casefold()

    def _learning_vocabulary(self) -> list[dict]:
        paths = self._candidate_files()
        fingerprint = self._file_fingerprint(paths)
        with self._lock:
            if self._learning_cache is not None and fingerprint == self._learning_fingerprint:
                return self._learning_cache["entries"]
            entry_lookup = {
                entry["relative_path"]: entry for entry in self._entries.values()
            }
            file_cache: dict[str, dict] = {}
            all_occurrences: list[dict] = []
            for path in paths:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                file_fingerprint = (stat.st_mtime_ns, stat.st_size)
                cache_key = str(path)
                cached = self._vocab_file_cache.get(cache_key)
                if cached and cached.get("fingerprint") == file_fingerprint:
                    occurrences = cached.get("occurrences", [])
                else:
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                        data = None
                    occurrences = []
                    if is_study_data(data):
                        relative_path = self._relative_path(path)
                        entry = entry_lookup.get(relative_path) or {}
                        article_id = eprint(entry.get("id")) or self._make_id(path)
                        title = entry.get("title") or eprint((data.get("meta") or {}).get("title_en"))
                        for paragraph_number, paragraph in enumerate(_as_list(data.get("paragraphs")), start=1):
                            if not isinstance(paragraph, dict):
                                continue
                            try:
                                paragraph_index = int(paragraph.get("index") or paragraph_number)
                            except (TypeError, ValueError):
                                paragraph_index = paragraph_number
                            for item in _as_list(paragraph.get("vocab")):
                                if not isinstance(item, dict):
                                    continue
                                occurrences.append(
                                    {
                                        "article_id": article_id,
                                        "article_title": title,
                                        "paragraph_index": paragraph_index,
                                        "term": eprint(item.get("term")),
                                        "meaning": eprint(item.get("meaning")),
                                        "pos": eprint(item.get("pos")),
                                        "kind": eprint(item.get("kind")),
                                        "tier": eprint(item.get("tier")) or "must_master",
                                        "writing_alt": _normalize_vocabulary_alternative(
                                            item.get("writing_alt")
                                        ),
                                        "spoken_alt": _normalize_vocabulary_alternative(
                                            item.get("spoken_alt")
                                        ),
                                    }
                                )
                        summary = (
                            data.get("vocab_summary")
                            if isinstance(data.get("vocab_summary"), dict)
                            else {}
                        )
                        for item in _as_list(summary.get("extra_items")):
                            if not isinstance(item, dict):
                                continue
                            occurrences.append(
                                {
                                    "article_id": article_id,
                                    "article_title": title,
                                    "paragraph_index": 0,
                                    "term": eprint(item.get("term")),
                                    "meaning": eprint(item.get("meaning")),
                                    "pos": eprint(item.get("pos")),
                                    "kind": eprint(item.get("kind")),
                                    "tier": eprint(item.get("tier")) or "must_master",
                                    "writing_alt": _normalize_vocabulary_alternative(
                                        item.get("writing_alt")
                                    ),
                                    "spoken_alt": _normalize_vocabulary_alternative(
                                        item.get("spoken_alt")
                                    ),
                                }
                            )
                file_cache[cache_key] = {
                    "fingerprint": file_fingerprint,
                    "occurrences": occurrences,
                }
                all_occurrences.extend(occurrences)
            self._vocab_file_cache = file_cache
            aggregates: dict[str, dict] = {}
            for occurrence in all_occurrences:
                normalized = self._normalize_vocab_term(occurrence.get("term"))
                if not normalized:
                    continue
                article_id = occurrence["article_id"]
                row = aggregates.setdefault(
                    normalized,
                    {
                        "normalized": normalized,
                        "term": occurrence["term"],
                        "article_ids": set(),
                        "paragraphs": set(),
                        "occurrences": [],
                        "meanings": set(),
                        "pos": set(),
                        "kinds": set(),
                        "tiers": set(),
                        "writing_alternatives": [],
                        "spoken_alternatives": [],
                        "_writing_alt_keys": set(),
                        "_spoken_alt_keys": set(),
                    },
                )
                row["article_ids"].add(article_id)
                row["paragraphs"].add((article_id, occurrence["paragraph_index"]))
                if occurrence["meaning"]:
                    row["meanings"].add(occurrence["meaning"])
                if occurrence["pos"]:
                    row["pos"].add(occurrence["pos"])
                if occurrence["kind"]:
                    row["kinds"].add(occurrence["kind"])
                if occurrence["tier"]:
                    row["tiers"].add(occurrence["tier"])
                for field, output_field, keys_field in (
                    ("writing_alt", "writing_alternatives", "_writing_alt_keys"),
                    ("spoken_alt", "spoken_alternatives", "_spoken_alt_keys"),
                ):
                    alternative = occurrence.get(field)
                    if not isinstance(alternative, dict) or not alternative.get("expr"):
                        continue
                    identity = (
                        alternative.get("expr", ""),
                        alternative.get("usage", ""),
                        alternative.get("example", ""),
                    )
                    if identity in row[keys_field]:
                        continue
                    row[keys_field].add(identity)
                    row[output_field].append(
                        {
                            **alternative,
                            "article_id": article_id,
                            "article_title": occurrence["article_title"],
                            "paragraph_index": occurrence["paragraph_index"],
                        }
                    )
                if len(row["occurrences"]) < 30:
                    row["occurrences"].append(occurrence)
            entries = []
            for row in aggregates.values():
                entries.append(
                    {
                        "normalized": row["normalized"],
                        "term": row["term"],
                        "article_count": len(row["article_ids"]),
                        "paragraph_count": len(row["paragraphs"]),
                        "article_ids": sorted(row["article_ids"]),
                        "meanings": sorted(row["meanings"]),
                        "pos": sorted(row["pos"]),
                        "kinds": sorted(row["kinds"]),
                        "tiers": sorted(row["tiers"]),
                        "writing_alternatives": row["writing_alternatives"],
                        "spoken_alternatives": row["spoken_alternatives"],
                        "occurrences": row["occurrences"],
                    }
                )
            entries.sort(
                key=lambda item: (
                    -int(item["article_count"]),
                    -int(item["paragraph_count"]),
                    item["term"].casefold(),
                )
            )
            self._learning_cache = {"entries": entries}
            self._learning_fingerprint = fingerprint
            return entries

    def learning_stats(self, progress_payload: dict | None = None) -> dict:
        """Aggregate library vocabulary with browser-supplied local learning progress."""
        self.refresh()
        payload = progress_payload if isinstance(progress_payload, dict) else {}
        articles_progress = (
            payload.get("articles")
            if isinstance(payload.get("articles"), dict)
            else {}
        )
        mastered_terms = {
            self._normalize_vocab_term(term)
            for term in _as_list(payload.get("mastered_terms"))
            if self._normalize_vocab_term(term)
        }
        vocabulary = self._learning_vocabulary()
        article_rows = self.list_entries()
        total_exercises = sum(int(article.get("exercise_count") or 0) for article in article_rows)
        total_vocab = len(vocabulary)
        practiced = 0
        vocab_mastered_count = sum(1 for item in vocabulary if item["normalized"] in mastered_terms)
        learned_articles = 0
        reading_total = 0
        activity_counts: dict[str, int] = {}
        practice_attempt_stats: dict[str, dict[str, int]] = {}
        latest_attempts: dict[tuple[str, str], dict] = {}
        completion_distribution = {"0": 0, "1-49": 0, "50-79": 0, "80-99": 0, "100": 0}
        for article in article_rows:
            record = articles_progress.get(article["id"])
            if not isinstance(record, dict):
                record = {}
            practice = min(
                int(article.get("exercise_count") or 0),
                max(0, int(record.get("practice") or 0)),
            )
            reading = max(0, min(100, int(record.get("reading") or 0)))
            vocab = max(0, int(record.get("vocab") or 0))
            practiced += practice
            reading_total += reading
            if reading or practice or vocab or record.get("lastStudiedAt"):
                learned_articles += 1
            exercise_total = int(article.get("exercise_count") or 0)
            overall = round(
                reading * 0.6 + ((practice / exercise_total) * 100 if exercise_total else 0) * 0.4
            )
            if overall <= 0:
                completion_distribution["0"] += 1
            elif overall < 50:
                completion_distribution["1-49"] += 1
            elif overall < 80:
                completion_distribution["50-79"] += 1
            elif overall < 100:
                completion_distribution["80-99"] += 1
            else:
                completion_distribution["100"] += 1
            dates = set(_as_list(record.get("activityDates")))
            last_studied = eprint(record.get("lastStudiedAt"))
            if last_studied:
                dates.add(last_studied[:10])
            for date in dates:
                if re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                    activity_counts[date] = activity_counts.get(date, 0) + 1
            for attempt in _as_list(record.get("practiceAttempts")):
                if not isinstance(attempt, dict):
                    continue
                exercise_type = eprint(attempt.get("type")) or "unknown"
                row = practice_attempt_stats.setdefault(
                    exercise_type,
                    {"attempts": 0, "correct": 0},
                )
                row["attempts"] += 1
                if attempt.get("correct") is True:
                    row["correct"] += 1
                attempt_id = eprint(attempt.get("id"))
                if attempt_id:
                    latest_attempts[(article["id"], attempt_id)] = {
                        **attempt,
                        "article_id": article["id"],
                        "article_title": article.get("title", ""),
                    }
        today = datetime.now().astimezone().date()
        streak = 0
        cursor = today
        while cursor.isoformat() in activity_counts:
            streak += 1
            cursor -= timedelta(days=1)
        if streak == 0 and (today - timedelta(days=1)).isoformat() in activity_counts:
            cursor = today - timedelta(days=1)
            while cursor.isoformat() in activity_counts:
                streak += 1
                cursor -= timedelta(days=1)
        trend = []
        for days_ago in range(29, -1, -1):
            date = (today - timedelta(days=days_ago)).isoformat()
            trend.append({"date": date, "article_count": activity_counts.get(date, 0)})
        active_last_7 = sum(row["article_count"] for row in trend[-7:])
        active_last_30 = sum(row["article_count"] for row in trend)
        mastered = [item for item in vocabulary if item["normalized"] in mastered_terms]
        unmastered = [item for item in vocabulary if item["normalized"] not in mastered_terms]
        repeated = [item for item in unmastered if item["article_count"] >= 2]
        writing_repeated = [
            item
            for item in repeated
            if "writing_upgrade" in item.get("tiers", [])
        ]
        mastered_rare = [item for item in mastered if item["article_count"] <= 1]
        wrong_ids = {
            article_id
            for article_id, record in articles_progress.items()
            if isinstance(record, dict) and _as_list(record.get("wrongExerciseIds"))
        }
        exercise_totals: dict[str, int] = {}
        for article in article_rows:
            for exercise_type, count in (article.get("exercise_types") or {}).items():
                exercise_totals[exercise_type] = exercise_totals.get(exercise_type, 0) + int(count or 0)
        for exercise_type in practice_attempt_stats:
            exercise_totals.setdefault(exercise_type, 0)
        practice_types = []
        for key, total in sorted(exercise_totals.items()):
            attempt_row = practice_attempt_stats.get(key, {"attempts": 0, "correct": 0})
            practice_types.append(
                {
                    "type": key,
                    "total": total,
                    "attempts": attempt_row["attempts"],
                    "correct": attempt_row["correct"],
                    "accuracy": (
                        round(attempt_row["correct"] / attempt_row["attempts"] * 100, 1)
                        if attempt_row["attempts"]
                        else None
                    ),
                }
            )
        repeated_mistakes: dict[str, dict] = {}
        for attempt in latest_attempts.values():
            if attempt.get("correct") is True:
                continue
            prompt = eprint(attempt.get("prompt")) or eprint(attempt.get("id"))
            normalized_prompt = re.sub(r"\s+", " ", prompt).strip().casefold()
            if not normalized_prompt:
                continue
            row = repeated_mistakes.setdefault(
                normalized_prompt,
                {
                    "prompt": prompt,
                    "type": eprint(attempt.get("type")) or "unknown",
                    "article_ids": set(),
                    "article_titles": set(),
                },
            )
            row["article_ids"].add(attempt["article_id"])
            if attempt.get("article_title"):
                row["article_titles"].add(attempt["article_title"])
        repeated_wrong_items = [
            {
                "prompt": row["prompt"],
                "type": row["type"],
                "article_count": len(row["article_ids"]),
                "article_titles": sorted(row["article_titles"]),
            }
            for row in repeated_mistakes.values()
        ]
        repeated_wrong_items.sort(
            key=lambda row: (-int(row["article_count"]), row["prompt"].casefold())
        )
        cache_fingerprint = json.dumps(self._learning_fingerprint or (), separators=(",", ":"))
        return {
            "generated_at": _now_iso(),
            "privacy": "stats-computed-locally",
            "summary": {
                "article_count": len(article_rows),
                "learned_article_count": learned_articles,
                "reading_average": round(reading_total / len(article_rows), 1) if article_rows else 0,
                "exercise_total": total_exercises,
                "exercise_completed": practiced,
                "exercise_completion_rate": round(practiced / total_exercises * 100, 1) if total_exercises else 0,
                "vocab_total": total_vocab,
                "vocab_mastered": vocab_mastered_count,
                "vocab_mastery_rate": round(vocab_mastered_count / total_vocab * 100, 1) if total_vocab else 0,
                "streak_days": streak,
                "active_last_7_days": active_last_7,
                "active_last_30_days": active_last_30,
                "articles_with_wrong_answers": len(wrong_ids),
            },
            "trend_30_days": trend,
            "completion_distribution": completion_distribution,
            "practice_types": practice_types,
            "high_frequency_unmastered": repeated[:100],
            "writing_expressions": writing_repeated[:60],
            "mastered_but_rare": mastered_rare[:60],
            "repeated_mistakes": repeated_wrong_items[:60],
            "repeated_wrong_articles": [
                article
                for article in article_rows
                if article["id"] in wrong_ids
            ][:60],
            "vocabulary": vocabulary,
            "cache": {
                "fingerprint": hashlib.sha256(cache_fingerprint.encode("utf-8")).hexdigest()[:20],
                "article_files": len(self._candidate_files()),
            },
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

    def identity_health(self) -> dict:
        self.refresh()
        uids = [entry.get("article_uid") for entry in self._entries.values()]
        return {
            "registry_path": self._relative_path(self.registry_path),
            "registry_error": self._registry_error,
            "registry_write_blocked": self._registry_write_blocked,
            "article_count": len(self._entries),
            "unique_uid_count": len({uid for uid in uids if uid}),
            "duplicate_uid_count": len(uids) - len({uid for uid in uids if uid}),
            "duplicate_content_count": sum(
                1 for entry in self._entries.values() if entry.get("duplicate_of_uid")
            ),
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
