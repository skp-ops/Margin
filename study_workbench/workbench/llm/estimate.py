"""Article request estimation (tokens, cost, budgets)."""

from __future__ import annotations

import json
import re
from typing import Any

from workbench.core.common import strict_text_value as _text
from workbench.llm.chain import normalize_model_chain, public_api_config
from workbench.llm.focus import normalize_focus_presets
from workbench.llm.prompts import (
    DEFAULT_EXERCISE_LEVEL,
    build_system_prompt,
    build_user_prompt,
    exercise_bounds,
    normalize_analysis_depth,
    normalize_exercise_count,
    normalize_exercise_level,
)
from workbench.llm.errors import ModelError
from workbench.llm.normalize import _estimated_paragraph_count, assign_exercise_paragraphs
from workbench.llm.units import _estimate_tokens, _integer, _number
from workbench.llm.usage import usage_cost


def estimate_article_request(
    article_text: str,
    api_chain: Any,
    *,
    title_hint: str = "",
    source_hint: str = "",
    focus: str = "",
    exercise_count: int | None = None,
    exercise_level: str = DEFAULT_EXERCISE_LEVEL,
    focus_presets: list[str] | None = None,
    analysis_depth: str = "standard",
    learner_description: str = "",
    fallback_limit: int = 2,
    max_attempts: int = 3,
) -> dict:
    """Estimate input/output token ranges and worst-case chain cost.

    Precise mode (``exercise_count`` given) keeps the legacy formulas and the
    integer ``exercise_count`` result field. Band mode (count is ``None``)
    uses :func:`exercise_bounds` for the token formulas and reports
    ``exercise_count`` as ``None`` with ``exercise_count_min/max`` instead.
    """
    text = (article_text or "").strip()
    if len(text) < 120:
        raise ModelError("文章内容太短，至少需要一段完整的英文段落。", 400, kind="config")
    if len(text) > 120_000:
        raise ModelError("文章超过 120,000 个字符。请先分成两篇。", 413, kind="config")
    chain = normalize_model_chain(
        api_chain,
        fallback_limit=fallback_limit,
        max_attempts=max_attempts,
    )
    depth = normalize_analysis_depth(analysis_depth)
    level = normalize_exercise_level(exercise_level)
    focus_ids, focus_warnings = normalize_focus_presets(focus_presets)
    words = len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", text))
    if exercise_count is not None:
        exercise_count = normalize_exercise_count(
            exercise_count,
            depth=depth,
            article_text=text,
        )
        count_min = count_max = exercise_count
    else:
        exercise_count = None
        count_min, count_max, _cap = exercise_bounds(level, words)
    prompt = build_user_prompt(
        text,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        exercise_count=exercise_count,
        exercise_level=level,
        focus_presets=focus_ids,
        analysis_depth=depth,
        learner_description=learner_description,
    )
    request_text = build_system_prompt(depth) + "\n" + prompt
    input_tokens = _estimate_tokens(request_text)
    paragraphs = _estimated_paragraph_count(text)
    output_min = min(
        384_000,
        max(2_500, paragraphs * 420 + count_min * 130 + 2_000),
    )
    output_max = min(
        384_000,
        max(output_min, paragraphs * 900 + count_max * 310 + 6_500),
    )
    models = []
    currencies: dict[str, dict] = {}
    total_output_min = 0
    total_output_max = 0
    total_calls_max = 0
    for config in chain:
        one_retry = 1 if config.get("auto_repair_json", True) else 0
        calls_max = 1 + one_retry + 2
        model_output_min = min(config["model_max_tokens"], output_min)
        model_output_max = min(config["model_max_tokens"], output_max)
        usage_min = {
            "input_tokens": input_tokens,
            "output_tokens": model_output_min,
        }
        usage_max = {
            "input_tokens": input_tokens * calls_max,
            "output_tokens": min(
                config["model_max_tokens"],
                max(config["max_tokens"], model_output_max),
            )
            * calls_max,
        }
        cost_min = usage_cost(usage_min, config)
        cost_max = usage_cost(usage_max, config)
        currency = config["currency"]
        bucket = currencies.setdefault(
            currency,
            {"minimum": 0.0, "maximum": 0.0, "calls_maximum": 0},
        )
        bucket["minimum"] += cost_min
        bucket["maximum"] += cost_max
        bucket["calls_maximum"] += calls_max
        total_output_min += model_output_min
        total_output_max += model_output_max
        total_calls_max += calls_max
        models.append(
            {
                **public_api_config(config),
                "estimated_input_tokens": input_tokens,
                "estimated_output_tokens_min": model_output_min,
                "estimated_output_tokens_max": model_output_max,
                "estimated_cost_min": cost_min,
                "estimated_cost_max": cost_max,
                "estimated_calls_max": calls_max,
            }
        )
    for bucket in currencies.values():
        bucket["minimum"] = round(bucket["minimum"], 8)
        bucket["maximum"] = round(bucket["maximum"], 8)
    paragraph_count = _estimated_paragraph_count(text)
    return {
        "word_count": words,
        "character_count": len(text),
        "estimated_paragraphs": paragraph_count,
        "exercise_count": exercise_count,
        "exercise_level": level,
        "exercise_count_min": count_min,
        "exercise_count_max": count_max,
        "focus_preset_warnings": focus_warnings,
        "analysis_depth": depth,
        "estimated_input_tokens": input_tokens,
        "estimated_output_tokens_min": total_output_min,
        "estimated_output_tokens_max": total_output_max,
        "estimated_calls_max": total_calls_max,
        "currencies": currencies,
        "models": models,
        "disclaimer": "仅为基于字数、段落和练习数量的启发式估算，不代表供应商实际账单。",
    }


