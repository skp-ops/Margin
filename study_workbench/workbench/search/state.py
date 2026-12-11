"""State-side search documents: notebook, annotations, and wrong attempts."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote as url_quote

from workbench.core.common import list_value as _as_list, strict_text_value as _text, utc_now as _now
from workbench.search.documents import (
    ARTICLE_ORIGIN,
    STATE_ORIGIN,
    _reading_status,
    _year_from,
)
from workbench.search.errors import SearchIndexError
from workbench.search.schema import _compact, _digest


class _StateDocumentsMixin:
    def _state_documents(
        self,
        *,
        articles_by_uid: dict[str, dict],
        aliases: dict[str, str],
        progress_by_article: dict[str, dict],
        notebook_items: list[dict],
        patterns: list[dict],
        annotations: list[dict],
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
                    else "#/stats",
                    source_hash=_digest(item),
                )
            )
        return documents





