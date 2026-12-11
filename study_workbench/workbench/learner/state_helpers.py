"""Validation helpers and the error type for the learning-state store."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_:-]{0,63}$")
_TERM_WHITESPACE_RE = re.compile(r"\s+")


class LearningStateError(Exception):
    """A user-facing validation or persistence error with an HTTP status."""

    def __init__(
        self,
        message: str,
        status: int = 400,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.details = details or {}


def _now_utc() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )




def _clean_identifier(value: Any, label: str, *, max_length: int = 160) -> str:
    text = str(value or "").strip()
    if not text:
        raise LearningStateError(f"缺少{label}。", 400)
    if len(text) > max_length or not _IDENTIFIER_RE.fullmatch(text):
        raise LearningStateError(
            f"{label}只能包含字母、数字、点、冒号、下划线和连字符，最多 {max_length} 个字符。",
            400,
        )
    return text




def _clean_text(value: Any, *, limit: int = 2000) -> str:
    return _TERM_WHITESPACE_RE.sub(" ", str(value or "")).strip()[:limit]




def _clean_exercise_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise LearningStateError("缺少 exercise_id。", 400)
    if len(text) > 256 or any(ord(char) < 32 for char in text):
        raise LearningStateError(
            "exercise_id 最多 256 个字符，且不能包含控制字符。",
            400,
        )
    return text




def _normalize_term(value: Any) -> str:
    return _clean_text(value, limit=240).casefold()




def _normalize_timestamp(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return _now_utc()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LearningStateError("时间必须是有效的 ISO 8601 时间。", 400) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (
        parsed.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )




def _normalize_timezone(value: Any) -> str:
    name = str(value or "UTC").strip()[:80]
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise LearningStateError("timezone 必须是有效的 IANA 时区名称。", 400) from exc
    return name




def _local_date(occurred_at: str, timezone_name: Any) -> str:
    name = _normalize_timezone(timezone_name)
    moment = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
    return moment.astimezone(ZoneInfo(name)).date().isoformat()




def _valid_local_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise LearningStateError("local_date 必须是 YYYY-MM-DD。", 400) from exc
    return text if len(text) == 10 else ""




def _number(
    value: Any,
    *,
    minimum: float = 0,
    maximum: float | None = None,
    integer: bool = False,
) -> int | float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise LearningStateError("学习进度字段必须是数字。", 400) from exc
    parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return int(parsed) if integer else round(parsed, 2)




