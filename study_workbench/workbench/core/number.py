"""Shared clamped numeric parsing."""

from __future__ import annotations

import math
from typing import Any


def number_value(
    value: Any,
    default: float | None = None,
    *,
    minimum: float = 0.0,
    maximum: float | None = None,
    reject_bool: bool = False,
    required: bool = False,
) -> float:
    if isinstance(value, bool) and reject_bool:
        if required:
            raise ValueError("numeric value required")
        return default if default is not None else 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        if required:
            raise ValueError("numeric value required")
        return default if default is not None else 0.0
    if not math.isfinite(number):
        if required:
            raise ValueError("numeric value required")
        return default if default is not None else 0.0
    number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number
