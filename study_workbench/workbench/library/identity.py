"""Article identity: stable UIDs and the on-disk identity registry."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from workbench.core.common import strict_text_value as eprint
from workbench.core.persistence import atomic_write_json, recover_json_file
from workbench.library.text import _now_iso


def _new_article_uid() -> str:
    return "art_" + uuid.uuid4().hex[:24]




def _normalized_fingerprint_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", eprint(value))
    return re.sub(r"\s+", " ", text).strip().casefold()




def legacy_study_storage_key(data: dict) -> str:
    """Reproduce the renderer's historical title-based localStorage key."""
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    title = str(meta.get("title_en") or "article")
    return "periodical_study_v2_" + re.sub(r"[^a-zA-Z0-9]+", "_", title)[:56]




def stable_study_storage_key(article_uid: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", str(article_uid or "article"))[:80]
    return f"periodical_study_v2_{safe}"






class _IdentityMixin:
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



