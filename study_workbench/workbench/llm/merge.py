"""Merge per-segment results into one study JSON (spec 2.8-2.9).

Pure data merge (paragraphs, exercises, vocab summary, optional ``sections``)
plus the one-shot meta synthesis call with a local fallback, so a huge JSON
can always be produced even when the synthesis model call fails. This module
also hosts the segmented execution pipeline (spec 2.7/2.10): per-segment
calls, checkpoint reuse, sticky model downgrade, and the final validation.
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from workbench.core.common import (
    empty_usage,
    list_value as _as_list,
    strict_text_value as _text,
)
from workbench.core.persistence import atomic_write_json
from workbench.core.validation import validate_study_fields
from workbench.llm.errors import ModelError
from workbench.llm.normalize import assign_exercise_paragraphs, extract_json_object, normalize_study
from workbench.llm.prompts import PROMPT_VERSION
from workbench.llm.segment import (
    MAX_SEGMENT_SPLIT_DEPTH,
    MIN_SPLIT_SEGMENT_WORDS,
    Segment,
    plan_segments,
    word_count as _word_count,
)
from workbench.llm.segment_prompts import (
    META_SYNTHESIS_SYSTEM_PROMPT,
    SEGMENT_SYSTEM_PROMPT,
    build_meta_synthesis_user_message,
    build_segment_user_message,
    build_translate_missing_user_message,
    translate_missing_system_prompt,
)
from workbench.llm.transport import _coerce_call_result, call_model
from workbench.llm.usage import _aggregate_usage, _merge_usage, usage_cost

META_SYNTHESIS_MAX_TOKENS = 4_000
META_FALLBACK_WARNING = "全文概览生成失败，已使用分段摘要拼接"
FALLBACK_READING_QUESTION = "阅读全文后，请概括文章的整体论证结构、核心结论与值得学习的语言点。"


def fallback_meta(
    segment_infos: list[dict[str, Any]],
    *,
    title_hint: str = "",
    source_hint: str = "",
) -> tuple[dict, str]:
    """Local meta fallback: first-five summaries + a fixed reading question."""
    argument_map: list[dict] = []
    for number, info in enumerate(segment_infos[:5], start=1):
        summary = _text(info.get("segment_summary") or "").strip()
        if not summary:
            continue
        argument_map.append({"label": f"要点 {number}", "text": summary[:200]})
    title = _text(title_hint or "").strip()
    if not title:
        for info in segment_infos:
            summary = _text(info.get("segment_summary") or "").strip()
            if summary:
                title = summary[:60]
                break
        if not title:
            title = "未命名精读"
    meta = {
        "title_en": title,
        "title_cn": title,
        "source": _text(source_hint or "").strip(),
        "difficulty": "外刊进阶 / C1",
        "category": "综合外刊",
        "background": "",
        "reading_question": FALLBACK_READING_QUESTION,
        "argument_map": argument_map,
    }
    return meta, ""


def synthesize_meta(
    segment_infos: list[dict[str, Any]],
    *,
    title_hint: str = "",
    source_hint: str = "",
    config: dict,
) -> tuple[dict, str, dict, int]:
    """One small call synthesizing ``meta`` + ``vocab_summary.notes`` (spec 2.9).

    Raises :class:`ModelError` when the call or its JSON fails; callers then
    use :func:`fallback_meta`.
    """
    messages = [
        {"role": "system", "content": META_SYNTHESIS_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": build_meta_synthesis_user_message(
                segment_infos,
                title_hint=title_hint,
                source_hint=source_hint,
            ),
        },
    ]
    result = _coerce_call_result(
        call_model(
            config,
            messages,
            max_tokens=min(int(config["model_max_tokens"]), META_SYNTHESIS_MAX_TOKENS),
            json_mode=True,
        ),
        messages,
    )
    parsed = extract_json_object(result["text"])
    meta = parsed.get("meta") if isinstance(parsed.get("meta"), dict) else {}
    vocab = parsed.get("vocab_summary") if isinstance(parsed.get("vocab_summary"), dict) else {}
    if not isinstance(meta, dict) or not meta:
        raise ModelError("元信息合成返回为空。", 422, kind="json")
    notes = _text(vocab.get("notes"))
    return dict(meta), notes, copy.deepcopy(result["usage"]), int(result.get("calls") or 1)


def _dedupe_extra_items(items: Any) -> list[dict]:
    seen: set[str] = set()
    kept: list[dict] = []
    for item in _as_list(items):
        if not isinstance(item, dict):
            continue
        key = _text(item.get("term")).casefold()
        if key in seen:
            continue
        seen.add(key)
        kept.append(copy.deepcopy(item))
    return kept


def build_sections(segment_infos: list[dict[str, Any]]) -> list[dict]:
    """Chapter index from segment titles: ``[{"title", "start", "end"}]``.

    When the model found no real headings at all, a multi-segment study still
    gets one synthetic chapter per segment (第一章、第二章 …) so the reading
    view keeps its novel-like chapter selector for long pasted texts.
    """
    sections: list[dict] = []
    for info in segment_infos:
        title = _text(info.get("section_title") or "").strip()
        if not title:
            continue
        if sections and sections[-1]["title"] == title:
            sections[-1]["end"] = int(info.get("end") or sections[-1]["end"])
            continue
        sections.append(
            {
                "title": title,
                "start": int(info.get("start") or 1),
                "end": int(info.get("end") or info.get("start") or 1),
            }
        )
    if not sections and len(segment_infos) > 1:
        for number, info in enumerate(segment_infos, start=1):
            sections.append(
                {
                    "title": f"Chapter {number}",
                    "start": int(info.get("start") or 1),
                    "end": int(info.get("end") or info.get("start") or 1),
                }
            )
    return sections


def merge_segments(
    results: list[dict[str, Any]],
    *,
    meta: dict,
    vocab_notes: str,
) -> tuple[dict, list[str]]:
    """Concatenate segment results into one merged study JSON.

    ``results`` entries carry the normalized segment ``data`` (paragraphs,
    exercises, vocab_summary, segment_summary, key_terms). Paragraph indices
    are renumbered 1..M; top-level exercises are reassigned to paragraphs on
    the merged text (spec 2.8).
    """
    merged_paragraphs: list[dict] = []
    merged_exercises: list[dict] = []
    extra_items: list[dict] = []
    warnings: list[str] = []
    segment_infos: list[dict[str, Any]] = []
    for entry in results:
        data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
        paragraphs = _as_list(data.get("paragraphs"))
        start = len(merged_paragraphs) + 1
        for paragraph in paragraphs:
            para = copy.deepcopy(paragraph)
            para["index"] = len(merged_paragraphs) + 1
            merged_paragraphs.append(para)
        end = len(merged_paragraphs)
        for exercise in _as_list(data.get("exercises")):
            merged_exercises.append(copy.deepcopy(exercise))
        summary = data.get("vocab_summary") if isinstance(data.get("vocab_summary"), dict) else {}
        for item in _as_list(summary.get("extra_items")):
            extra_items.append(item)
        for warning in entry.get("warnings") or []:
            warnings.append(f"[第 {int(entry.get('index') or 0) + 1}/{len(results)} 段] {warning}")
        segment_infos.append(
            {
                "index": int(entry.get("index") or 0) + 1,
                "total": len(results),
                "section_title": entry.get("section_title") or "",
                "start": start,
                "end": end,
                "segment_summary": entry.get("segment_summary") or "",
                "key_terms": entry.get("key_terms") or [],
            }
        )
    merged = {
        "meta": copy.deepcopy(meta),
        "paragraphs": merged_paragraphs,
        "exercises": merged_exercises,
        "vocab_summary": {
            "notes": _text(vocab_notes or ""),
            "extra_items": _dedupe_extra_items(extra_items),
        },
        "sections": build_sections(segment_infos),
    }
    assign_exercise_paragraphs(merged)
    return merged, warnings


def finalize_study(
    merged: dict,
    *,
    exercise_level: str | None = None,
    prefix_warnings: list[str] | None = None,
) -> tuple[dict, list[str]]:
    """Validate and normalize the merged document (spec 2.8 step 6)."""
    issues = validate_study_fields(merged)
    if issues:
        non_repairable = [issue for issue in issues if not issue.get("repairable", True)]
        if non_repairable:
            raise ModelError(
                "汇总后的精读 JSON 含无法修复的字段："
                + "；".join(issue["message"] for issue in non_repairable[:8]),
                422,
                json.dumps({"issues": non_repairable}, ensure_ascii=False)[:60000],
                kind="validation",
            )
    data, warnings = normalize_study(merged, exercise_level=exercise_level)
    combined = list(prefix_warnings or [])
    combined.extend(warnings)
    return data, list(dict.fromkeys(combined))


class AnalysisCancelled(RuntimeError):
    """Raised when a running segmented job is cancelled between segments."""

    def __init__(self, completed: int = 0, total: int = 0):
        super().__init__("任务已取消。")
        self.completed = completed
        self.total = total


class SegmentCheckpointFiles:
    """Minimal plan/segment checkpoint IO used by the segmented runner.

    File layout mirrors ``workbench/jobs/checkpoints.py`` (``plan.json`` +
    ``seg-0001.json``) but lives here so ``workbench.llm`` keeps its
    ``core``-only dependency direction.
    """

    PLAN_FILENAME = "plan.json"

    def __init__(self, directory: Any):
        self.dir = Path(directory) if directory else None

    @property
    def enabled(self) -> bool:
        return self.dir is not None

    @staticmethod
    def segment_filename(index: int) -> str:
        return f"seg-{int(index) + 1:04d}.json"

    def load_plan(self) -> dict | None:
        if not self.enabled:
            return None
        path = self.dir / self.PLAN_FILENAME
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def save_plan(self, plan_hash: str, plan_overview: dict, blocks: list[str]) -> None:
        if not self.enabled:
            return
        atomic_write_json(
            self.dir / self.PLAN_FILENAME,
            {
                "plan_hash": plan_hash,
                "plan": plan_overview,
                "blocks": blocks,
            },
        )

    def read_segment(self, index: int) -> dict | None:
        if not self.enabled:
            return None
        try:
            value = json.loads(
                (self.dir / self.segment_filename(index)).read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def write_segment(self, index: int, result: dict) -> None:
        if not self.enabled:
            return
        atomic_write_json(self.dir / self.segment_filename(index), result)


def _attempt_record(
    index: int,
    config: dict,
    *,
    success: bool,
    started: float,
    exc: ModelError | None = None,
    meta: dict | None = None,
) -> dict:
    duration_ms = int((time.monotonic() - started) * 1000)
    record: dict[str, Any] = {
        "attempt": index + 1,
        "model_id": config["model_id"],
        "model_name": config.get("name") or config["model"],
        "model": config["model"],
        "fallback_priority": config["fallback_priority"],
        "success": success,
        "error_type": "",
        "error": "",
        "duration_ms": duration_ms,
    }
    if success and meta:
        record.update(
            {
                "calls": meta["calls"],
                "usage": meta["usage"],
                "estimated_cost": meta["estimated_cost"],
                "currency": meta["currency"],
            }
        )
    if exc is not None:
        record.update(
            {
                "error_type": exc.kind,
                "error": str(exc),
                "calls": exc.calls,
                "usage": exc.usage,
                "estimated_cost": usage_cost(exc.usage, config),
                "currency": config["currency"],
                "details": exc.details,
                "raw_response": exc.raw_response,
            }
        )
    return record


class _SegmentChainState:
    """Sticky per-segment model downgrade across worker threads (spec 2.10)."""

    def __init__(self, chain: list[dict]):
        self.chain = chain
        self.active = 0
        self.lock = threading.Lock()

    def current_config(self) -> tuple[int, dict]:
        with self.lock:
            index = self.active
        return index, copy.deepcopy(self.chain[index])

    def downgrade(self, failed_index: int, allowed: bool) -> bool:
        with self.lock:
            if failed_index != self.active:
                # Another thread already moved the chain forward: retry with it.
                return self.active > failed_index
            if not allowed or self.active + 1 >= len(self.chain):
                return False
            self.active += 1
            return True


def _normalized_block(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def align_en_to_source(
    blocks: list[str],
    data: dict,
    missing_holder: dict[int, str],
    warnings: list[str],
) -> dict:
    """Force ``paragraphs[].en`` to the local source blocks (spec 2.7).

    Equal counts overwrite ``en`` directly (with a warning when the model's
    text differed). Mismatched counts align the two lists with
    ``difflib.SequenceMatcher`` on word sequences: unmatched model paragraphs
    merge into the closest block, and blocks without a model paragraph become
    ``cn = ""`` paragraphs recorded in ``missing_holder`` for the backfill
    translation call.
    """
    paragraphs = data.get("paragraphs")
    if not isinstance(paragraphs, list):
        paragraphs = []
    if len(paragraphs) == len(blocks):
        for index, block in enumerate(blocks):
            paragraph = paragraphs[index]
            if not isinstance(paragraph, dict):
                paragraph = paragraphs[index] = {}
            if _normalized_block(paragraph.get("en")) != _normalized_block(block):
                warnings.append(
                    f"第 {index + 1} 段的英文原文与源块不一致，已以本地原文为准。"
                )
            paragraph["en"] = block
            paragraph["index"] = index + 1
        return data

    def tokens(value: Any) -> list[str]:
        return re.findall(r"[a-z0-9']+", str(value or "").casefold())

    block_tokens = [tokens(block) for block in blocks]
    para_tokens = [tokens(paragraph.get("en")) for paragraph in paragraphs]
    assigned: dict[int, int] = {}
    taken: set[int] = set()
    for block_index, block_words in enumerate(block_tokens):
        best: int | None = None
        best_ratio = 0.0
        for para_index, para_words in enumerate(para_tokens):
            if para_index in taken:
                continue
            ratio = difflib.SequenceMatcher(None, block_words, para_words).ratio()
            if ratio > best_ratio:
                best, best_ratio = para_index, ratio
        if best is not None and best_ratio >= 0.2:
            assigned[block_index] = best
            taken.add(best)
    rebuilt: list[dict] = []
    for block_index, block in enumerate(blocks):
        if block_index in assigned:
            paragraph = copy.deepcopy(paragraphs[assigned[block_index]])
            if _normalized_block(paragraph.get("en")) != _normalized_block(block):
                warnings.append(
                    f"第 {block_index + 1} 段的英文原文与源块不一致，已以本地原文为准。"
                )
            paragraph["en"] = block
        else:
            missing_holder[block_index] = block
            paragraph = {
                "index": 0,
                "topic": "",
                "reading_note": "",
                "en": block,
                "cn": "",
                "vocab": [],
                "short_sentences": [],
                "grammar": [],
                "exercises": [],
                "c2e_practice": [],
            }
        paragraph["index"] = block_index + 1
        rebuilt.append(paragraph)
    for para_index, paragraph in enumerate(paragraphs):
        if para_index in taken or not isinstance(paragraph, dict):
            continue
        best_index = 0
        best_ratio = 0.0
        for block_index, block_words in enumerate(block_tokens):
            ratio = difflib.SequenceMatcher(None, tokens(paragraph.get("en")), block_words).ratio()
            if ratio > best_ratio:
                best_index, best_ratio = block_index, ratio
        target = rebuilt[best_index] if rebuilt else {}
        for key in ("vocab", "exercises", "short_sentences", "grammar"):
            target[key] = list(target.get(key) or []) + list(paragraph.get(key) or [])
        warnings.append("模型多返回了一个段落，其内容已并入最接近的源块。")
    data["paragraphs"] = rebuilt
    return data


def _wrap_segment_payload(segment: Segment, data: dict) -> dict:
    return {
        "meta": {
            "title_en": f"Segment {segment.index + 1}",
            "title_cn": f"第 {segment.index + 1} 段",
        },
        "paragraphs": data.get("paragraphs"),
        "exercises": data.get("exercises"),
        "vocab_summary": data.get("vocab_summary"),
        "segment_summary": data.get("segment_summary"),
        "key_terms": data.get("key_terms"),
    }


def _translate_missing_paragraphs(
    config: dict,
    missing: dict[int, str],
) -> tuple[dict[int, str], dict, int]:
    """One small call backfilling translations for aligned-but-missing blocks."""
    entries = [
        {"index": index, "text": text} for index, text in sorted(missing.items())
    ]
    if not entries:
        return {}, empty_usage(reported=False), 0
    messages = [
        {"role": "system", "content": translate_missing_system_prompt()},
        {
            "role": "user",
            "content": build_translate_missing_user_message(entries),
        },
    ]
    budget = min(
        int(config["model_max_tokens"]),
        max(600, 200 * len(entries) + 400),
    )
    result = _coerce_call_result(
        call_model(config, messages, max_tokens=budget, json_mode=True),
        messages,
    )
    parsed = extract_json_object(result["text"])
    translations: dict[int, str] = {}
    rows = parsed.get("translations") if isinstance(parsed.get("translations"), list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            index = int(row.get("index"))
        except (TypeError, ValueError):
            continue
        cn = _text(row.get("cn") or "").strip()
        if cn and index in missing:
            translations[index] = cn
    return translations, copy.deepcopy(result["usage"]), int(result.get("calls") or 1)


def _segment_word_count(blocks: list[str]) -> int:
    return sum(_word_count(block) for block in blocks)


def _halve_segment(segment: Segment) -> tuple[Segment, Segment]:
    """Split one segment into two halves for the recursive output_limit retry."""
    blocks = list(segment.blocks)
    if len(blocks) > 1:
        target = segment.word_count // 2
        accumulated = 0
        split_at = 1
        for index, block in enumerate(blocks):
            accumulated += _segment_word_count([block])
            if accumulated >= target and index + 1 < len(blocks):
                split_at = index + 1
                break
        left_blocks, right_blocks = blocks[:split_at], blocks[split_at:]
    else:
        words = (blocks[0] if blocks else "").split()
        middle = max(1, len(words) // 2)
        left_blocks = [" ".join(words[:middle])]
        right_blocks = [" ".join(words[middle:])]
    quota = segment.exercise_quota
    if quota is None:
        left_quota = right_quota = None
    else:
        left_quota = max(1, quota // 2) if quota > 1 else quota
        right_quota = quota - left_quota if quota else 0
    left = Segment(
        index=segment.index,
        blocks=left_blocks,
        word_count=_segment_word_count(left_blocks),
        section_title=segment.section_title,
        exercise_quota=left_quota,
    )
    right = Segment(
        index=segment.index,
        blocks=right_blocks,
        word_count=_segment_word_count(right_blocks),
        section_title=segment.section_title,
        exercise_quota=right_quota,
    )
    return left, right


def _merge_half_results(first: dict, second: dict) -> dict:
    first_data = first.get("data") if isinstance(first.get("data"), dict) else {}
    second_data = second.get("data") if isinstance(second.get("data"), dict) else {}
    paragraphs = list(first_data.get("paragraphs") or []) + list(
        second_data.get("paragraphs") or []
    )
    for number, paragraph in enumerate(paragraphs, start=1):
        if isinstance(paragraph, dict):
            paragraph["index"] = number
    extra = list(
        (first_data.get("vocab_summary") or {}).get("extra_items") or []
    ) + list((second_data.get("vocab_summary") or {}).get("extra_items") or [])
    summary = " ".join(
        value
        for value in (
            str(first.get("segment_summary") or "").strip(),
            str(second.get("segment_summary") or "").strip(),
        )
        if value
    )
    key_terms: list[str] = []
    for entry in (first, second):
        for term in entry.get("key_terms") or []:
            value = str(term).strip()
            if value and value.casefold() not in {item.casefold() for item in key_terms}:
                key_terms.append(value)
    return {
        "index": first.get("index"),
        "data": {
            "paragraphs": paragraphs,
            "exercises": list(first_data.get("exercises") or [])
            + list(second_data.get("exercises") or []),
            "vocab_summary": {"notes": "", "extra_items": extra},
        },
        "segment_summary": summary[:400],
        "key_terms": key_terms[:8],
        "warnings": list(first.get("warnings") or [])
        + list(second.get("warnings") or []),
        "usage": _merge_usage(
            copy.deepcopy(first.get("usage") or empty_usage()),
            second.get("usage") or empty_usage(),
        ),
        "calls": int(first.get("calls") or 0) + int(second.get("calls") or 0),
        "model": second.get("model") or first.get("model") or "",
        "api_mode": second.get("api_mode") or first.get("api_mode") or "chat",
        "currency": second.get("currency") or first.get("currency") or "USD",
        "duration_ms": int(first.get("duration_ms") or 0)
        + int(second.get("duration_ms") or 0),
        "attempts": list(first.get("attempts") or [])
        + list(second.get("attempts") or []),
    }


def _segment_state_record(result: dict, index: int) -> dict:
    paragraphs = list(
        (result.get("data") or {}).get("paragraphs") or []
    )
    words = sum(_word_count(_text(paragraph.get("en"))) for paragraph in paragraphs if isinstance(paragraph, dict))
    record: dict[str, Any] = {
        "index": index,
        "status": "completed",
        "model": result.get("model") or "",
        "calls": int(result.get("calls") or 0),
        "usage": copy.deepcopy(result.get("usage") or empty_usage()),
        "duration_ms": int(result.get("duration_ms") or 0),
        "warnings": list(result.get("warnings") or []),
        "paragraphs": len(paragraphs),
        "words": words,
    }
    if result.get("_reused"):
        record["reused"] = True
    return record


def _attempt_diagnostics(attempts: list[dict], final_error: ModelError) -> str:
    sections = []
    for attempt in attempts:
        lines = [
            f"模型尝试 {attempt['attempt']}：{attempt.get('model_name') or attempt.get('model')}",
            f"错误类型：{attempt.get('error_type', '')}",
            attempt.get("error", ""),
        ]
        raw = attempt.get("raw_response") or attempt.get("details") or ""
        if raw:
            lines.append(raw[:60000])
        sections.append("\n".join(line for line in lines if line))
    if final_error.details and final_error.details not in "\n".join(sections):
        sections.append(f"最终错误\n{final_error.details}")
    return "\n\n".join(sections)


def run_segmented_analysis(
    text: str,
    chain: list[dict],
    *,
    call_budget: int,
    title_hint: str,
    source_hint: str,
    focus: str,
    exercise_count: int | None,
    exercise_level: str,
    focus_ids: list[str],
    depth: str,
    learner_description: str,
    normalize_level: str | None,
    public_chain: list[dict],
    prior_attempts: list[dict] | None,
    extra_warnings: list[str] | None,
    run_with_model: Any,
    progress_callback: Any = None,
    checkpoint_dir: Any = None,
    cancel_check: Any = None,
    max_parallel_segments: int = 1,
) -> tuple[dict, list[str], dict]:
    """Execute one segment per call and merge everything (spec 2.3/2.7/2.10).

    ``run_with_model(config, messages, exercise_level=..., preprocess=...)``
    is the injected model-call entry point (``_analyze_with_model``), keeping
    the dependency direction one-way.
    """
    primary = chain[0]
    context_window = int(primary.get("context_window") or 0)
    plan = plan_segments(
        text,
        call_budget,
        exercise_count,
        exercise_level,
        depth,
        focus_ids,
        PROMPT_VERSION,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        learner_description=learner_description,
        context_window=context_window,
    )
    total = len(plan.segments)
    checkpoints = SegmentCheckpointFiles(checkpoint_dir)
    stored = checkpoints.load_plan() if checkpoints.enabled else None
    resumable = bool(stored) and str(stored.get("plan_hash") or "") == plan.plan_hash
    if checkpoints.enabled:
        checkpoints.save_plan(
            plan.plan_hash,
            {
                "total": total,
                "call_budget": plan.call_budget,
                "safe_budget": plan.safe_budget,
                "reason": plan.reason,
            },
            [block for seg in plan.segments for block in seg.blocks],
        )
    state = _SegmentChainState(chain)
    all_warnings: list[str] = list(plan.warnings or [])
    if extra_warnings:
        all_warnings = extra_warnings + all_warnings
    if prior_attempts:
        for attempt in prior_attempts:
            if not attempt.get("success"):
                all_warnings.append(
                    f"单次解析尝试失败（{attempt.get('model_name') or ''}），已转入分段模式。"
                )
    results: dict[int, dict] = {}
    segment_states: list[dict] = []
    completed = 0
    reused = 0
    workers = max(1, min(3, int(max_parallel_segments or 1)))
    progress_lock = threading.Lock()

    def emit_progress() -> None:
        if not progress_callback:
            return
        with progress_lock:
            try:
                progress_callback(
                    "segment",
                    {
                        "completed": completed,
                        "total": total,
                        "reused": reused,
                        "running": max(0, min(workers, total - completed)),
                    },
                )
            except Exception:
                pass

    def check_cancelled() -> None:
        if cancel_check:
            try:
                if cancel_check():
                    raise AnalysisCancelled(completed, total)
            except AnalysisCancelled as cancelled:
                cancelled.segment_states = list(segment_states)
                raise
            except Exception:
                pass

    def execute_one(
        segment: Segment,
        previous_summary: str | None = None,
        split_depth: int = 0,
        persist: bool = True,
    ) -> dict:
        check_cancelled()
        cached = checkpoints.read_segment(segment.index) if resumable else None
        if cached:
            cached["_reused"] = True
            return cached
        user_message = build_segment_user_message(
            segment_index=segment.index,
            total_segments=total,
            word_count=segment.word_count,
            section_title=segment.section_title,
            previous_summary=previous_summary,
            analysis_depth=depth,
            exercise_quota=segment.exercise_quota,
            exercise_level=exercise_level,
            focus_presets=focus_ids,
            focus=focus,
            title_hint=title_hint,
            source_hint=source_hint,
            blocks=segment.blocks,
        )
        messages = [
            {"role": "system", "content": SEGMENT_SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]
        missing: dict[int, str] = {}
        segment_warnings: list[str] = []

        def preprocess(data: dict) -> dict:
            wrapped = _wrap_segment_payload(segment, data)
            return align_en_to_source(segment.blocks, wrapped, missing, segment_warnings)

        started = time.monotonic()
        attempts: list[dict] = []
        data = None
        meta = None
        warnings: list[str] = []
        active_config: dict | None = None
        last_error: ModelError | None = None
        for round_index in range(len(state.chain) + 1):
            model_index, config = state.current_config()
            started_round = time.monotonic()
            runtime_config = copy.deepcopy(config)
            runtime_config["_segment_call"] = True
            try:
                data, warnings, meta = run_with_model(
                    runtime_config,
                    messages,
                    exercise_level=normalize_level,
                    preprocess=preprocess,
                )
                active_config = runtime_config
                attempts.append(
                    _attempt_record(
                        len(attempts),
                        config,
                        success=True,
                        started=started_round,
                        meta=meta,
                    )
                )
                break
            except ModelError as exc:
                attempts.append(
                    _attempt_record(
                        len(attempts),
                        config,
                        success=False,
                        started=started_round,
                        exc=exc,
                    )
                )
                last_error = exc
                if exc.kind in {"output_limit", "validation"}:
                    break
                allowed = exc.fallback_allowed and config.get("allow_fallback", True) is not False
                if not state.downgrade(model_index, allowed):
                    break
        if data is None or meta is None or active_config is None:
            if (
                last_error is not None
                and last_error.kind in {"output_limit", "validation"}
                and split_depth < MAX_SEGMENT_SPLIT_DEPTH
                and segment.word_count > MIN_SPLIT_SEGMENT_WORDS
            ):
                left, right = _halve_segment(segment)
                reason = (
                    "输出仍超出预算"
                    if last_error.kind == "output_limit"
                    else "解析结果未通过校验"
                )
                all_warnings.append(
                    f"第 {segment.index + 1} 段{reason}，已对半再切后重试"
                    f"（第 {split_depth + 1} 次细分）。"
                )
                first_half = execute_one(
                    left, previous_summary, split_depth + 1, persist=False
                )
                second_half = execute_one(
                    right,
                    first_half.get("segment_summary"),
                    split_depth + 1,
                    persist=False,
                )
                merged_result = _merge_half_results(first_half, second_half)
                if persist:
                    checkpoints.write_segment(segment.index, merged_result)
                return merged_result
            assert last_error is not None
            message = str(last_error)
            if last_error.kind == "auth":
                message = f"模型认证失败，已停止自动降级以避免继续产生费用。{message}"
            elif len(attempts) > 1 and not last_error.fallback_allowed:
                message = f"错误类型 {last_error.kind} 不允许自动降级。{message}"
            segment_states.append(
                {
                    "index": segment.index,
                    "status": "failed",
                    "model": "",
                    "calls": sum(int(item.get("calls", 0)) for item in attempts),
                    "usage": _aggregate_usage(attempts),
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "warnings": [],
                    "paragraphs": len(segment.blocks),
                    "words": segment.word_count,
                    "error": message,
                }
            )
            error = ModelError(
                f"第 {segment.index + 1} 段解析失败：{message}",
                last_error.status,
                _attempt_diagnostics(attempts, last_error),
                kind=last_error.kind,
                usage=_aggregate_usage(attempts),
                calls=sum(int(item.get("calls", 0)) for item in attempts),
                model_attempts=attempts,
            )
            error.segment_states = list(segment_states)
            raise error from last_error
        duration_ms = int((time.monotonic() - started) * 1000)
        translations: dict[int, str] = {}
        if missing:
            try:
                translations, translate_usage, translate_calls = _translate_missing_paragraphs(
                    active_config, missing
                )
                if translate_usage and translate_usage.get("total_tokens"):
                    _merge_usage(meta["usage"], translate_usage)
                    meta["calls"] = int(meta.get("calls") or 0) + translate_calls
                    if attempts and attempts[-1].get("success"):
                        attempts[-1]["usage"] = copy.deepcopy(meta["usage"])
                        attempts[-1]["calls"] = meta["calls"]
            except ModelError:
                translations = {}
        for paragraph_index in missing:
            if paragraph_index in translations:
                continue
            segment_warnings.append(
                f"第 {paragraph_index + 1} 段译文补译失败，保留空译文。"
            )
        paragraph_list = data.get("paragraphs")
        if isinstance(paragraph_list, list):
            for paragraph_index in missing:
                if (
                    paragraph_index < len(paragraph_list)
                    and isinstance(paragraph_list[paragraph_index], dict)
                    and paragraph_index in translations
                ):
                    paragraph_list[paragraph_index]["cn"] = translations[paragraph_index]
        segment_summary = _text(data.get("segment_summary") or "")
        key_terms = [
            _text(term) for term in (data.get("key_terms") or []) if _text(term)
        ][:8]
        data.pop("meta", None)
        data.pop("segment_summary", None)
        data.pop("key_terms", None)
        result = {
            "index": segment.index,
            "section_title": segment.section_title,
            "data": {
                "paragraphs": data.get("paragraphs") or [],
                "exercises": data.get("exercises") or [],
                "vocab_summary": data.get("vocab_summary") or {"notes": "", "extra_items": []},
            },
            "warnings": list(dict.fromkeys(segment_warnings + warnings)),
            "segment_summary": segment_summary,
            "key_terms": key_terms,
            "model": meta["model"],
            "api_mode": meta["api_mode"],
            "currency": meta["currency"],
            "usage": copy.deepcopy(meta["usage"]),
            "calls": int(meta.get("calls") or 0),
            "duration_ms": duration_ms,
            "attempts": [
                {key: value for key, value in attempt.items() if key not in {"details", "raw_response"}}
                for attempt in attempts
            ],
            "cost": meta.get("estimated_cost") or 0,
        }
        if persist:
            checkpoints.write_segment(segment.index, result)
        return result

    if workers == 1:
        previous_summary: str | None = None
        for segment in plan.segments:
            check_cancelled()
            result = execute_one(segment, previous_summary)
            results[segment.index] = result
            completed += 1
            if result.get("_reused"):
                reused += 1
            previous_summary = result.get("segment_summary")
            segment_states.append(_segment_state_record(result, segment.index))
            emit_progress()
    else:
        executor = ThreadPoolExecutor(max_workers=workers)
        try:
            pending: dict[Any, int] = {}
            next_index = 0

            def fill() -> None:
                nonlocal next_index
                while next_index < total and len(pending) < workers:
                    index = next_index
                    previous = results.get(index - 1)
                    previous_summary = (
                        previous.get("segment_summary") if previous else None
                    )
                    future = executor.submit(
                        execute_one, plan.segments[index], previous_summary
                    )
                    pending[future] = index
                    next_index += 1

            fill()
            while pending:
                done, _pending = wait(list(pending), return_when=FIRST_COMPLETED)
                for future in done:
                    index = pending.pop(future)
                    result = future.result()
                    results[index] = result
                    completed += 1
                    if result.get("_reused"):
                        reused += 1
                    segment_states.append(_segment_state_record(result, index))
                    emit_progress()
                    check_cancelled()
                fill()
        finally:
            executor.shutdown(wait=True)

    if progress_callback:
        try:
            progress_callback("meta", {"completed": total, "total": total})
        except Exception:
            pass
    check_cancelled()
    infos: list[dict[str, Any]] = []
    running_paragraph = 1
    for index in range(total):
        result = results[index]
        paragraph_count = len(result.get("data", {}).get("paragraphs") or [])
        infos.append(
            {
                "index": index + 1,
                "total": total,
                "section_title": result.get("section_title") or "",
                "start": running_paragraph,
                "end": running_paragraph + paragraph_count - 1,
                "segment_summary": result.get("segment_summary") or "",
                "key_terms": result.get("key_terms") or [],
            }
        )
        running_paragraph += paragraph_count
    _model_index, meta_config = state.current_config()
    meta_usage = empty_usage(reported=False)
    meta_calls = 0
    try:
        meta_dict, vocab_notes, meta_usage, meta_calls = synthesize_meta(
            infos,
            title_hint=title_hint,
            source_hint=source_hint,
            config=meta_config,
        )
    except ModelError:
        meta_dict, vocab_notes = fallback_meta(
            infos,
            title_hint=title_hint,
            source_hint=source_hint,
        )
        all_warnings.append(META_FALLBACK_WARNING)
    ordered_results = [results[index] for index in range(total)]
    merged, merge_warnings = merge_segments(
        ordered_results,
        meta=meta_dict,
        vocab_notes=vocab_notes,
    )
    data, final_warnings = finalize_study(
        merged,
        exercise_level=normalize_level,
        prefix_warnings=all_warnings + merge_warnings,
    )
    attempts_all: list[dict] = list(prior_attempts or [])
    fresh_usage = empty_usage(reported=False)
    fresh_usage["usage_reported"] = True
    total_calls = 0
    for result in ordered_results:
        if result.get("_reused"):
            continue
        attempts_all.extend(result.get("attempts") or [])
        _merge_usage(fresh_usage, result.get("usage") or empty_usage())
        total_calls += int(result.get("calls") or 0)
    if meta_usage and meta_usage.get("total_tokens"):
        _merge_usage(fresh_usage, meta_usage)
    total_calls += meta_calls
    active_model = chain[state.active]["model"]
    cost_by_currency: dict[str, float] = {}
    for attempt in attempts_all:
        attempt_currency = str(attempt.get("currency") or "USD")
        cost_by_currency[attempt_currency] = round(
            cost_by_currency.get(attempt_currency, 0.0)
            + float(attempt.get("estimated_cost") or 0),
            8,
        )
    public_meta: dict[str, Any] = {
        "model": active_model,
        "api_mode": chain[state.active]["api_mode"],
        "max_tokens": plan.call_budget,
        "usage": fresh_usage,
        "calls": total_calls,
        "estimated_cost": round(sum(cost_by_currency.values()), 8),
        "cost_by_currency": cost_by_currency,
        "currency": chain[state.active]["currency"],
        "model_chain": public_chain,
        "model_attempts": attempts_all,
        "attempt_count": len(attempts_all),
        "repairs": [],
        "repaired_fields": [],
        "repair_diffs": [],
        "review_repairs": False,
        "analysis_mode": "segmented",
        "segment_plan": {
            "total": total,
            "call_budget": plan.call_budget,
            "safe_budget": plan.safe_budget,
            "plan_hash": plan.plan_hash,
            "reason": plan.reason,
        },
        "segment_states": segment_states,
    }
    return data, final_warnings, public_meta
