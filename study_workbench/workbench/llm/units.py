"""Shared numeric and token helpers for the model gateway."""

from __future__ import annotations

import math
import functools
import re
from typing import Any

from workbench.core.number import number_value


_number = functools.partial(number_value, reject_bool=True)
def _integer(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))



def _estimate_tokens(text: str) -> int:
    value = str(text or "")
    words = len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*|[\u4e00-\u9fff]", value))
    return max(1, int(math.ceil(max(len(value) / 4.0, words * 1.25))))



