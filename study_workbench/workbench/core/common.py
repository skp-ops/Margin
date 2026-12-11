"""Small dependency-free helpers shared across local services."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def utc_date() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def text_value(value: Any) -> str:
    return str(value or "").strip()


def strict_text_value(value: Any) -> str:
    return "" if value is None else str(value).strip()


def list_value(value: Any) -> list:
    return value if isinstance(value, list) else []


def empty_usage(*, reported: bool = True) -> dict:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "usage_reported": reported,
        "estimated": False,
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(1024 * 128):
            digest.update(chunk)
    return digest.hexdigest()
