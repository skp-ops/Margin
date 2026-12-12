"""Shared exercise stem helpers for model output and legacy study data."""

from __future__ import annotations

import re
from typing import Any

from workbench.core.common import strict_text_value


def exercise_prompts(exercise: Any) -> tuple[str, str]:
    """Return the Chinese and English exercise stems from common model aliases."""
    if not isinstance(exercise, dict):
        return "", ""
    prompt_cn = next(
        (
            strict_text_value(exercise.get(key))
            for key in ("prompt_cn", "question_cn", "stem_cn")
            if strict_text_value(exercise.get(key))
        ),
        "",
    )
    prompt_en = next(
        (
            strict_text_value(exercise.get(key))
            for key in ("prompt_en", "question_en", "stem_en")
            if strict_text_value(exercise.get(key))
        ),
        "",
    )
    for key in ("instruction", "task", "question", "stem", "prompt"):
        value = strict_text_value(exercise.get(key))
        if not value:
            continue
        if re.search(r"[\u3400-\u9fff]", value):
            prompt_cn = prompt_cn or value
        else:
            prompt_en = prompt_en or value
    return prompt_cn, prompt_en
