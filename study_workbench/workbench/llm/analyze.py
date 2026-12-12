"""Full article analysis: orchestration, repairs, retries, and grading."""

from __future__ import annotations

import copy
import json
import re
import time
from typing import Any

from workbench.core.common import empty_usage, strict_text_value as _text
from workbench.core.validation import (
    apply_json_patch,
    diff_json,
    issue_paths,
    issues_by_paragraph,
    validate_patch_scope,
    validate_study_fields,
)
from workbench.llm.errors import ModelError
from workbench.llm.focus import normalize_focus_presets
from workbench.llm.limits import (
    DEFAULT_OUTPUT_TOKENS,
    MAX_ARTICLE_CHARS,
    MAX_OUTPUT_TOKENS,
)
from workbench.llm.merge import (
    AnalysisCancelled,
    _attempt_diagnostics,
    _attempt_record,
    run_segmented_analysis,
)
from workbench.llm.normalize import (
    extract_json_object,
    normalize_study,
    prepare_study_for_validation,
)
from workbench.llm.prompts import (
    DEFAULT_EXERCISE_LEVEL,
    PROMPT_VERSION,
    build_system_prompt,
    build_user_prompt,
    normalize_analysis_depth,
    normalize_exercise_count,
    normalize_exercise_level,
)
from workbench.llm.segment import SegmentPlan, plan_segments
from workbench.llm.chain import normalize_model_chain, public_api_config
from workbench.llm.transport import _coerce_call_result, call_model
from workbench.llm.usage import _aggregate_usage, _merge_usage, usage_cost


def _repair_target_payload(data: dict, issues: list[dict]) -> dict:
    grouped = issues_by_paragraph(issues)
    paragraphs = []
    for paragraph_index, paragraph_issues in grouped.items():
        if paragraph_index is None:
            continue
        zero_index = max(0, int(paragraph_index) - 1)
        paragraph_list = data.get("paragraphs") if isinstance(data.get("paragraphs"), list) else []
        if zero_index >= len(paragraph_list):
            continue
        paragraphs.append(
            {
                "array_index": zero_index,
                "paragraph_index": paragraph_index,
                "errors": paragraph_issues,
                "current": paragraph_list[zero_index],
            }
        )
    roots: dict[str, Any] = {}
    for issue in grouped.get(None, []):
        path = issue["path"]
        if path == "/meta" or path.startswith("/meta/"):
            roots["meta"] = data.get("meta")
        elif path == "/exercises" or path.startswith("/exercises/"):
            roots["exercises"] = data.get("exercises")
        elif path == "/paragraphs":
            roots["paragraphs"] = data.get("paragraphs")
    return {
        "errors": issues,
        "targets": {
            "paragraphs": paragraphs,
            "top_level": roots,
        },
    }


def _run_local_field_repairs(
    config: dict,
    data: dict,
    issues: list[dict],
    usage: dict,
    *,
    max_repairs: int = 2,
) -> tuple[dict, list[dict], list[dict], list[str], int]:
    records: list[dict] = []
    raw_responses: list[str] = []
    calls = 0
    current = data
    remaining = issues
    for repair_number in range(1, max_repairs + 1):
        payload = _repair_target_payload(current, remaining)
        messages = [
            {
                "role": "system",
                "content": (
                    "You repair only invalid fields in an existing study JSON. "
                    "Return one JSON object with a non-empty `patches` array using RFC 6902 "
                    "operations (add, replace, remove, test). Patch only the exact error paths. "
                    "Never change paragraphs[].en. Never change any valid paragraphs[].cn. "
                    "Do not return the full study object or Markdown fences."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Repair the following path-level errors. The current values are read-only "
                    "except for the reported error paths.\n\n"
                    + json.dumps(payload, ensure_ascii=False)
                ),
            },
        ]
        result = _coerce_call_result(
            call_model(
                config,
                messages,
                max_tokens=min(config["model_max_tokens"], max(4_000, len(remaining) * 900)),
                json_mode=True,
            ),
            messages,
        )
        calls += int(result["calls"])
        _merge_usage(usage, result["usage"])
        raw = result["text"]
        raw_responses.append(raw)
        record = {
            "number": repair_number,
            "model": config["model"],
            "usage": copy.deepcopy(result["usage"]),
            "calls": result["calls"],
        }
        try:
            patch_object = extract_json_object(raw)
            operations = patch_object.get("patches")
            if not isinstance(operations, list):
                operations = patch_object if isinstance(patch_object, list) else []
            scope_errors = validate_patch_scope(operations, remaining, current)
            if scope_errors:
                raise ValueError("；".join(scope_errors))
            patched = apply_json_patch(current, operations)
            after_issues = validate_study_fields(patched)
            before_paths = set(issue_paths(remaining))
            after_paths = set(issue_paths(after_issues))
            introduced = sorted(after_paths - before_paths)
            if introduced:
                raise ValueError("Patch 引入了新的字段错误：" + "；".join(introduced[:6]))
            if after_paths and len(after_paths) >= len(before_paths):
                raise ValueError("Patch 没有修复任何已报告字段")
            changes = diff_json(current, patched)
            record.update(
                {
                    "status": "accepted",
                    "fields": sorted(before_paths - after_paths),
                    "patches": operations,
                    "diff": changes,
                }
            )
            current = patched
            remaining = after_issues
            records.append(record)
            if not remaining:
                break
        except (ModelError, ValueError, KeyError, IndexError, TypeError) as exc:
            record.update(
                {
                    "status": "rejected",
                    "fields": [],
                    "patches": [],
                    "diff": [],
                    "error": str(exc),
                    "raw_response": raw[:30000],
                }
            )
            records.append(record)
    if remaining:
        raise ModelError(
            "局部 JSON 修复未能在 2 次内解决全部字段错误。",
            422,
            "\n\n".join(
                (
                    "仍未修复："
                    + "；".join(issue["message"] for issue in remaining[:20])
                    + "\n\n修复记录\n"
                    + json.dumps(records, ensure_ascii=False, indent=2)[:50000]
                )
                for _ in [0]
            ),
            kind="validation",
            usage=copy.deepcopy(usage),
            calls=calls,
            raw_response="\n\n".join(raw_responses),
        )
    return current, records, remaining, raw_responses, calls


OUTPUT_LIMIT_ESCALATION_FLOOR = 32_000
SOURCE_COVERAGE_FALLBACK = 0.85
SOURCE_COVERAGE_MIN_WORDS = 500


def _source_coverage(text: str, data: dict) -> float:
    """Share of the source text reproduced in the model's paragraphs.

    A single-call answer that silently drops the tail of a long article is
    otherwise invisible: the contract allows removing furniture, so a small
    shortfall is normal, but anything under the threshold means the model did
    not analyze the whole input. Only long inputs are guarded so short
    articles (and the compact fixtures used in tests) keep the fast path.
    """
    word_pattern = r"[A-Za-z]+(?:['’-][A-Za-z]+)*"
    source_words = re.findall(word_pattern, text.lower())
    if len(source_words) < SOURCE_COVERAGE_MIN_WORDS:
        return 1.0
    produced = " ".join(
        _text(paragraph.get("en"))
        for paragraph in (data.get("paragraphs") or [])
        if isinstance(paragraph, dict)
    ).lower()
    produced_words = re.findall(word_pattern, produced)
    return len(produced_words) / len(source_words)


def _output_limit_retry_target(config: dict) -> int:
    """Return the escalated output budget for one output_limit retry.

    The escalation follows ``min(model_max_tokens, max(max_tokens * 2, 32000))``.
    A returned value of ``0`` means the configured output limit already equals
    the model ceiling, so a larger request is impossible.
    """
    current = int(config.get("max_tokens") or 0)
    model_max = int(config.get("model_max_tokens") or 0)
    escalated = min(model_max, max(current * 2, OUTPUT_LIMIT_ESCALATION_FLOOR))
    return escalated if escalated > current else 0


def _output_limit_message(current_limit: int) -> str:
    return (
        "模型输出达到长度上限，精读 JSON 被截断。请在 设置 → 模型中心 → "
        f"大模型上下文与输出 中提高“单次最大输出 tokens”（当前 {current_limit}），"
        "或缩短文章。"
    )


def _analyze_with_model(
    config: dict,
    messages: list[dict],
    *,
    exercise_level: str | None = None,
    preprocess: Any = None,
) -> tuple[dict, list[str], dict]:
    """Run one model call with retries, repairs, and normalization.

    ``preprocess`` is an optional ``callable(data) -> data`` hook that runs
    after ``extract_json_object`` and before ``validate_study_fields`` (spec
    2.7, used by the segment runner to align ``en`` with local source blocks).
    """
    usage = empty_usage(reported=False)
    usage["usage_reported"] = True
    calls = 0
    raw_responses: list[str] = []
    repair_records: list[dict] = []
    whole_retry_used = 0
    output_limit_retry: dict[str, int] | None = None
    try:
        try:
            result = _coerce_call_result(call_model(config, messages, json_mode=True), messages)
        except ModelError as exc:
            if exc.kind != "output_limit":
                raise
            if config.get("_segment_call"):
                # The segmented planner already sized this request from the
                # configured output budget. A larger retry would only delay
                # the required split and spend another full call.
                raise
            calls += int(exc.calls or 0)
            if isinstance(exc.usage, dict) and exc.usage:
                _merge_usage(usage, exc.usage)
            if exc.raw_response:
                raw_responses.append(exc.raw_response)
            current_limit = int(config["max_tokens"])
            escalated = _output_limit_retry_target(config)
            if not escalated:
                raise ModelError(
                    _output_limit_message(current_limit),
                    422,
                    exc.details,
                    kind="output_limit",
                    usage=copy.deepcopy(usage),
                    calls=max(calls, int(exc.calls or 0)),
                    raw_response="\n\n".join(raw_responses) or exc.raw_response,
                ) from exc
            # Raise the effective budget once; a truncated study JSON usually
            # needs a much larger output window rather than a different model.
            config["max_tokens"] = escalated
            try:
                result = _coerce_call_result(
                    call_model(config, messages, max_tokens=escalated, json_mode=True),
                    messages,
                )
            except ModelError as retry_exc:
                calls += int(retry_exc.calls or 0)
                if isinstance(retry_exc.usage, dict) and retry_exc.usage:
                    _merge_usage(usage, retry_exc.usage)
                if retry_exc.kind != "output_limit":
                    raise
                raise ModelError(
                    _output_limit_message(escalated),
                    422,
                    retry_exc.details or exc.details,
                    kind="output_limit",
                    usage=copy.deepcopy(usage),
                    calls=max(calls, int(retry_exc.calls or 0)),
                    raw_response="\n\n".join(raw_responses) or retry_exc.raw_response,
                ) from retry_exc
            output_limit_retry = {"from": current_limit, "to": escalated}
        calls += int(result["calls"])
        _merge_usage(usage, result["usage"])
        raw_text = result["text"]
        raw_responses.append(raw_text)
        try:
            parsed = extract_json_object(raw_text)
            if preprocess is not None:
                parsed = preprocess(parsed)
        except ModelError as first_error:
            if not config["auto_repair_json"]:
                raise ModelError(
                    str(first_error),
                    first_error.status,
                    _response_diagnostic(raw_text),
                    kind=first_error.kind,
                    raw_response=raw_text,
                ) from first_error
            whole_retry_used = 1
            repair_messages = messages + [
                {"role": "assistant", "content": raw_text[:30000]},
                {
                    "role": "user",
                    "content": (
                        "Your previous response could not be parsed as the required study JSON. "
                        "Redo the complete task and return ONLY one valid JSON object. "
                        "Do not include reasoning, explanations, Markdown fences, comments, or trailing text. "
                        "Keep annotations concise enough to finish the JSON within the token limit."
                    ),
                },
            ]
            retry_limit = min(
                config["model_max_tokens"],
                MAX_OUTPUT_TOKENS,
                max(config["max_tokens"], int(config["max_tokens"] * 1.5)),
            )
            retry_result = _coerce_call_result(
                call_model(
                    config,
                    repair_messages,
                    max_tokens=retry_limit,
                    json_mode=True,
                ),
                repair_messages,
            )
            calls += int(retry_result["calls"])
            _merge_usage(usage, retry_result["usage"])
            retry_text = retry_result["text"]
            raw_responses.append(retry_text)
            try:
                parsed = extract_json_object(retry_text)
                if preprocess is not None:
                    parsed = preprocess(parsed)
            except ModelError as retry_error:
                diagnostics = (
                    _response_diagnostic(raw_text, "首次模型返回")
                    + "\n\n"
                    + _response_diagnostic(retry_text, "整篇重试返回")
                )
                raise ModelError(
                    f"{first_error} 整篇重试后仍未得到有效 JSON：{retry_error}",
                    422,
                    diagnostics,
                    kind="json",
                    raw_response="\n\n".join(raw_responses),
                ) from retry_error

        # Fill inferable fields (exercise type / prompt_cn / answer aliases,
        # exact-quote short sentences) before validating: the local repair
        # loop may only replace existing fields, so a model that omits one
        # would otherwise fail the whole job.
        parsed = prepare_study_for_validation(parsed)
        issues = validate_study_fields(parsed)
        if issues:
            non_repairable = [issue for issue in issues if not issue.get("repairable", True)]
            if non_repairable:
                raise ModelError(
                    "精读 JSON 含无法局部安全修复的字段："
                    + "；".join(issue["message"] for issue in non_repairable[:8]),
                    422,
                    json.dumps(
                        {"issues": non_repairable, "raw_responses": raw_responses},
                        ensure_ascii=False,
                    )[:60000],
                    kind="validation",
                    raw_response="\n\n".join(raw_responses),
                )
            parsed, repair_records, _remaining, repair_raw, repair_calls = _run_local_field_repairs(
                config,
                parsed,
                issues,
                usage,
            )
            calls += repair_calls
            raw_responses.extend(repair_raw)
        data, warnings = normalize_study(parsed, exercise_level=exercise_level)
        if whole_retry_used:
            warnings.insert(0, "首次模型返回不是有效精读 JSON，系统已整篇重试成功。")
        repaired_fields = list(
            dict.fromkeys(
                path
                for repair in repair_records
                if repair.get("status") == "accepted"
                for path in repair.get("fields", [])
            )
        )
        if repaired_fields:
            warnings.insert(0, f"系统通过局部 JSON Patch 修复了 {len(repaired_fields)} 个字段。")
        if output_limit_retry:
            warnings.insert(
                0,
                f"单次最大输出 tokens 不足（{output_limit_retry['from']}），"
                f"系统已自动提升到 {output_limit_retry['to']} 后重试成功；"
                "可在 设置 → 模型中心 → 大模型上下文与输出 中调高该项。",
            )
        usage["total_tokens"] = max(
            int(usage.get("total_tokens", 0)),
            int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0)),
        )
        cost = usage_cost(usage, config)
        meta = {
            "model": config["model"],
            "api_mode": config["api_mode"],
            "max_tokens": config["max_tokens"],
            "usage": copy.deepcopy(usage),
            "calls": calls,
            "estimated_cost": cost,
            "currency": config["currency"],
            "repairs": [
                {
                    key: value
                    for key, value in repair.items()
                    if key != "raw_response"
                }
                for repair in repair_records
            ],
            "repaired_fields": repaired_fields,
            "repair_diffs": [
                change
                for repair in repair_records
                if repair.get("status") == "accepted"
                for change in repair.get("diff", [])
            ],
            "review_repairs": bool(config.get("review_repairs")) and bool(repair_records),
            "raw_responses": raw_responses,
            "whole_retry_count": whole_retry_used,
            "local_repair_count": len(repair_records),
        }
        return data, warnings, meta
    except ModelError as exc:
        exc.calls = max(exc.calls, calls)
        exc.usage = copy.deepcopy(usage) if usage.get("total_tokens") else exc.usage
        if not exc.raw_response and raw_responses:
            exc.raw_response = "\n\n".join(raw_responses)
        raise


def _public_meta(meta: dict, attempts: list[dict], public_chain: list[dict]) -> dict:
    aggregate_usage = _aggregate_usage(attempts)
    cost_by_currency: dict[str, float] = {}
    for attempt in attempts:
        attempt_currency = str(attempt.get("currency") or "USD")
        cost_by_currency[attempt_currency] = round(
            cost_by_currency.get(attempt_currency, 0.0)
            + float(attempt.get("estimated_cost") or 0),
            8,
        )
    return {
        **meta,
        "usage": aggregate_usage,
        "calls": sum(int(item.get("calls", 0)) for item in attempts),
        "estimated_cost": round(sum(cost_by_currency.values()), 8),
        "cost_by_currency": cost_by_currency,
        "model_chain": public_chain,
        "model_attempts": attempts,
        "attempt_count": len(attempts),
    }


def analyze_article(
    article_text: str,
    api_config: Any,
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
    progress_callback: Any = None,
    checkpoint_dir: Any = None,
    cancel_check: Any = None,
    max_parallel_segments: int = 1,
) -> tuple[dict, list[str], dict]:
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
        api_config,
        fallback_limit=fallback_limit,
        max_attempts=max_attempts,
    )
    depth = normalize_analysis_depth(analysis_depth)
    level = normalize_exercise_level(exercise_level)
    focus_ids, focus_warnings = normalize_focus_presets(focus_presets)
    if exercise_count is not None:
        exercise_count = normalize_exercise_count(
            exercise_count,
            depth=depth,
            article_text=text,
        )
        normalize_level = None
    else:
        normalize_level = level
    public_chain = [public_api_config(config) for config in chain]
    primary = chain[0]
    call_budget = min(
        int(primary.get("max_tokens") or DEFAULT_OUTPUT_TOKENS),
        int(primary.get("model_max_tokens") or MAX_OUTPUT_TOKENS),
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
    if plan.mode == "segmented":
        return run_segmented_analysis(
            text,
            chain,
            call_budget=plan.call_budget,
            title_hint=title_hint,
            source_hint=source_hint,
            focus=focus,
            exercise_count=exercise_count,
            exercise_level=level,
            focus_ids=focus_ids,
            depth=depth,
            learner_description=learner_description,
            normalize_level=normalize_level,
            public_chain=public_chain,
            prior_attempts=None,
            extra_warnings=None,
            run_with_model=_analyze_with_model,
            progress_callback=progress_callback,
            checkpoint_dir=checkpoint_dir,
            cancel_check=cancel_check,
            max_parallel_segments=max_parallel_segments,
        )
    return _analyze_single(
        text,
        chain,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        exercise_count=exercise_count,
        exercise_level=level,
        focus_ids=focus_ids,
        focus_warnings=focus_warnings,
        depth=depth,
        learner_description=learner_description,
        normalize_level=normalize_level,
        public_chain=public_chain,
        plan=plan,
        progress_callback=progress_callback,
        checkpoint_dir=checkpoint_dir,
        cancel_check=cancel_check,
        max_parallel_segments=max_parallel_segments,
    )


def _analyze_single(
    text: str,
    chain: list[dict],
    *,
    title_hint: str,
    source_hint: str,
    focus: str,
    exercise_count: int | None,
    exercise_level: str,
    focus_ids: list[str],
    focus_warnings: list[str],
    depth: str,
    learner_description: str,
    normalize_level: str | None,
    public_chain: list[dict],
    plan: SegmentPlan,
    progress_callback: Any = None,
    checkpoint_dir: Any = None,
    cancel_check: Any = None,
    max_parallel_segments: int = 1,
) -> tuple[dict, list[str], dict]:
    """The unchanged single-call path, plus output_limit → segmented conversion."""
    user_prompt = build_user_prompt(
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
    messages = [
        {"role": "system", "content": build_system_prompt(depth)},
        {"role": "user", "content": user_prompt},
    ]
    attempts: list[dict] = []
    for index, config in enumerate(chain):
        if cancel_check:
            try:
                if cancel_check():
                    raise AnalysisCancelled()
            except AnalysisCancelled:
                raise
            except Exception:
                pass
        started = time.monotonic()
        try:
            data, warnings, meta = _analyze_with_model(
                config,
                messages,
                exercise_level=normalize_level,
            )
            if focus_warnings:
                warnings = list(dict.fromkeys(focus_warnings + warnings))
            attempts.append(
                _attempt_record(index, config, success=True, started=started, meta=meta)
            )
            coverage = _source_coverage(text, data)
            if coverage < SOURCE_COVERAGE_FALLBACK:
                # The model finished without truncating, but silently covered
                # only part of the source (spec 2.4 runtime fallback). Re-run
                # segmented so the whole article makes it into the study.
                fallback_warning = (
                    f"单次解析只覆盖了原文约 {round(coverage * 100)}%，"
                    "已自动改用分段解析补全全文。"
                )
                try:
                    return run_segmented_analysis(
                        text,
                        chain,
                        call_budget=plan.call_budget,
                        title_hint=title_hint,
                        source_hint=source_hint,
                        focus=focus,
                        exercise_count=exercise_count,
                        exercise_level=exercise_level,
                        focus_ids=focus_ids,
                        depth=depth,
                        learner_description=learner_description,
                        normalize_level=normalize_level,
                        public_chain=public_chain,
                        prior_attempts=attempts,
                        extra_warnings=[fallback_warning],
                        run_with_model=_analyze_with_model,
                        progress_callback=progress_callback,
                        checkpoint_dir=checkpoint_dir,
                        cancel_check=cancel_check,
                        max_parallel_segments=max_parallel_segments,
                    )
                except ModelError as segmented_error:
                    # Keep the usable partial study instead of failing the
                    # whole job: the learner still gets the analyzed part.
                    warnings = list(
                        dict.fromkeys(
                            warnings
                            + [
                                f"分段补全失败，已保留单次解析结果"
                                f"（覆盖原文约 {round(coverage * 100)}%）：{segmented_error}"
                            ]
                        )
                    )
            if index > 0:
                failed_names = "、".join(
                    attempt.get("model_name") or attempt.get("model", "")
                    for attempt in attempts[:-1]
                )
                warnings.insert(
                    0,
                    f"主模型链中的 {failed_names} 失败，已自动切换到 {config.get('name') or config['model']} 完成解析。",
                )
            public_meta = _public_meta(meta, attempts, public_chain)
            public_meta.update(
                {
                    "analysis_mode": "single",
                    "segment_plan": None,
                    "segment_states": [],
                }
            )
            return data, warnings, public_meta
        except ModelError as exc:
            attempts.append(
                _attempt_record(index, config, success=False, started=started, exc=exc)
            )
            if exc.kind == "output_limit":
                # The single call still truncates after the automatic budget
                # escalation: switch to segmented mode with the escalated
                # budget (spec 2.4 runtime fallback).
                escalated = min(
                    int(config["model_max_tokens"] or 0),
                    max(256, int(config.get("max_tokens") or plan.call_budget)),
                )
                conversion_warning = (
                    f"单次调用在自动提升输出预算后仍被截断，已自动转为分段解析"
                    f"（每段预算 {escalated}）。"
                )
                return run_segmented_analysis(
                    text,
                    chain,
                    call_budget=escalated,
                    title_hint=title_hint,
                    source_hint=source_hint,
                    focus=focus,
                    exercise_count=exercise_count,
                    exercise_level=exercise_level,
                    focus_ids=focus_ids,
                    depth=depth,
                    learner_description=learner_description,
                    normalize_level=normalize_level,
                    public_chain=public_chain,
                    prior_attempts=attempts,
                    extra_warnings=[conversion_warning],
                    run_with_model=_analyze_with_model,
                    progress_callback=progress_callback,
                    checkpoint_dir=checkpoint_dir,
                    cancel_check=cancel_check,
                    max_parallel_segments=max_parallel_segments,
                )
            can_fallback = (
                index + 1 < len(chain)
                and config.get("allow_fallback", True) is not False
                and exc.fallback_allowed
            )
            if can_fallback:
                continue
            aggregate_usage = _aggregate_usage(attempts)
            message = str(exc)
            if exc.kind == "auth":
                message = f"模型认证失败，已停止自动降级以避免继续产生费用。{message}"
            elif index + 1 >= len(chain) and len(attempts) > 1:
                message = f"完整模型链均失败。最后一次错误：{message}"
            elif not exc.fallback_allowed:
                message = f"错误类型 {exc.kind} 不允许自动降级。{message}"
            raise ModelError(
                message,
                exc.status,
                _attempt_diagnostics(attempts, exc),
                kind=exc.kind,
                usage=aggregate_usage,
                calls=sum(int(item.get("calls", 0)) for item in attempts),
                model_attempts=attempts,
            ) from exc
    raise ModelError("模型链没有可执行的模型。", 400, kind="config")


JUDGE_SYSTEM_PROMPT = r"""
You are an experienced English writing examiner grading one free-response
answer from a Chinese learner of English. Grade strictly but fairly against
the rubric of the question. Return exactly one raw JSON object with this
shape:

{
  "score": 0.0,
  "feedback": "short Chinese feedback with the key reasons",
  "correct": false
}

`score` is a float from 0.0 to 1.0 where 1.0 is a fully correct, idiomatic
response. `correct` is true when score >= 0.6. Ignore minor spelling slips.
Focus on task completion, meaning, vocabulary choice, and grammar.
""".strip()


def judge_free_answer(
    question: dict,
    answer_text: str,
    api_config: Any,
    *,
    fallback_limit: int = 0,
) -> dict:
    """Grade one open-ended answer with a user-configured model.

    Returns ``{"score": float, "feedback": str, "correct": bool}``. Raises
    :class:`ModelError` when grading fails; callers treat a failure as "do not
    score this answer" without blocking the practice.
    """
    chain = normalize_model_chain(
        api_config,
        fallback_limit=fallback_limit,
        max_attempts=1,
    )
    config = chain[0]
    question_type = _text(question.get("type") or "writing")
    prompt_cn = _text(question.get("prompt_cn") or "")
    prompt_en = _text(question.get("prompt_en") or "")
    reference = _text(question.get("answer_en") or question.get("answer") or "")
    rubric = _text(question.get("rubric") or "")
    user_message = (
        f"Question type: {question_type}\n"
        f"Task (Chinese): {prompt_cn}\n"
        f"Task (English): {prompt_en}\n"
        + (f"Rubric: {rubric}\n" if rubric else "")
        + (f"Reference response: {reference}\n" if reference else "")
        + f"\nLearner answer:\n{answer_text.strip()}\n\n"
        "Return only the JSON object."
    )
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]
    result = _coerce_call_result(call_model(config, messages, json_mode=True), messages)
    try:
        parsed = extract_json_object(result["text"])
    except ModelError as exc:
        raise ModelError(
            f"判分模型未返回有效 JSON：{exc}",
            422,
            _response_diagnostic(result["text"]),
            kind="json",
            raw_response=result["text"],
        ) from exc
    score = max(0.0, min(1.0, float(parsed.get("score") or 0.0)))
    feedback = _text(parsed.get("feedback") or "")
    correct = bool(parsed.get("correct")) or score >= 0.6
    return {
        "score": round(score, 4),
        "feedback": feedback,
        "correct": correct,
        "usage": result.get("usage", empty_usage(reported=False)),
        "calls": int(result.get("calls") or 1),
    }


def _response_diagnostic(text: str, label: str = "模型原始返回") -> str:
    value = str(text or "").strip()
    if len(value) > 60000:
        value = value[:60000] + "\n\n[响应过长，后续内容已截断]"
    return f"{label}\n{value or '[空响应]'}"
