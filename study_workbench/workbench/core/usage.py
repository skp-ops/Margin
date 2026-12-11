"""Usage-ledger merging shared by the model gateway and Q&A."""

from __future__ import annotations

from typing import Any


def merge_usage(target: dict, addition: Any) -> dict:
    if not isinstance(addition, dict):
        return target
    target["input_tokens"] = int(target.get("input_tokens", 0)) + int(
        addition.get("input_tokens", 0)
    )
    target["output_tokens"] = int(target.get("output_tokens", 0)) + int(
        addition.get("output_tokens", 0)
    )
    target["total_tokens"] = int(target.get("total_tokens", 0)) + int(
        addition.get("total_tokens", 0)
    )
    target["usage_reported"] = bool(target.get("usage_reported")) and bool(
        addition.get("usage_reported")
    )
    target["estimated"] = bool(target.get("estimated")) or bool(
        addition.get("estimated")
    )
    return target
