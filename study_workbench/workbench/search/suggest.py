"""Facets, suggestions, and index housekeeping."""

from __future__ import annotations

import sqlite3
from typing import Any

from workbench.core.common import strict_text_value as _text
from workbench.search.errors import SearchIndexError
from workbench.search.query import KIND_LABELS
from workbench.search.schema import _compact


class _SuggestMixin:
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
                with self._database() as connection:
                    return self._facets_conn(connection)
            except sqlite3.DatabaseError as exc:
                raise SearchIndexError("无法读取搜索筛选项。") from exc



    def suggest(self, query: str, *, limit: int = 8) -> dict:
        prefix = _compact(query)[:80]
        suggestions: list[dict] = []
        if prefix:
            with self._lock:
                try:
                    with self._database() as connection:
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
                with self._database() as connection:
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
                with self._database() as connection:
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


