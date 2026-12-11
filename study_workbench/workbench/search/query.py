"""FTS5 query parsing, sync orchestration, and search ranking."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from workbench.core.common import list_value as _as_list, strict_text_value as _text, utc_now as _now
from workbench.search.documents import (
    ARTICLE_ORIGIN,
    STATE_ORIGIN,
    _reading_status,
    _year_from,
)
from workbench.search.errors import SearchIndexError
from workbench.search.schema import _compact, _digest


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





class _QueryMixin:
    def sync(
        self,
        articles: list[dict],
        article_loader: Callable[[dict], dict],
        *,
        progress: dict[str, dict] | None = None,
        notebook_items: list[dict] | None = None,
        patterns: list[dict] | None = None,
        annotations: list[dict] | None = None,
        wrong_attempts: list[dict] | None = None,
        force: bool = False,
    ) -> dict:
        progress = progress if isinstance(progress, dict) else {}
        notebook_items = _as_list(notebook_items)
        patterns = _as_list(patterns)
        annotations = _as_list(annotations)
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
                with self._database() as connection:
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
                with self._database() as connection:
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



