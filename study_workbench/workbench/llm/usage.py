"""Usage and cost accounting for model calls."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from workbench.core.common import empty_usage
from workbench.llm.units import _estimate_tokens, _number


def _merge_usage(target: dict, addition: dict) -> dict:
    target["input_tokens"] = int(target.get("input_tokens", 0)) + int(addition.get("input_tokens", 0))
    target["output_tokens"] = int(target.get("output_tokens", 0)) + int(addition.get("output_tokens", 0))
    target["total_tokens"] = int(target.get("total_tokens", 0)) + int(addition.get("total_tokens", 0))
    target["usage_reported"] = bool(target.get("usage_reported")) and bool(addition.get("usage_reported"))
    target["estimated"] = bool(target.get("estimated")) or bool(addition.get("estimated"))
    return target


def _usage_from_response(
    parsed: dict,
    *,
    mode: str,
    messages: list[dict],
    output_text: str,
) -> dict:
    raw_usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
    input_tokens = raw_usage.get("input_tokens")
    if input_tokens is None:
        input_tokens = raw_usage.get("prompt_tokens")
    output_tokens = raw_usage.get("output_tokens")
    if output_tokens is None:
        output_tokens = raw_usage.get("completion_tokens")
    total_tokens = raw_usage.get("total_tokens")
    reported = any(
        value is not None and not isinstance(value, bool)
        for value in (input_tokens, output_tokens, total_tokens)
    )
    try:
        input_value = max(0, int(input_tokens or 0))
    except (TypeError, ValueError):
        input_value = 0
    try:
        output_value = max(0, int(output_tokens or 0))
    except (TypeError, ValueError):
        output_value = 0
    if not input_value:
        input_text = json.dumps(messages, ensure_ascii=False)
        input_value = _estimate_tokens(input_text)
        reported = False
    if not output_value:
        output_value = _estimate_tokens(output_text)
        reported = False
    try:
        total_value = max(int(total_tokens or 0), input_value + output_value)
    except (TypeError, ValueError):
        total_value = input_value + output_value
    return {
        "input_tokens": input_value,
        "output_tokens": output_value,
        "total_tokens": total_value,
        "usage_reported": reported,
        "estimated": not reported,
        "mode": mode,
    }


def usage_cost(usage: dict, config: dict) -> float:
    input_tokens = max(0, int(usage.get("input_tokens", 0) or 0))
    output_tokens = max(0, int(usage.get("output_tokens", 0) or 0))
    input_price = _number(config.get("input_price_per_million"), 0.0)
    output_price = _number(config.get("output_price_per_million"), 0.0)
    return round(
        input_tokens / 1_000_000 * input_price
        + output_tokens / 1_000_000 * output_price,
        8,
    )


def _aggregate_usage(attempts: list[dict]) -> dict:
    total = empty_usage(reported=False)
    total["usage_reported"] = True
    for attempt in attempts:
        usage = attempt.get("usage") if isinstance(attempt.get("usage"), dict) else {}
        _merge_usage(total, usage)
    total["total_tokens"] = max(
        int(total.get("total_tokens", 0)),
        int(total.get("input_tokens", 0)) + int(total.get("output_tokens", 0)),
    )
    return total


