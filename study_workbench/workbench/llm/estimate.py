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
    PROMPT_VERSION,
    build_system_prompt,
    build_user_prompt,
    exercise_bounds,
    normalize_analysis_depth,
    normalize_exercise_count,
    normalize_exercise_level,
)
from workbench.llm.errors import ModelError
from workbench.llm.limits import MAX_ARTICLE_CHARS
from workbench.llm.normalize import _estimated_paragraph_count
from workbench.llm.segment import (
    _segment_output_estimate,
    plan_segments,
)
from workbench.llm.segment_prompts import (
    SEGMENT_SYSTEM_PROMPT,
    build_segment_user_message,
)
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

    Segmented mode (spec 2.11) adds ``analysis_mode``, ``segment_plan`` and
    the segment-based call counts; the input estimate accumulates the fixed
    system-prompt overhead of every segment call.
    """
    text = (article_text or "").strip()
    if len(text) < 120:
        raise ModelError("文章内容太短，至少需要一段完整的英文段落。", 400, kind="config")
    if len(text) > MAX_ARTICLE_CHARS:
        raise ModelError(
            f"文章超过 {MAX_ARTICLE_CHARS:,} 个字符。请先拆分文件。",
            413,
            kind="config",
        )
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
    primary = chain[0]
    call_budget = min(
        int(primary.get("max_tokens") or 16_000),
        int(primary.get("model_max_tokens") or 384_000),
    )
    context_window = int(primary.get("context_window") or 0)
    plan = plan_segments(
        text,
        call_budget,
        exercise_count,
        level,
        depth,
        focus_ids,
        PROMPT_VERSION,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        learner_description=learner_description,
        context_window=context_window,
    )
    segmented = plan.mode == "segmented"
    if segmented:
        total_segments = len(plan.segments)
        segments_overview = []
        segment_input_tokens = 0
        for segment in plan.segments:
            out_min, out_max = _segment_output_estimate(
                len(segment.blocks),
                segment.exercise_quota,
                segment.word_count,
                depth,
            )
            segments_overview.append(
                {
                    "index": segment.index,
                    "words": segment.word_count,
                    "est_output_min": out_min,
                    "est_output_max": out_max,
                }
            )
            segment_user = build_segment_user_message(
                segment_index=segment.index,
                total_segments=total_segments,
                word_count=segment.word_count,
                section_title=segment.section_title,
                previous_summary=None,
                analysis_depth=depth,
                exercise_quota=segment.exercise_quota,
                exercise_level=level,
                focus_presets=focus_ids,
                focus=focus,
                title_hint=title_hint,
                source_hint=source_hint,
                blocks=segment.blocks,
            )
            segment_input_tokens += _estimate_tokens(
                SEGMENT_SYSTEM_PROMPT + "\n" + segment_user
            )
        # The meta synthesis call re-reads only the per-segment summaries.
        total_input_tokens = segment_input_tokens + 800
        out_min_total = sum(item["est_output_min"] for item in segments_overview)
        out_max_total = total_segments * plan.safe_budget
        calls_expected = round(total_segments * 1.2) + 1
        calls_max = total_segments * 2 + 1
    else:
        total_segments = 0
        segments_overview = []
        total_input_tokens = input_tokens
        out_min_total = output_min
        out_max_total = output_max
        calls_expected = 0
        calls_max = 0
    models = []
    currencies: dict[str, dict] = {}
    total_output_min = 0
    total_output_max = 0
    total_calls_max = 0
    for index, config in enumerate(chain):
        one_retry = 1 if config.get("auto_repair_json", True) else 0
        if segmented:
            model_calls_max = calls_max if index == 0 else 1 + one_retry + 2
        else:
            model_calls_max = 1 + one_retry + 2
        model_output_min = min(config["model_max_tokens"], out_min_total)
        model_output_max = min(config["model_max_tokens"], out_max_total)
        if segmented:
            usage_min = {
                "input_tokens": total_input_tokens,
                "output_tokens": model_output_min,
            }
            usage_max = {
                "input_tokens": total_input_tokens * 2,
                "output_tokens": model_output_max * 2,
            }
        else:
            usage_min = {
                "input_tokens": input_tokens,
                "output_tokens": model_output_min,
            }
            usage_max = {
                "input_tokens": input_tokens * model_calls_max,
                "output_tokens": min(
                    config["model_max_tokens"],
                    max(config["max_tokens"], model_output_max),
                )
                * model_calls_max,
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
        bucket["calls_maximum"] += model_calls_max
        total_output_min += model_output_min
        total_output_max += model_output_max
        total_calls_max += model_calls_max
        models.append(
            {
                **public_api_config(config),
                "estimated_input_tokens": (
                    total_input_tokens if segmented else input_tokens
                ),
                "estimated_output_tokens_min": model_output_min,
                "estimated_output_tokens_max": model_output_max,
                "estimated_cost_min": cost_min,
                "estimated_cost_max": cost_max,
                "estimated_calls_max": model_calls_max,
            }
        )
    for bucket in currencies.values():
        bucket["minimum"] = round(bucket["minimum"], 8)
        bucket["maximum"] = round(bucket["maximum"], 8)
    paragraph_count = _estimated_paragraph_count(text)
    result: dict[str, Any] = {
        "word_count": words,
        "character_count": len(text),
        "estimated_paragraphs": paragraph_count,
        "exercise_count": exercise_count,
        "exercise_level": level,
        "exercise_count_min": count_min,
        "exercise_count_max": count_max,
        "focus_preset_warnings": focus_warnings,
        "analysis_depth": depth,
        "analysis_mode": "segmented" if segmented else "single",
        "segment_plan": (
            {
                "total": total_segments,
                "call_budget": plan.call_budget,
                "safe_budget": plan.safe_budget,
                "segments": segments_overview,
                "plan_hash": plan.plan_hash,
                "reason": plan.reason,
                "warnings": list(plan.warnings),
            }
            if segmented
            else None
        ),
        "estimated_input_tokens": (
            total_input_tokens if segmented else input_tokens
        ),
        "estimated_output_tokens_min": total_output_min,
        "estimated_output_tokens_max": total_output_max,
        "estimated_calls_expected": (
            calls_expected if segmented else total_calls_max
        ),
        "estimated_calls_max": calls_max if segmented else total_calls_max,
        "currencies": currencies,
        "models": models,
        "disclaimer": "仅为基于字数、段落和练习数量的启发式估算，不代表供应商实际账单。",
    }
    return result
