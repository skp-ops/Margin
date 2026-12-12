"""Whole-article request estimates used by the segmentation planner."""

from __future__ import annotations

import re

from workbench.llm.prompts import (
    build_system_prompt,
    build_user_prompt,
    exercise_bounds,
)
from workbench.llm.units import _estimate_tokens


WHOLE_OUT_PER_PARAGRAPH_MAX = 900
WHOLE_OUT_PER_EXERCISE_MAX = 310
WHOLE_OUT_BASE_MAX = 6_500


def whole_output_estimate(
    text: str,
    exercise_count: int | None,
    exercise_level: str,
    words: int,
) -> tuple[int, int]:
    """Whole-article ``(out_min, out_max)`` mirroring estimate.py's formula."""
    paragraphs = max(1, len(re.split(r"\n\s*\n", (text or "").strip())))
    if exercise_count is not None:
        count_min = count_max = exercise_count
    else:
        count_min, count_max, _cap = exercise_bounds(exercise_level, words)
    output_min = min(384_000, max(2_500, paragraphs * 420 + count_min * 130 + 2_000))
    output_max = min(
        384_000,
        max(
            output_min,
            paragraphs * WHOLE_OUT_PER_PARAGRAPH_MAX
            + count_max * WHOLE_OUT_PER_EXERCISE_MAX
            + WHOLE_OUT_BASE_MAX,
        ),
    )
    return output_min, output_max


def whole_input_estimate(
    text: str,
    *,
    title_hint: str,
    source_hint: str,
    focus: str,
    exercise_count: int | None,
    exercise_level: str,
    focus_ids: list[str],
    depth: str,
    learner_description: str,
) -> int:
    """Estimate the complete single-call prompt including the system prompt."""
    prompt = build_user_prompt(
        text,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        exercise_count=exercise_count,
        exercise_level=exercise_level,
        focus_presets=focus_ids,
        analysis_depth=depth,
        learner_description=learner_description,
    )
    return _estimate_tokens(build_system_prompt(depth) + "\n" + prompt)
