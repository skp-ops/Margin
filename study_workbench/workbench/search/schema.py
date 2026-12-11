"""SQLite FTS5 schema, connection, and initialization."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from workbench.core.common import strict_text_value as _text, utc_stamp as _stamp
from workbench.search.errors import SearchIndexError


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





class _SchemaMixin:
    def __init__(self, data_root: Path):
        self.data_root = Path(data_root)
        self.path = self.data_root / "index" / "search.db"
        self._lock = threading.RLock()
        self._ensure_database()



    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA foreign_keys=ON")
        except Exception:
            # A failed pragma must not leave an open handle behind: Windows
            # then refuses to rename the corrupt database during a rebuild.
            connection.close()
            raise
        return connection



    @contextmanager
    def _database(self):
        """Yield a connection that commits on success and is always closed.

        ``with connection`` only manages the transaction; without an explicit
        close the handle stays open until garbage collection, which blocks
        renames and deletes of the database file on Windows.
        """
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()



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
            # Close the probe connection before any rename: an open SQLite
            # handle makes ``os.replace`` fail with WinError 32 on Windows.
            with self._database() as connection:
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
            with self._database() as connection:
                self._create_schema(connection)
        except sqlite3.DatabaseError as exc:
            raise SearchIndexError("无法初始化全文检索索引。") from exc



