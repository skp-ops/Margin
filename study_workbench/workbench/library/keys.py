"""Pure functions deriving storage keys from study payloads."""

from __future__ import annotations

import re
from typing import Any


def legacy_study_storage_key(data: dict) -> str:
    """Reproduce the renderer's historical title-based localStorage key."""
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    title = str(meta.get("title_en") or "article")
    return "periodical_study_v2_" + re.sub(r"[^a-zA-Z0-9]+", "_", title)[:56]


def stable_study_storage_key(article_uid: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", str(article_uid or "article"))[:80]
    return f"periodical_study_v2_{safe}"
