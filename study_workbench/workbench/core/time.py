"""Shared date and timezone parsing for learner-facing services."""

from __future__ import annotations

from datetime import date
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def safe_date(value: Any, error_cls: type[Exception], message: str, default: str) -> str:
    text = str(value or "").strip()
    if not text:
        return default
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise error_cls(message, 400) from exc
    return parsed.isoformat()


def timezone_name(value: Any, error_cls: type[Exception], message: str) -> str:
    name = str(value or "UTC").strip()[:80] or "UTC"
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise error_cls(message, 400) from exc
    return name
