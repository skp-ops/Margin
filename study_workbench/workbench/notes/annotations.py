"""Paragraph-anchored close-reading annotations.

Annotations live outside article JSON. Each record carries a paragraph index,
source text kind, quote and range offsets. On every read, active annotations are
checked against the current paragraph; a moved quote is relocalized and a
missing quote remains visible with ``anchor_status="needs_relocation"``.
"""

from __future__ import annotations

import copy
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from workbench.core.common import text_value as _text, utc_now as _now
from workbench.core.persistence import atomic_write_json, recover_json_file


ANNOTATION_COLORS = {
    "argument": "论点",
    "evidence": "证据",
    "turn": "转折",
    "question": "疑问",
}
TEXT_KINDS = {"en", "cn"}
MAX_QUOTE_LENGTH = 4_000
MAX_NOTE_LENGTH = 10_000
MAX_TAGS = 20
MAX_TAG_LENGTH = 40


class AnnotationError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _paragraphs(article: dict) -> list[dict]:
    value = article.get("paragraphs") if isinstance(article, dict) else None
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _paragraph_text(article: dict, index: Any, text_kind: Any = "en") -> str | None:
    try:
        paragraph_index = int(index)
    except (TypeError, ValueError):
        return None
    rows = _paragraphs(article)
    if paragraph_index < 0 or paragraph_index >= len(rows):
        return None
    kind = _text(text_kind) or "en"
    if kind not in TEXT_KINDS:
        return None
    return str(rows[paragraph_index].get(kind) or "")


def _collapse_with_offsets(value: str) -> tuple[str, list[int]]:
    """Collapse whitespace while mapping normalized characters to source indexes."""

    output: list[str] = []
    offsets: list[int] = []
    in_space = False
    for index, char in enumerate(value):
        if char.isspace():
            if output and not in_space:
                output.append(" ")
                offsets.append(index)
            in_space = True
            continue
        output.append(char)
        offsets.append(index)
        in_space = False
    while output and output[0] == " ":
        output.pop(0)
        offsets.pop(0)
    while output and output[-1] == " ":
        output.pop()
        offsets.pop()
    return "".join(output), offsets


def _all_matches(haystack: str, needle: str) -> list[int]:
    if not needle:
        return []
    starts: list[int] = []
    cursor = 0
    while True:
        found = haystack.find(needle, cursor)
        if found < 0:
            return starts
        starts.append(found)
        cursor = found + max(1, len(needle))


def _nearby(found: list[int], preferred: int) -> int:
    return min(found, key=lambda value: (abs(value - preferred), value))


def resolve_anchor(
    text: str,
    quote: str,
    preferred_start: Any = 0,
    preferred_end: Any = 0,
) -> tuple[int, int, str] | None:
    """Resolve a quote into current source offsets.

    Exact offsets win when they still point at the quote. Otherwise the quote is
    searched in raw text first, then in whitespace-normalized text. The nearest
    occurrence to the old range is selected for repeated expressions.
    """

    if not text or not quote:
        return None
    try:
        start = max(0, int(preferred_start))
    except (TypeError, ValueError):
        start = 0
    try:
        end = max(start, int(preferred_end))
    except (TypeError, ValueError):
        end = start
    if end > start and text[start:end] == quote:
        return start, end, "active"

    exact = _all_matches(text, quote)
    if exact:
        found = _nearby(exact, start)
        status = "active" if found == start and found + len(quote) == end else "relocated"
        return found, found + len(quote), status

    normalized_text, text_offsets = _collapse_with_offsets(text)
    normalized_quote, _quote_offsets = _collapse_with_offsets(quote)
    if not normalized_quote:
        return None
    normalized_matches = _all_matches(normalized_text, normalized_quote)
    if not normalized_matches:
        return None
    normalized_index = _nearby(normalized_matches, start)
    source_start = text_offsets[normalized_index]
    source_end = text_offsets[normalized_index + len(normalized_quote) - 1] + 1
    status = "active" if source_start == start and source_end == end else "relocated"
    return source_start, source_end, status


def _clean_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        values = re.split(r"[,，]", value)
    elif isinstance(value, list):
        values = value
    else:
        return []
    tags: list[str] = []
    seen: set[str] = set()
    for item in values:
        tag = re.sub(r"\s+", " ", _text(item))[:MAX_TAG_LENGTH]
        key = tag.casefold()
        if not tag or key in seen:
            continue
        seen.add(key)
        tags.append(tag)
        if len(tags) >= MAX_TAGS:
            break
    return tags


class AnnotationManager:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "annotations.json"
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {"version": 1, "annotations": {}}
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            {"version": 1, "annotations": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("annotations"), dict),
        )
        annotations = stored.get("annotations") if isinstance(stored, dict) else {}
        self._data = {
            "version": int((stored or {}).get("version") or 1),
            "annotations": {
                str(key): copy.deepcopy(value)
                for key, value in (annotations or {}).items()
                if isinstance(value, dict)
            },
        }

    def _persist(self) -> None:
        atomic_write_json(self.path, self._data)

    def _get(self, annotation_id: Any) -> dict:
        key = _text(annotation_id)
        row = self._data["annotations"].get(key)
        if not row:
            raise AnnotationError("没有找到这条批注。", 404)
        return row

    def get(self, annotation_id: Any) -> dict:
        with self._lock:
            return self._with_label(copy.deepcopy(self._get(annotation_id)))

    def all(self) -> list[dict]:
        with self._lock:
            return sorted(
                (
                    self._with_label(item)
                    for item in self._data["annotations"].values()
                ),
                key=lambda row: (
                    _text(row.get("article_uid")),
                    int(row.get("paragraph_index") or 0),
                    int(row.get("start_offset") or 0),
                ),
            )

    @staticmethod
    def _require_color(value: Any) -> str:
        color = _text(value) or "argument"
        if color not in ANNOTATION_COLORS:
            raise AnnotationError("批注颜色无效。", 422)
        return color

    @staticmethod
    def _require_text_kind(value: Any) -> str:
        kind = _text(value) or "en"
        if kind not in TEXT_KINDS:
            raise AnnotationError("批注文本类型无效。", 422)
        return kind

    @staticmethod
    def _with_label(row: dict) -> dict:
        item = copy.deepcopy(row)
        item["color_label"] = ANNOTATION_COLORS.get(
            str(item.get("color") or ""),
            "批注",
        )
        return item

    def _anchor(self, row: dict, article: dict | None) -> dict:
        if not isinstance(article, dict):
            return row
        text = _paragraph_text(
            article,
            row.get("paragraph_index"),
            row.get("text_kind"),
        )
        if text is None:
            row["anchor_status"] = "needs_relocation"
            row.pop("resolved_start_offset", None)
            row.pop("resolved_end_offset", None)
            return row
        resolved = resolve_anchor(
            text,
            str(row.get("quote") or ""),
            row.get("start_offset"),
            row.get("end_offset"),
        )
        if not resolved:
            row["anchor_status"] = "needs_relocation"
            row.pop("resolved_start_offset", None)
            row.pop("resolved_end_offset", None)
            return row
        start, end, status = resolved
        row["start_offset"] = start
        row["end_offset"] = end
        row["anchor_status"] = status
        row["resolved_start_offset"] = start
        row["resolved_end_offset"] = end
        return row

    def create(self, payload: dict, article: dict) -> dict:
        article_uid = _text(payload.get("article_uid"))
        if not article_uid:
            raise AnnotationError("缺少 article_uid。", 400)
        try:
            paragraph_index = int(payload.get("paragraph_index"))
        except (TypeError, ValueError) as exc:
            raise AnnotationError("paragraph_index 必须是整数。", 422) from exc
        if paragraph_index < 0 or paragraph_index >= len(_paragraphs(article)):
            raise AnnotationError("批注段落不存在。", 422)
        quote = _text(payload.get("quote"))
        if not quote:
            raise AnnotationError("请选择要批注的原文。", 422)
        if len(quote) > MAX_QUOTE_LENGTH:
            raise AnnotationError("选中的原文过长，请缩小批注范围。", 422)
        note = _text(payload.get("note"))
        if len(note) > MAX_NOTE_LENGTH:
            raise AnnotationError("批注内容过长。", 422)
        color = self._require_color(payload.get("color"))
        text_kind = self._require_text_kind(payload.get("text_kind"))
        text = _paragraph_text(article, paragraph_index, text_kind)
        resolved = resolve_anchor(
            text or "",
            quote,
            payload.get("start_offset", 0),
            payload.get("end_offset", 0),
        )
        if not resolved:
            raise AnnotationError(
                "所选原文已发生变化，无法建立可靠批注，请重新选择。",
                409,
            )
        start, end, _status = resolved
        annotation_id = f"ann_{uuid.uuid4().hex[:24]}"
        now = _now()
        row = {
            "annotation_id": annotation_id,
            "article_uid": article_uid,
            "paragraph_index": paragraph_index,
            "text_kind": text_kind,
            "quote": quote,
            "start_offset": start,
            "end_offset": end,
            "color": color,
            "color_label": ANNOTATION_COLORS[color],
            "note": note,
            "tags": _clean_tags(payload.get("tags")),
            "anchor_status": "active",
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            overlapping = next(
                (
                    item
                    for item in self._data["annotations"].values()
                    if item.get("article_uid") == article_uid
                    and item.get("paragraph_index") == paragraph_index
                    and item.get("text_kind") == text_kind
                    and max(
                        int(item.get("start_offset") or 0),
                        start,
                    )
                    < min(
                        int(item.get("end_offset") or 0),
                        end,
                    )
                ),
                None,
            )
            if overlapping:
                raise AnnotationError(
                    "这段文字已有批注，请直接编辑现有批注。",
                    409,
                )
            if len(
                [
                    item
                    for item in self._data["annotations"].values()
                    if item.get("article_uid") == article_uid
                    and item.get("paragraph_index") == paragraph_index
                ]
            ) >= 2_000:
                raise AnnotationError("本段批注数量已达到上限。", 422)
            self._data["annotations"][annotation_id] = row
            self._persist()
        return self._with_label(row)

    def list_for_article(self, article_uid: Any, article: dict | None = None) -> list[dict]:
        key = _text(article_uid)
        if not key:
            raise AnnotationError("缺少 article_uid。", 400)
        changed = False
        with self._lock:
            rows = [
                copy.deepcopy(item)
                for item in self._data["annotations"].values()
                if item.get("article_uid") == key
            ]
            anchored = []
            for row in rows:
                before = (
                    row.get("start_offset"),
                    row.get("end_offset"),
                    row.get("anchor_status"),
                )
                linked = self._anchor(row, article)
                after = (
                    linked.get("start_offset"),
                    linked.get("end_offset"),
                    linked.get("anchor_status"),
                )
                if before != after:
                    self._data["annotations"][str(linked["annotation_id"])] = copy.deepcopy(
                        linked
                    )
                    changed = True
                anchored.append(self._with_label(linked))
            if changed:
                self._persist()
        return sorted(
            anchored,
            key=lambda item: (
                int(item.get("paragraph_index") or 0),
                int(item.get("start_offset") or 0),
                str(item.get("created_at") or ""),
            ),
        )

    def update(
        self,
        annotation_id: Any,
        payload: dict,
        article: dict | None = None,
    ) -> dict:
        with self._lock:
            current = copy.deepcopy(self._get(annotation_id))
            if {"paragraph_index", "text_kind", "quote", "start_offset", "end_offset"} & set(
                payload
            ):
                try:
                    paragraph_index = int(
                        payload.get("paragraph_index", current.get("paragraph_index"))
                    )
                except (TypeError, ValueError) as exc:
                    raise AnnotationError("paragraph_index 必须是整数。", 422) from exc
                current["paragraph_index"] = paragraph_index
                current["text_kind"] = self._require_text_kind(
                    payload.get("text_kind", current.get("text_kind"))
                )
                current["quote"] = _text(payload.get("quote", current.get("quote")))
                if not current["quote"] or len(current["quote"]) > MAX_QUOTE_LENGTH:
                    raise AnnotationError("批注引文为空或过长。", 422)
                current["start_offset"] = payload.get(
                    "start_offset",
                    current.get("start_offset"),
                )
                current["end_offset"] = payload.get(
                    "end_offset",
                    current.get("end_offset"),
                )
                if article is not None:
                    anchored = self._anchor(current, article)
                    if anchored.get("anchor_status") == "needs_relocation":
                        raise AnnotationError("修改后的引文在当前原文中找不到。", 409)
                    anchored["anchor_status"] = "active"
                    current = anchored
                    overlapping = next(
                        (
                            item
                            for key, item in self._data["annotations"].items()
                            if key != str(current["annotation_id"])
                            and item.get("article_uid") == current.get("article_uid")
                            and item.get("paragraph_index") == current.get("paragraph_index")
                            and item.get("text_kind") == current.get("text_kind")
                            and max(
                                int(item.get("start_offset") or 0),
                                int(current.get("start_offset") or 0),
                            )
                            < min(
                                int(item.get("end_offset") or 0),
                                int(current.get("end_offset") or 0),
                            )
                        ),
                        None,
                    )
                    if overlapping:
                        raise AnnotationError(
                            "这段文字已有批注，请直接编辑现有批注。",
                            409,
                        )
            if "color" in payload:
                current["color"] = self._require_color(payload.get("color"))
                current["color_label"] = ANNOTATION_COLORS[current["color"]]
            if "note" in payload:
                note = _text(payload.get("note"))
                if len(note) > MAX_NOTE_LENGTH:
                    raise AnnotationError("批注内容过长。", 422)
                current["note"] = note
            if "tags" in payload:
                current["tags"] = _clean_tags(payload.get("tags"))
            current["updated_at"] = _now()
            if article is not None and "anchor_status" not in current:
                current = self._anchor(current, article)
            self._data["annotations"][str(current["annotation_id"])] = current
            self._persist()
            return self._with_label(current)

    def delete(self, annotation_id: Any) -> dict:
        with self._lock:
            row = self._get(annotation_id)
            key = str(row["annotation_id"])
            del self._data["annotations"][key]
            self._persist()
        return {"deleted": True, "annotation_id": key}

    def export_markdown(self, article_uid: Any, article: dict) -> str:
        rows = self.list_for_article(article_uid, article)
        meta = article.get("meta") if isinstance(article.get("meta"), dict) else {}
        title = _text(meta.get("title_en") or meta.get("title_cn")) or "精读文章"
        source = _text(meta.get("source"))
        lines = [f"# 批注：{title}", ""]
        if source:
            lines.extend([f"来源：{source}", ""])
        if not rows:
            lines.extend(["暂无批注。", ""])
            return "\n".join(lines)
        for row in rows:
            paragraph = int(row.get("paragraph_index") or 0) + 1
            label = row.get("color_label") or ANNOTATION_COLORS.get(
                str(row.get("color") or ""),
                "批注",
            )
            lines.extend(
                [
                    f"## P{paragraph} · {label}",
                    "",
                    f"> {str(row.get('quote') or '').replace(chr(10), ' ')}",
                    "",
                ]
            )
            note = _text(row.get("note"))
            lines.extend([note or "（仅高亮，无笔记）", ""])
            if row.get("anchor_status") == "needs_relocation":
                lines.extend(["锚点状态：待重新定位（原文中暂未找到此引文）", ""])
            tags = row.get("tags") if isinstance(row.get("tags"), list) else []
            if tags:
                lines.extend(
                    [
                        "标签：" + " ".join(f"`{tag}`" for tag in tags),
                        "",
                    ]
                )
        return "\n".join(lines).rstrip() + "\n"
