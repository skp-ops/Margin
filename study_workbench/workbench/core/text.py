"""Shared text helpers: slugs, word counts, and vocabulary key normalization."""

from __future__ import annotations

import re
from typing import Any

from workbench.core.common import strict_text_value as _text


def word_count(value: Any) -> int:
    return len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", str(value or "")))


def slugify(value: Any, *, fallback: str = "article", limit: int = 96) -> str:
    text = str(value or "")
    text = text.replace("’", "'").replace("—", "-").replace("–", "-")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").casefold()
    slug = slug[:limit].strip("-")
    return slug or fallback


def normalize_term(value: Any) -> str:
    """Normalize a vocabulary expression into its notebook identity key."""
    text = _text(value).replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().casefold()
