"""SQLite FTS5 search index for articles and learning assets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote as url_quote

from common import list_value as _as_list
from common import text_value as _text, utc_now as _now, utc_stamp as _stamp


SEARCH_GROUPS = {
    "article": "articles",
    "paragraph": "paragraphs",
    "vocabulary": "vocabulary",
    "pattern": "patterns",
    "mistake": "mistakes",
    "annotation": "annotations",
}
KIND_LABELS = {
    "article": "文章",
    "paragraph": "段落",
    "vocabulary": "词汇",
    "pattern": "句型",
    "mistake": "错题",
    "annotation": "批注",
}
ARTICLE_ORIGIN = "article"
STATE_ORIGIN = "state"


class SearchIndexError(RuntimeError):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _compact(value: Any) -> str:
    return re.sub(r"\s+", " ", _text(value))


def _query_tokens(query: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9_]+|[\u3400-\u9fff]+", query)


def _fts_query(query: str) -> str:
    tokens = _query_tokens(query)[:12]
    if not tokens:
        return ""
    escaped = [
        '"' + token.replace('"', '""') + '"*'
        for token in tokens
    ]
    return " AND ".join(escaped)


def _year_from(*values: Any) -> str:
    for value in values:
        match = re.search(r"\b(20\d{2})\b", _text(value))
        if match:
            return match.group(1)
    return ""


def _reading_status(record: dict | None) -> str:
    if not isinstance(record, dict):
        return "unread"
    reading = float(record.get("reading") or 0)
    done = int(record.get("practice") or 0)
    total = int(record.get("practiceTotal") or 0)
    overall = reading * 0.6 + (
        min(1.0, done / total) * 100.0 if total else 0.0
    ) * 0.4
    if overall >= 100:
        return "completed"
    if reading > 0 or done > 0:
        return "reading"
    return "unread"


class SearchIndex:
    """One FTS table with incremental article and learning-state synchronization."""

    def __init__(self, data_root: Path):
        self.data_root = Path(data_root)
        self.path = self.data_root / "index" / "search.db"
        self.dictionary_path = self.data_root / "questions" / "dictionary.json"
        self._dictionary_cache_signature = ""
        self._dictionary_cache: list[dict] = []
        self._lock = threading.RLock()
        self._ensure_database()

    def _dictionary_questions(self) -> list[dict]:
        try:
            stat = self.dictionary_path.stat()
        except OSError:
            self._dictionary_cache_signature = ""
            self._dictionary_cache = []
            return []
        signature = f"{stat.st_mtime_ns}:{stat.st_size}"
        if signature == self._dictionary_cache_signature:
            return self._dictionary_cache
        try:
            stored = json.loads(self.dictionary_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return []
        rows = stored.get("questions") if isinstance(stored, dict) else []
        self._dictionary_cache = [
            row for row in rows if isinstance(row, dict)
        ] if isinstance(rows, list) else []
        self._dictionary_cache_signature = signature
        return self._dictionary_cache

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @staticmethod
    def _create_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS search_documents (
                doc_id TEXT PRIMARY KEY,
                origin TEXT NOT NULL,
                article_uid TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                target TEXT NOT NULL DEFAULT '',
                annotation_text TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL DEFAULT '',
                paragraph_index INTEGER NOT NULL DEFAULT 0,
                target_id TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                year TEXT NOT NULL DEFAULT '',
                reading_status TEXT NOT NULL DEFAULT 'all',
                article_title TEXT NOT NULL DEFAULT '',
                article_source TEXT NOT NULL DEFAULT '',
                route TEXT NOT NULL DEFAULT '',
                source_hash TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS search_documents_kind
                ON search_documents(kind)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS search_documents_article
                ON search_documents(article_uid, origin)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS search_articles (
                article_uid TEXT PRIMARY KEY,
                article_id TEXT NOT NULL DEFAULT '',
                article_version TEXT NOT NULL DEFAULT '',
                indexed_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        connection.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
                doc_id UNINDEXED,
                title,
                target,
                annotation_text,
                body,
                tokenize='unicode61 remove_diacritics 2'
            )
            """
        )
        connection.commit()

    def _ensure_database(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as connection:
                self._create_schema(connection)
            return
        except sqlite3.DatabaseError:
            pass
        destination = self.path.with_name(
            f"{self.path.name}.corrupt-{_stamp()}"
        )
        counter = 2
        while destination.exists():
            destination = self.path.with_name(
                f"{self.path.name}.corrupt-{_stamp()}-{counter}"
            )
            counter += 1
        if self.path.exists():
            os.replace(self.path, destination)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.path) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        try:
            with self._connect() as connection:
                self._create_schema(connection)
        except sqlite3.DatabaseError as exc:
            raise SearchIndexError("无法初始化全文检索索引。") from exc

    @staticmethod
    def _row(
        *,
        doc_id: str,
        origin: str,
        article_uid: str,
        kind: str,
        title: str,
        target: str = "",
        annotation_text: str = "",
        body: str = "",
        paragraph_index: int = 0,
        target_id: str = "",
        source: str = "",
        year: str = "",
        reading_status: str = "all",
        article_title: str = "",
        article_source: str = "",
        route: str = "",
        source_hash: str = "",
    ) -> dict:
        return {
            "doc_id": doc_id,
            "origin": origin,
            "article_uid": article_uid,
            "kind": kind,
            "title": _compact(title),
            "target": _compact(target),
            "annotation_text": _compact(annotation_text),
            "body": _compact(body),
            "paragraph_index": max(0, int(paragraph_index or 0)),
            "target_id": _text(target_id),
            "source": _text(source),
            "year": _text(year),
            "reading_status": _text(reading_status) or "all",
            "article_title": _compact(article_title),
            "article_source": _text(article_source),
            "route": _text(route),
            "source_hash": _text(source_hash) or _now(),
        }

    @staticmethod
    def _article_meta(entry: dict, data: dict) -> dict:
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        title_en = _text(meta.get("title_en") or entry.get("title_en"))
        title_cn = _text(meta.get("title_cn") or entry.get("title_cn"))
        title = " · ".join(value for value in (title_en, title_cn) if value)
        if not title:
            title = _text(entry.get("title")) or "未命名文章"
        source = _text(meta.get("source") or entry.get("source"))
        return {
            "title": title,
            "title_en": title_en,
            "title_cn": title_cn,
            "source": source,
            "year": _year_from(source, entry.get("modified_at"), entry.get("created_at")),
            "category": _text(meta.get("category") or entry.get("category")),
        }

    @staticmethod
    def _article_route(entry: dict) -> str:
        identifier = _text(entry.get("id") or entry.get("article_uid"))
        return f"#/study/{url_quote(identifier, safe='')}" if identifier else "#/"

    @staticmethod
    def _article_body(data: dict, meta: dict) -> str:
        parts = [
            meta.get("title"),
            meta.get("source"),
            meta.get("category"),
        ]
        raw_meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        argument_map = raw_meta.get("argument_map")
        for item in _as_list(argument_map):
            if isinstance(item, dict):
                parts.extend([item.get("label"), item.get("text")])
        for paragraph in _as_list(data.get("paragraphs")):
            if not isinstance(paragraph, dict):
                continue
            parts.extend(
                [
                    paragraph.get("topic"),
                    paragraph.get("reading_note"),
                    paragraph.get("en"),
                    paragraph.get("cn"),
                ]
            )
            for exercise in _as_list(paragraph.get("exercises")):
                if isinstance(exercise, dict):
                    parts.extend(
                        [
                            exercise.get("prompt_en"),
                            exercise.get("prompt_cn"),
                            exercise.get("explanation"),
                            " ".join(str(option) for option in _as_list(exercise.get("options"))),
                        ]
                    )
        return _compact(" ".join(_text(part) for part in parts if _text(part)))

    def _article_documents(
        self,
        entry: dict,
        data: dict,
        *,
        status: str,
    ) -> list[dict]:
        uid = _text(entry.get("article_uid") or entry.get("id"))
        if not uid:
            return []
        meta = self._article_meta(entry, data)
        route = self._article_route(entry)
        content_hash = _text(entry.get("content_hash"))
        body = self._article_body(data, meta)
        documents = [
            self._row(
                doc_id=f"article:{uid}",
                origin=ARTICLE_ORIGIN,
                article_uid=uid,
                kind="article",
                title=meta["title"],
                target=meta["title"],
                body=body,
                target_id=_text(entry.get("id") or uid),
                source=meta["source"],
                year=meta["year"],
                reading_status=status,
                article_title=meta["title"],
                article_source=meta["source"],
                route=route,
                source_hash=_digest(
                    {
                        "content_hash": content_hash,
                        "title": meta["title"],
                        "source": meta["source"],
                        "status": status,
                    }
                ),
            )
        ]
        for paragraph_index, paragraph in enumerate(_as_list(data.get("paragraphs"))):
            if not isinstance(paragraph, dict):
                continue
            paragraph_number = int(paragraph.get("index") or paragraph_index + 1)
            topic = _text(paragraph.get("topic")) or f"第 {paragraph_number} 段"
            paragraph_body = _compact(
                " ".join(
                    _text(value)
                    for value in (
                        paragraph.get("topic"),
                        paragraph.get("reading_note"),
                        paragraph.get("en"),
                        paragraph.get("cn"),
                    )
                    if _text(value)
                )
            )
            for exercise in _as_list(paragraph.get("exercises")):
                if isinstance(exercise, dict):
                    paragraph_body = _compact(
                        paragraph_body
                        + " "
                        + " ".join(
                            _text(value)
                            for value in (
                                exercise.get("prompt_en"),
                                exercise.get("prompt_cn"),
                                exercise.get("explanation"),
                            )
                            if _text(value)
                        )
                    )
            documents.append(
                self._row(
                    doc_id=f"paragraph:{uid}:{paragraph_index}",
                    origin=ARTICLE_ORIGIN,
                    article_uid=uid,
                    kind="paragraph",
                    title=f"{meta['title']} · P{paragraph_number} · {topic}",
                    body=paragraph_body,
                    paragraph_index=paragraph_index,
                    target_id=str(paragraph_index),
                    source=meta["source"],
                    year=meta["year"],
                    reading_status=status,
                    article_title=meta["title"],
                    article_source=meta["source"],
                    route=route,
                    source_hash=_digest(
                        {
                            "content_hash": content_hash,
                            "paragraph_index": paragraph_index,
                            "paragraph": paragraph,
                            "status": status,
                        }
                    ),
                )
            )
            for item_index, item in enumerate(_as_list(paragraph.get("vocab"))):
                if not isinstance(item, dict) or not _text(item.get("term")):
                    continue
                term = _text(item.get("term"))
                documents.append(
                    self._row(
                        doc_id=f"article-vocab:{uid}:{paragraph_index}:{item_index}",
                        origin=ARTICLE_ORIGIN,
                        article_uid=uid,
                        kind="vocabulary",
                        title=f"{term} · {topic}",
                        target=term,
                        body=_compact(
                            " ".join(
                                _text(value)
                                for value in (
                                    item.get("meaning"),
                                    item.get("pos"),
                                    item.get("phonetic"),
                                    paragraph.get("en"),
                                )
                                if _text(value)
                            )
                        ),
                        paragraph_index=paragraph_index,
                        target_id=term,
                        source=meta["source"],
                        year=meta["year"],
                        reading_status=status,
                        article_title=meta["title"],
                        article_source=meta["source"],
                        route=route,
                        source_hash=_digest(
                            {
                                "content_hash": content_hash,
                                "paragraph_index": paragraph_index,
                                "vocab": item,
                                "status": status,
                            }
                        ),
                    )
                )
            grammar_items = list(_as_list(paragraph.get("grammar")))
            grammar_items.extend(_as_list(paragraph.get("short_sentences")))
            for item_index, item in enumerate(grammar_items):
                if not isinstance(item, dict):
                    continue
                pattern = _text(
                    item.get("point")
                    or item.get("pattern")
                    or item.get("sentence")
                )
                if not pattern:
                    continue
                documents.append(
                    self._row(
                        doc_id=f"article-pattern:{uid}:{paragraph_index}:{item_index}",
                        origin=ARTICLE_ORIGIN,
                        article_uid=uid,
                        kind="pattern",
                        title=pattern,
                        target=pattern,
                        body=_compact(
                            " ".join(
                                _text(item.get(field))
                                for field in ("quote", "meaning", "explanation")
                            )
                        ),
                        paragraph_index=paragraph_index,
                        target_id=pattern,
                        source=meta["source"],
                        year=meta["year"],
                        reading_status=status,
                        article_title=meta["title"],
                        article_source=meta["source"],
                        route=route,
                        source_hash=_digest(
                            {
                                "content_hash": content_hash,
                                "paragraph_index": paragraph_index,
                                "grammar": item,
                                "status": status,
                            }
                        ),
                    )
                )
        return documents

    @staticmethod
    def _upsert_documents(
        connection: sqlite3.Connection,
        documents: list[dict],
    ) -> int:
        changed = 0
        for document in documents:
            existing = connection.execute(
                "SELECT source_hash FROM search_documents WHERE doc_id = ?",
                (document["doc_id"],),
            ).fetchone()
            if existing and existing["source_hash"] == document["source_hash"]:
                continue
            connection.execute(
                "DELETE FROM search_fts WHERE doc_id = ?",
                (document["doc_id"],),
            )
            connection.execute(
                """
                INSERT INTO search_documents(
                    doc_id, origin, article_uid, kind, title, target,
                    annotation_text, body, paragraph_index, target_id,
                    source, year, reading_status, article_title,
                    article_source, route, source_hash, updated_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    origin=excluded.origin,
                    article_uid=excluded.article_uid,
                    kind=excluded.kind,
                    title=excluded.title,
                    target=excluded.target,
                    annotation_text=excluded.annotation_text,
                    body=excluded.body,
                    paragraph_index=excluded.paragraph_index,
                    target_id=excluded.target_id,
                    source=excluded.source,
                    year=excluded.year,
                    reading_status=excluded.reading_status,
                    article_title=excluded.article_title,
                    article_source=excluded.article_source,
                    route=excluded.route,
                    source_hash=excluded.source_hash,
                    updated_at=excluded.updated_at
                """,
                (
                    document["doc_id"],
                    document["origin"],
                    document["article_uid"],
                    document["kind"],
                    document["title"],
                    document["target"],
                    document["annotation_text"],
                    document["body"],
                    document["paragraph_index"],
                    document["target_id"],
                    document["source"],
                    document["year"],
                    document["reading_status"],
                    document["article_title"],
                    document["article_source"],
                    document["route"],
                    document["source_hash"],
                    _now(),
                ),
            )
            connection.execute(
                """
                INSERT INTO search_fts(
                    doc_id, title, target, annotation_text, body
                )
                VALUES(?, ?, ?, ?, ?)
                """,
                (
                    document["doc_id"],
                    document["title"],
                    document["target"],
                    document["annotation_text"],
                    document["body"],
                ),
            )
            changed += 1
        return changed

    @staticmethod
    def _delete_documents(
        connection: sqlite3.Connection,
        doc_ids: list[str],
    ) -> int:
        deleted = 0
        for doc_id in doc_ids:
            connection.execute("DELETE FROM search_fts WHERE doc_id = ?", (doc_id,))
            cursor = connection.execute(
                "DELETE FROM search_documents WHERE doc_id = ?",
                (doc_id,),
            )
            deleted += max(0, cursor.rowcount)
        return deleted

    def _state_documents(
        self,
        *,
        articles_by_uid: dict[str, dict],
        aliases: dict[str, str],
        progress_by_article: dict[str, dict],
        notebook_items: list[dict],
        patterns: list[dict],
        annotations: list[dict],
        dictionary_questions: list[dict],
        assessment_mistakes: list[dict],
        wrong_attempts: list[dict],
    ) -> list[dict]:
        articles_by_uid = {
            _text(key): value
            for key, value in articles_by_uid.items()
            if _text(key) and isinstance(value, dict)
        }

        def article_context(identifier: Any) -> tuple[str, dict, str, str, str, str]:
            raw = _text(identifier)
            uid = aliases.get(raw, raw)
            entry = articles_by_uid.get(uid, {})
            status = _reading_status(progress_by_article.get(uid))
            title = (
                _text(entry.get("title"))
                or " · ".join(
                    value
                    for value in (
                        _text(entry.get("title_en")),
                        _text(entry.get("title_cn")),
                    )
                    if value
                )
            )
            source = _text(entry.get("source"))
            year = _year_from(source, entry.get("modified_at"), entry.get("created_at"))
            return uid, entry, status, title, source if source else "", year

        documents: list[dict] = []
        for item_index, item in enumerate(notebook_items):
            if not isinstance(item, dict) or not _text(item.get("term")):
                continue
            term = _text(item.get("term"))
            contexts = _as_list(item.get("contexts"))
            first_context = contexts[0] if contexts and isinstance(contexts[0], dict) else {}
            uid, _entry, status, article_title, _source, year = article_context(
                first_context.get("article_id")
            )
            source = _text((_entry or {}).get("source"))
            note = _text(item.get("notes"))
            context_text = " ".join(
                _text(value)
                for context in contexts
                if isinstance(context, dict)
                for value in (
                    context.get("article_title"),
                    context.get("sentence"),
                    context.get("topic"),
                )
            )
            documents.append(
                self._row(
                    doc_id=f"vocabulary:notebook:{_text(item.get('lemma')) or term.casefold()}",
                    origin=STATE_ORIGIN,
                    article_uid=uid,
                    kind="vocabulary",
                    title=term,
                    target=term,
                    body=_compact(
                        " ".join(
                            _text(value)
                            for value in (
                                item.get("meaning"),
                                item.get("pos"),
                                item.get("phonetic"),
                                note,
                                item.get("custom_example"),
                                context_text,
                            )
                            if _text(value)
                        )
                    ),
                    target_id=term,
                    source=source,
                    year=year,
                    reading_status=status,
                    article_title=article_title,
                    article_source=source,
                    route="#/notebook",
                    source_hash=_digest(item),
                )
            )
        for item in patterns:
            if not isinstance(item, dict) or not _text(item.get("pattern")):
                continue
            pattern = _text(item.get("pattern"))
            uid, _entry, status, article_title, source, year = article_context(
                item.get("source_article_id")
            )
            documents.append(
                self._row(
                    doc_id=f"pattern:notebook:{_text(item.get('id')) or pattern.casefold()}",
                    origin=STATE_ORIGIN,
                    article_uid=uid,
                    kind="pattern",
                    title=pattern,
                    target=pattern,
                    body=_compact(
                        " ".join(
                            _text(value)
                            for value in (
                                item.get("source_sentence"),
                                item.get("usage"),
                                item.get("notes"),
                            )
                            if _text(value)
                        )
                    ),
                    target_id=_text(item.get("id")) or pattern,
                    source=source,
                    year=year,
                    reading_status=status,
                    article_title=article_title,
                    article_source=source,
                    route="#/patterns",
                    source_hash=_digest(item),
                )
            )
        for item in annotations:
            if not isinstance(item, dict) or not _text(item.get("annotation_id")):
                continue
            uid, _entry, status, article_title, source, year = article_context(
                item.get("article_uid")
            )
            quote = _text(item.get("quote"))
            note = _text(item.get("note"))
            documents.append(
                self._row(
                    doc_id=f"annotation:{item['annotation_id']}",
                    origin=STATE_ORIGIN,
                    article_uid=uid,
                    kind="annotation",
                    title=f"P{int(item.get('paragraph_index') or 0) + 1} · {quote}",
                    target=quote,
                    annotation_text=" ".join(
                        [quote, note, " ".join(_text(tag) for tag in _as_list(item.get("tags")))]
                    ),
                    body=note,
                    paragraph_index=int(item.get("paragraph_index") or 0),
                    target_id=_text(item.get("annotation_id")),
                    source=source,
                    year=year,
                    reading_status=status,
                    article_title=article_title,
                    article_source=source,
                    route=f"#/study/{url_quote(_text(_entry.get('id') or uid), safe='')}",
                    source_hash=_digest(item),
                )
            )
        for item in dictionary_questions:
            term = _text(item.get("prompt_en"))
            if not term:
                continue
            options = _as_list(item.get("options"))
            correct = next(
                (
                    option
                    for option in options
                    if isinstance(option, dict) and option.get("correct") is True
                ),
                {},
            )
            meaning = _text(correct.get("text") if isinstance(correct, dict) else "")
            documents.append(
                self._row(
                    doc_id=f"vocabulary:dictionary:{_text(item.get('id')) or term.casefold()}",
                    origin=STATE_ORIGIN,
                    article_uid="",
                    kind="vocabulary",
                    title=term,
                    target=term,
                    body=" ".join(
                        value
                        for value in (
                            meaning,
                            _text(item.get("explanation")),
                        )
                        if value
                    ),
                    target_id=term,
                    source="本地词典",
                    reading_status="all",
                    route="#/notebook",
                    source_hash=_digest(item),
                )
            )
        for item in assessment_mistakes:
            if not isinstance(item, dict):
                continue
            question = item.get("question") if isinstance(item.get("question"), dict) else {}
            question_id = _text(question.get("id"))
            uid, _entry, status, article_title, source, year = article_context(
                question.get("source_article_id")
            )
            prompt = _text(question.get("prompt_en") or question.get("prompt_cn"))
            if not prompt:
                continue
            documents.append(
                self._row(
                    doc_id=f"mistake:assessment:{question_id}",
                    origin=STATE_ORIGIN,
                    article_uid=uid,
                    kind="mistake",
                    title=prompt,
                    target=_text(question.get("target")) or prompt,
                    body=_compact(
                        " ".join(
                            [_text(question.get("explanation"))]
                            + [
                                _text(option.get("text") if isinstance(option, dict) else option)
                                for option in _as_list(question.get("options"))
                            ]
                        )
                    ),
                    target_id=question_id,
                    source=source,
                    year=year,
                    reading_status=status,
                    article_title=article_title,
                    article_source=source,
                    route="#/study/" + url_quote(_text(_entry.get("id") or uid), safe="")
                    if uid
                    else "#/assessment",
                    source_hash=_digest(item),
                )
            )
        for item in wrong_attempts:
            if not isinstance(item, dict):
                continue
            prompt = _text(item.get("prompt"))
            exercise_id = _text(item.get("exercise_id") or item.get("op_id"))
            if not prompt or not exercise_id:
                continue
            uid, _entry, status, article_title, source, year = article_context(
                item.get("article_uid")
            )
            documents.append(
                self._row(
                    doc_id=f"mistake:attempt:{uid}:{exercise_id}",
                    origin=STATE_ORIGIN,
                    article_uid=uid,
                    kind="mistake",
                    title=prompt,
                    target=prompt,
                    body=_text(item.get("exercise_type")),
                    target_id=exercise_id,
                    source=source,
                    year=year,
                    reading_status=status,
                    article_title=article_title,
                    article_source=source,
                    route=f"#/study/{url_quote(_text(_entry.get('id') or uid), safe='')}"
                    if uid
                    else "#/assessment",
                    source_hash=_digest(item),
                )
            )
        return documents

    def sync(
        self,
        articles: list[dict],
        article_loader: Callable[[dict], dict],
        *,
        progress: dict[str, dict] | None = None,
        notebook_items: list[dict] | None = None,
        patterns: list[dict] | None = None,
        annotations: list[dict] | None = None,
        assessment_mistakes: list[dict] | None = None,
        wrong_attempts: list[dict] | None = None,
        force: bool = False,
    ) -> dict:
        progress = progress if isinstance(progress, dict) else {}
        notebook_items = _as_list(notebook_items)
        patterns = _as_list(patterns)
        annotations = _as_list(annotations)
        assessment_mistakes = _as_list(assessment_mistakes)
        wrong_attempts = _as_list(wrong_attempts)
        article_rows = {
            _text(item.get("article_uid") or item.get("id")): item
            for item in articles
            if isinstance(item, dict)
            and _text(item.get("article_uid") or item.get("id"))
        }
        aliases: dict[str, str] = {}
        for uid, entry in article_rows.items():
            for alias in (
                uid,
                _text(entry.get("id")),
                _text(entry.get("relative_path")),
            ):
                if alias:
                    aliases[alias] = uid
        progress_by_article: dict[str, dict] = {}
        for key, value in progress.items():
            if not isinstance(value, dict):
                continue
            uid = aliases.get(_text(key), _text(value.get("article_uid")) or _text(key))
            if uid:
                progress_by_article[uid] = value

        with self._lock:
            try:
                with self._connect() as connection:
                    indexed_articles = {
                        row["article_uid"]: dict(row)
                        for row in connection.execute("SELECT * FROM search_articles")
                    }
                    existing_state_ids = {
                        row["doc_id"]
                        for row in connection.execute(
                            "SELECT doc_id FROM search_documents WHERE origin = ?",
                            (STATE_ORIGIN,),
                        )
                    }
                    parsed = 0
                    skipped = 0
                    changed_documents = 0
                    status_updates = 0
                    errors: list[dict] = []
                    new_article_documents: set[str] = set()
                    for uid, entry in article_rows.items():
                        version = _digest(
                            {
                                "content_hash": entry.get("content_hash"),
                                "file_mtime_ns": entry.get("file_mtime_ns"),
                                "file_size": entry.get("file_size"),
                            }
                        )
                        status = _reading_status(progress_by_article.get(uid))
                        previous = indexed_articles.get(uid)
                        content_changed = bool(
                            force
                            or not previous
                            or previous.get("article_version") != version
                        )
                        if not content_changed:
                            cursor = connection.execute(
                                """
                                UPDATE search_documents
                                SET reading_status = ?, updated_at = ?
                                WHERE origin = ? AND article_uid = ?
                                """,
                                (status, _now(), ARTICLE_ORIGIN, uid),
                            )
                            status_updates += max(0, cursor.rowcount)
                            skipped += 1
                            continue
                        try:
                            data = article_loader(entry)
                        except Exception as exc:
                            errors.append({"article_uid": uid, "error": str(exc)})
                            continue
                        documents = self._article_documents(
                            entry,
                            data,
                            status=status,
                        )
                        document_ids = {document["doc_id"] for document in documents}
                        new_article_documents.update(document_ids)
                        stale = [
                            row["doc_id"]
                            for row in connection.execute(
                                """
                                SELECT doc_id FROM search_documents
                                WHERE origin = ? AND article_uid = ?
                                """,
                                (ARTICLE_ORIGIN, uid),
                            )
                            if row["doc_id"] not in document_ids
                        ]
                        self._delete_documents(connection, stale)
                        changed_documents += self._upsert_documents(
                            connection,
                            documents,
                        )
                        connection.execute(
                            """
                            INSERT INTO search_articles(
                                article_uid, article_id, article_version, indexed_at
                            )
                            VALUES(?, ?, ?, ?)
                            ON CONFLICT(article_uid) DO UPDATE SET
                                article_id=excluded.article_id,
                                article_version=excluded.article_version,
                                indexed_at=excluded.indexed_at
                            """,
                            (uid, _text(entry.get("id")), version, _now()),
                        )
                        parsed += 1

                    removed_uids = set(indexed_articles) - set(article_rows)
                    for uid in removed_uids:
                        stale = [
                            row["doc_id"]
                            for row in connection.execute(
                                """
                                SELECT doc_id FROM search_documents
                                WHERE origin = ? AND article_uid = ?
                                """,
                                (ARTICLE_ORIGIN, uid),
                            )
                        ]
                        changed_documents += self._delete_documents(connection, stale)
                        connection.execute(
                            "DELETE FROM search_articles WHERE article_uid = ?",
                            (uid,),
                        )

                    state_documents = self._state_documents(
                        articles_by_uid=article_rows,
                        aliases=aliases,
                        progress_by_article=progress_by_article,
                        notebook_items=notebook_items,
                        patterns=patterns,
                        annotations=annotations,
                        dictionary_questions=self._dictionary_questions(),
                        assessment_mistakes=assessment_mistakes,
                        wrong_attempts=wrong_attempts,
                    )
                    state_ids = {document["doc_id"] for document in state_documents}
                    self._delete_documents(
                        connection,
                        sorted(existing_state_ids - state_ids),
                    )
                    changed_documents += self._upsert_documents(
                        connection,
                        state_documents,
                    )
                    connection.commit()
                    count = connection.execute(
                        "SELECT COUNT(*) FROM search_documents"
                    ).fetchone()[0]
            except sqlite3.DatabaseError as exc:
                raise SearchIndexError("全文检索索引更新失败。") from exc
        return {
            "documents": int(count),
            "articles_parsed": parsed,
            "articles_skipped": skipped,
            "documents_changed": changed_documents,
            "status_rows_updated": status_updates,
            "removed_articles": len(removed_uids),
            "errors": errors,
            "updated_at": _now(),
        }

    @staticmethod
    def _match_rank(row: dict, tokens: list[str]) -> int:
        fields = [
            _text(row.get("title")).casefold(),
            _text(row.get("target")).casefold(),
            _text(row.get("annotation_text")).casefold(),
            _text(row.get("body")).casefold(),
        ]
        for rank, field in zip((4, 3, 2, 1), fields):
            if any(token and token in field for token in tokens):
                return rank
        return 1

    @staticmethod
    def _snippet(row: dict, query: str, maximum: int = 220) -> str:
        candidates = [
            _text(row.get("annotation_text")),
            _text(row.get("body")),
            _text(row.get("title")),
        ]
        text = next((value for value in candidates if value), "")
        if not text:
            return ""
        lower = text.casefold()
        indexes = [
            lower.find(token.casefold())
            for token in _query_tokens(query)
            if lower.find(token.casefold()) >= 0
        ]
        center = min(indexes) if indexes else 0
        start = max(0, center - maximum // 3)
        end = min(len(text), start + maximum)
        snippet = text[start:end].strip()
        if start:
            snippet = "…" + snippet
        if end < len(text):
            snippet += "…"
        return snippet

    def search(
        self,
        query: str,
        *,
        content_type: str = "all",
        source: str = "",
        year: str = "",
        reading_status: str = "",
        limit: int = 20,
    ) -> dict:
        query = _compact(query)[:200]
        content_type = content_type if content_type in {"all", *SEARCH_GROUPS} else "all"
        limit = max(1, min(50, int(limit or 20)))
        groups = {key: [] for key in SEARCH_GROUPS.values()}
        if not query:
            return {
                "query": "",
                "type": content_type,
                "filters": {
                    "source": source,
                    "year": year,
                    "reading_status": reading_status,
                },
                "groups": groups,
                "results": [],
                "total": 0,
                "limit": limit,
                "facets": self.facets(),
                "empty_recovery": {
                    "clear_filters": True,
                    "rebuild_index": True,
                },
                "index": self.health(),
            }
        tokens = [token.casefold() for token in _query_tokens(query)]
        fts = _fts_query(query)
        rows: list[dict] = []
        with self._lock:
            try:
                with self._connect() as connection:
                    if fts:
                        rows = [
                            dict(row)
                            for row in connection.execute(
                                """
                                SELECT d.*,
                                       bm25(search_fts, 0.0, 8.0, 5.0, 4.0, 1.0)
                                           AS bm25_score
                                FROM search_fts
                                JOIN search_documents AS d
                                  ON d.doc_id = search_fts.doc_id
                                WHERE search_fts MATCH ?
                                LIMIT ?
                                """,
                                (fts, max(200, limit * 20)),
                            )
                        ]
                    if not rows:
                        like = f"%{query}%"
                        rows = [
                            dict(row)
                            for row in connection.execute(
                                """
                                SELECT *, 100.0 AS bm25_score
                                FROM search_documents
                                WHERE title LIKE ?
                                   OR target LIKE ?
                                   OR annotation_text LIKE ?
                                   OR body LIKE ?
                                LIMIT ?
                                """,
                                (like, like, like, like, max(200, limit * 20)),
                            )
                        ]
                    facets = self._facets_conn(connection)
            except sqlite3.DatabaseError as exc:
                raise SearchIndexError("全文检索查询失败。") from exc

        needle = query.casefold()
        source_filter = source.casefold()
        year_filter = _text(year)
        status_filter = _text(reading_status)
        cleaned: list[dict] = []
        for row in rows:
            kind = _text(row.get("kind"))
            if content_type != "all" and kind != content_type:
                continue
            if source_filter and source_filter not in _text(row.get("source")).casefold():
                continue
            if year_filter and year_filter != _text(row.get("year")):
                continue
            if status_filter and status_filter != _text(row.get("reading_status")):
                continue
            searchable = " ".join(
                _text(row.get(field)).casefold()
                for field in ("title", "target", "annotation_text", "body")
            )
            if needle not in searchable and not any(
                token in searchable for token in tokens
            ):
                continue
            row["match_rank"] = self._match_rank(row, tokens)
            row["bm25_score"] = float(row.get("bm25_score") or 0)
            cleaned.append(row)
        cleaned.sort(
            key=lambda row: (
                -int(row.get("match_rank") or 1),
                0 if row.get("origin") == STATE_ORIGIN else 1,
                float(row.get("bm25_score") or 0),
                0 if row.get("kind") == "article" else 1,
                _text(row.get("doc_id")),
            )
        )
        selected: list[dict] = []
        snippets_per_article: dict[str, int] = {}
        for row in cleaned:
            uid = _text(row.get("article_uid"))
            if uid and row.get("kind") == "paragraph":
                if snippets_per_article.get(uid, 0) >= 3:
                    continue
                snippets_per_article[uid] = snippets_per_article.get(uid, 0) + 1
            selected.append(row)
            if len(selected) >= limit:
                break
        results = [
            {
                "id": row["doc_id"],
                "kind": row["kind"],
                "kind_label": KIND_LABELS.get(row["kind"], row["kind"]),
                "title": row["title"],
                "snippet": self._snippet(row, query),
                "article_uid": row["article_uid"],
                "article_title": row["article_title"],
                "source": row["source"],
                "year": row["year"],
                "reading_status": row["reading_status"],
                "paragraph_index": int(row["paragraph_index"] or 0),
                "target_id": row["target_id"],
                "route": row["route"],
                "match_rank": int(row["match_rank"]),
            }
            for row in selected
        ]
        for result in results:
            groups[SEARCH_GROUPS[result["kind"]]].append(result)
        return {
            "query": query,
            "type": content_type,
            "filters": {
                "source": source,
                "year": year,
                "reading_status": reading_status,
            },
            "groups": groups,
            "results": results,
            "total": len(results),
            "limit": limit,
            "facets": facets,
            "empty_recovery": {
                "clear_filters": True,
                "rebuild_index": True,
            }
            if not results
            else {},
            "index": self.health(),
        }

    def _facets_conn(self, connection: sqlite3.Connection) -> dict:
        sources = [
            row[0]
            for row in connection.execute(
                """
                SELECT source FROM search_documents
                WHERE source <> ''
                GROUP BY source ORDER BY COUNT(*) DESC, source
                LIMIT 50
                """
            )
        ]
        years = [
            row[0]
            for row in connection.execute(
                """
                SELECT year FROM search_documents
                WHERE year <> ''
                GROUP BY year ORDER BY year DESC
                LIMIT 30
                """
            )
        ]
        statuses = [
            row[0]
            for row in connection.execute(
                """
                SELECT reading_status FROM search_documents
                WHERE reading_status <> 'all'
                GROUP BY reading_status
                ORDER BY reading_status
                """
            )
        ]
        return {
            "sources": sources,
            "years": years,
            "reading_statuses": statuses,
        }

    def facets(self) -> dict:
        with self._lock:
            try:
                with self._connect() as connection:
                    return self._facets_conn(connection)
            except sqlite3.DatabaseError as exc:
                raise SearchIndexError("无法读取搜索筛选项。") from exc

    def suggest(self, query: str, *, limit: int = 8) -> dict:
        prefix = _compact(query)[:80]
        suggestions: list[dict] = []
        if prefix:
            with self._lock:
                try:
                    with self._connect() as connection:
                        rows = connection.execute(
                            """
                            SELECT
                                CASE WHEN target <> '' THEN target ELSE title END
                                    AS suggestion,
                                kind,
                                COUNT(*) AS occurrences
                            FROM search_documents
                            WHERE (
                                target <> '' AND target LIKE ?
                            ) OR (
                                target = '' AND title LIKE ?
                            )
                            GROUP BY LOWER(suggestion), kind
                            ORDER BY
                                CASE WHEN LOWER(suggestion) = LOWER(?) THEN 0 ELSE 1 END,
                                occurrences DESC,
                                LENGTH(suggestion),
                                suggestion
                            LIMIT ?
                            """,
                            (f"{prefix}%", f"{prefix}%", prefix, max(1, min(20, limit))),
                        ).fetchall()
                except sqlite3.DatabaseError as exc:
                    raise SearchIndexError("无法生成搜索建议。") from exc
            seen: set[str] = set()
            for row in rows:
                text = _text(row["suggestion"])
                key = text.casefold()
                if not text or key in seen:
                    continue
                seen.add(key)
                suggestions.append(
                    {
                        "text": text,
                        "kind": row["kind"],
                        "kind_label": KIND_LABELS.get(row["kind"], row["kind"]),
                        "count": int(row["occurrences"] or 0),
                    }
                )
        return {
            "query": prefix,
            "suggestions": suggestions[: max(1, min(20, limit))],
            "index": self.health(),
        }

    def clear(self) -> dict:
        with self._lock:
            try:
                with self._connect() as connection:
                    connection.execute("DELETE FROM search_fts")
                    connection.execute("DELETE FROM search_documents")
                    connection.execute("DELETE FROM search_articles")
                    connection.commit()
            except sqlite3.DatabaseError as exc:
                raise SearchIndexError("无法清空全文检索索引。") from exc
        return self.health()

    def health(self) -> dict:
        with self._lock:
            try:
                with self._connect() as connection:
                    count = int(
                        connection.execute(
                            "SELECT COUNT(*) FROM search_documents"
                        ).fetchone()[0]
                    )
                    check = connection.execute("PRAGMA quick_check").fetchone()
                return {
                    "ok": bool(check and check[0] == "ok"),
                    "path": str(self.path),
                    "documents": count,
                    "fts5": True,
                }
            except sqlite3.DatabaseError:
                return {
                    "ok": False,
                    "path": str(self.path),
                    "documents": 0,
                    "fts5": False,
                }
