"""Document extraction from articles, notebook, and attempt state."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any
from urllib.parse import quote as url_quote

from workbench.core.common import list_value as _as_list, strict_text_value as _text, utc_now as _now
from workbench.search.errors import SearchIndexError
from workbench.search.schema import _compact, _digest


ARTICLE_ORIGIN = "article"
STATE_ORIGIN = "state"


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









class _DocumentsMixin:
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



