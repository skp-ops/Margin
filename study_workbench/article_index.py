"""Incremental article metadata and difficulty index."""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

from common import text_value as _text, utc_now as _now
from persistence import atomic_write_json, recover_json_file


class ArticleIndex:
    """Persist card, aggregation, and difficulty data without rereading JSON."""

    RECORD_FIELDS = (
        "id",
        "article_uid",
        "relative_path",
        "title",
        "title_en",
        "title_cn",
        "source",
        "publisher",
        "category",
        "difficulty",
        "word_count",
        "paragraph_count",
        "vocab_count",
        "exercise_count",
        "exercise_types",
        "analysis_depth",
        "content_hash",
        "file_mtime_ns",
        "file_size",
        "modified_at",
        "created_at",
        "duplicate_of_uid",
    )

    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "index" / "article_index.json"
        self._lock = threading.RLock()
        self._records: dict[str, dict] = {}
        self._serialized = ""
        self._write_blocked = False
        self._load()

    def _load(self) -> None:
        stored, diagnostic = recover_json_file(
            self.path,
            {"version": 1, "articles": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("articles", {}), dict),
        )
        articles = stored.get("articles") if isinstance(stored, dict) else {}
        self._records = {
            _text(key): value
            for key, value in (articles if isinstance(articles, dict) else {}).items()
            if _text(key) and isinstance(value, dict)
        }
        self._serialized = json.dumps(
            {"version": 1, "articles": self._records},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        self._write_blocked = not bool(diagnostic.get("writable", True))

    def _persist(self) -> None:
        payload = {
            "version": 1,
            "updated_at": _now(),
            "articles": self._records,
        }
        serialized = json.dumps(
            {"version": 1, "articles": self._records},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if serialized == self._serialized:
            return
        if self._write_blocked:
            # The index is derived, unlike learning state. recover_json_file
            # has already preserved a .corrupt copy; rebuild the index safely
            # from article metadata without touching article JSON files.
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(self.path.suffix + ".rebuild.tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, self.path)
            self._write_blocked = False
            self._serialized = serialized
            return
        atomic_write_json(self.path, payload)
        self._serialized = serialized

    @staticmethod
    def _difficulty_record(entry: dict) -> dict:
        value = entry.get("_difficulty")
        if not isinstance(value, dict):
            value = {}
        recommended = value.get("recommended_rank")
        if not isinstance(recommended, dict):
            recommended = {}
        return {
            "score": round(float(value.get("score") or 0), 1),
            "recommended_rank": copy.deepcopy(recommended),
            "recommended_rank_key": _text(recommended.get("key")),
            "recommended_rank_index": int(recommended.get("index") or 0),
            "recommended_depth": _text(value.get("recommended_depth")),
            "lexical": round(float(value.get("lexical") or 0), 1),
            "syntax": round(float(value.get("syntax") or 0), 1),
            "abstraction": round(float(value.get("abstraction") or 0), 1),
            "idiom": round(float(value.get("idiom") or 0), 1),
            "structure": round(float(value.get("structure") or 0), 1),
            "model_prior": round(float(value.get("model_prior") or 0), 1),
            "features": copy.deepcopy(value.get("features") or {}),
            "computed_at": _text(value.get("computed_at")) or _now(),
        }

    def _record_for_entry(self, entry: dict, previous: dict | None) -> dict:
        uid = _text(entry.get("article_uid")) or _text(entry.get("id"))
        content_hash = _text(entry.get("content_hash"))
        difficulty = self._difficulty_record(entry)
        difficulty["modified_at"] = _text(entry.get("modified_at"))
        unchanged = bool(
            previous
            and _text(previous.get("content_hash")) == content_hash
            and _text(previous.get("article_uid")) == uid
            and isinstance(previous.get("difficulty_data"), dict)
        )
        record = {
            key: copy.deepcopy(value)
            for key, value in entry.items()
            if not key.startswith("_")
        }
        record["article_uid"] = uid
        record["difficulty_data"] = (
            copy.deepcopy(previous.get("difficulty_data"))
            if unchanged
            else difficulty
        )
        record["indexed_at"] = (
            _text(previous.get("indexed_at"))
            if unchanged
            else _now()
        )
        return record

    def sync(self, entries: list[dict]) -> list[dict]:
        with self._lock:
            records: dict[str, dict] = {}
            changed = False
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                uid = _text(entry.get("article_uid")) or _text(entry.get("id"))
                if not uid:
                    continue
                previous = self._records.get(uid)
                record = self._record_for_entry(entry, previous)
                records[uid] = record
                if not previous or any(
                    previous.get(key) != record.get(key)
                    for key in (
                        "content_hash",
                        "relative_path",
                        "file_mtime_ns",
                        "file_size",
                        "difficulty_data",
                    )
                ):
                    changed = True
            if set(records) != set(self._records):
                changed = True
            self._records = records
            if changed:
                self._persist()
            return self.records()

    def get(self, identifier: str) -> dict | None:
        needle = _text(identifier)
        if not needle:
            return None
        with self._lock:
            record = self._records.get(needle)
            if record:
                return copy.deepcopy(record)
            for candidate in self._records.values():
                if needle in {
                    _text(candidate.get("id")),
                    _text(candidate.get("article_uid")),
                    _text(candidate.get("relative_path")),
                }:
                    return copy.deepcopy(candidate)
        return None

    def records(self) -> list[dict]:
        with self._lock:
            rows = [copy.deepcopy(record) for record in self._records.values()]
        return sorted(
            rows,
            key=lambda row: (
                _text(row.get("modified_at")),
                _text(row.get("title")).casefold(),
            ),
            reverse=True,
        )

    def health(self) -> dict:
        with self._lock:
            return {
                "path": str(self.path),
                "count": len(self._records),
                "write_blocked": self._write_blocked,
            }

    def query(
        self,
        *,
        query: str = "",
        source: str = "",
        sort: str = "recent",
        limit: int | None = None,
        cursor: int = 0,
        rows_override: list[dict] | None = None,
    ) -> tuple[list[dict], int | None]:
        needle = _text(query).casefold()
        source_needle = _text(source).casefold()
        rows = []
        source_rows = rows_override if rows_override is not None else self.records()
        for row in source_rows:
            if source_needle and source_needle != "all":
                if source_needle not in _text(row.get("source")).casefold() and source_needle != _text(row.get("publisher")).casefold():
                    continue
            if needle:
                searchable = " ".join(
                    [
                        _text(row.get("title")),
                        _text(row.get("title_en")),
                        _text(row.get("title_cn")),
                        _text(row.get("source")),
                        _text(row.get("category")),
                    ]
                ).casefold()
                if needle not in searchable:
                    continue
            rows.append(row)

        if sort == "title":
            rows.sort(key=lambda row: _text(row.get("title")).casefold())
        elif sort == "difficulty":
            rows.sort(
                key=lambda row: float(
                    (row.get("difficulty_data") or {}).get("score") or 0
                ),
                reverse=True,
            )
        elif sort == "progress":
            rows.sort(
                key=lambda row: float(row.get("_progress_percent") or 0),
                reverse=True,
            )
        else:
            rows.sort(
                key=lambda row: (
                    _text(row.get("modified_at")),
                    _text(row.get("title")).casefold(),
                ),
                reverse=True,
            )
        offset = max(0, int(cursor or 0))
        if limit is None:
            return rows[offset:], None
        bounded = max(1, min(500, int(limit)))
        page = rows[offset : offset + bounded]
        next_cursor = offset + len(page) if offset + len(page) < len(rows) else None
        return page, next_cursor
