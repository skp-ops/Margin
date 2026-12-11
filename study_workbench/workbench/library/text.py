"""Small text and structure helpers shared inside the library package."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from workbench.core.common import list_value as _as_list, strict_text_value as eprint


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", text or ""))




def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default




def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return number




def _slugify(value: str, fallback: str = "study") -> str:
    value = value.replace("’", "'").replace("—", "-").replace("–", "-")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    slug = slug[:72].strip("-")
    return slug or fallback




def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()




def _normalize_vocabulary_alternative(value: Any) -> dict:
    """Keep writing and spoken alternatives compact and JSON-safe."""
    if isinstance(value, str):
        expression = eprint(value)
        return {"expr": expression, "usage": "", "example": ""} if expression else {}
    if not isinstance(value, dict):
        return {}
    alternative = {
        "expr": eprint(value.get("expr") or value.get("expression")),
        "usage": eprint(value.get("usage") or value.get("note")),
        "example": eprint(
            value.get("example")
            or value.get("example_en")
            or value.get("example_cn")
        ),
    }
    return alternative if any(alternative.values()) else {}




def is_study_data(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    meta = data.get("meta")
    paragraphs = data.get("paragraphs")
    if not isinstance(meta, dict) or not isinstance(paragraphs, list) or not paragraphs:
        return False
    if not eprint(meta.get("title_en")) and not eprint(meta.get("title_cn")):
        return False
    return any(isinstance(paragraph, dict) and eprint(paragraph.get("en")) for paragraph in paragraphs)




def validate_structure(data: Any) -> list[str]:
    """Return structural errors that would make a study unusable."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["JSON 顶层必须是对象"]
    meta = data.get("meta")
    paragraphs = data.get("paragraphs")
    if not isinstance(meta, dict):
        errors.append("缺少 meta 对象")
    elif not eprint(meta.get("title_en")) and not eprint(meta.get("title_cn")):
        errors.append("meta 中至少需要 title_en 或 title_cn")
    if not isinstance(paragraphs, list) or not paragraphs:
        errors.append("paragraphs 必须是非空数组")
        return errors
    for number, paragraph in enumerate(paragraphs, 1):
        if not isinstance(paragraph, dict):
            errors.append(f"第 {number} 个段落不是对象")
            continue
        if not eprint(paragraph.get("en")):
            errors.append(f"第 {number} 个段落缺少英文原文")
    return errors




