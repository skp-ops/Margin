"""Segmentation planning for oversized articles (spec 2.4-2.5).

The planner is the single source of truth for the ``single`` / ``segmented``
decision: both :func:`workbench.llm.analyze.analyze_article` and
:func:`workbench.llm.estimate.estimate_article_request` call
:func:`plan_segments` so the task and the pre-submit estimate can never
disagree. Planning is pure and deterministic: the same text plus the same
inputs always yields the same plan hash, which is the foundation of checkpoint
resume (spec 2.10).
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any

from workbench.llm.errors import ModelError
from workbench.llm.focus import normalize_focus_presets
from workbench.llm.prompts import (
    build_system_prompt,
    build_user_prompt,
    exercise_bounds,
    normalize_analysis_depth,
    normalize_exercise_count,
    normalize_exercise_level,
)
from workbench.llm.units import _estimate_tokens

SEGMENT_SAFE_RATIO = 0.8
MAX_SEGMENTS = 240
MAX_SEGMENT_WORDS = 6_000
MIN_SEGMENT_WORDS = 150

# Per-segment output estimate coefficients (spec 2.5 step 4).
SEGMENT_OUT_PER_BLOCK_MAX = 900
SEGMENT_OUT_PER_QUOTA_MAX = 310
SEGMENT_OUT_BASE_MAX = 1_200
SEGMENT_OUT_PER_BLOCK_MIN = 420
SEGMENT_OUT_PER_QUOTA_MIN = 130
SEGMENT_OUT_BASE_MIN = 600

# Whole-article output estimate (existing formula, workbench/llm/estimate.py).
WHOLE_OUT_PER_PARAGRAPH_MAX = 900
WHOLE_OUT_PER_EXERCISE_MAX = 310
WHOLE_OUT_BASE_MAX = 6_500

_WORD_PATTERN = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")

_MARKDOWN_TITLE = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$")
_ENGLISH_CHAPTER = re.compile(r"^(chapter|part|book|section)\s+[\dIVXLC]+\b", re.IGNORECASE)
_CHINESE_CHAPTER = re.compile(r"^第[一二三四五六七八九十百零\d]+[章节篇回]")

# Sentence boundary used to split an oversized block (spec 2.5 step 6).
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Segment:
    """One planned unit of work: pre-merged source blocks plus metadata."""

    index: int
    blocks: list[str]
    word_count: int
    section_title: str = ""
    exercise_quota: int | None = None


@dataclass
class SegmentPlan:
    """The deterministic plan produced by :func:`plan_segments`."""

    mode: str  # "single" | "segmented"
    segments: list[Segment]
    call_budget: int
    safe_budget: int
    reason: str
    plan_hash: str
    warnings: list[str] = field(default_factory=list)
    whole_out_min: int = 0
    whole_out_max: int = 0
    whole_input_tokens: int = 0
    context_window: int = 0
    exercise_count: int | None = None


def word_count(text: str) -> int:
    """Count English words with the shared tokenizer convention."""
    return len(_WORD_PATTERN.findall(text or ""))


def _normalize_plan_text(text: str) -> str:
    """Deterministic text normalization for the plan hash."""
    return (text or "").strip()


def _match_title(line: str) -> str | None:
    """Return the cleaned title when a line starts a recognized heading."""
    value = line.strip()
    for pattern in (_MARKDOWN_TITLE, _ENGLISH_CHAPTER, _CHINESE_CHAPTER):
        match = pattern.match(value)
        if match:
            return value
    return None


def _split_blocks(text: str) -> list[tuple[str, str]]:
    """Split text into ``(section_title, body)`` entries.

    Titles are recognized on the first non-empty line of a blank-line-separated
    block. A title-only block switches the current section; a heading followed
    by body lines on the same block keeps the body under that section.
    """
    entries: list[tuple[str, str]] = []
    current_title = ""
    for raw in re.split(r"\n\s*\n", text or ""):
        block = raw.strip()
        if not block:
            continue
        lines = block.splitlines()
        first = lines[0].strip() if lines else ""
        title = _match_title(first) if first else None
        if title is not None and len(lines) > 1:
            body = "\n".join(line.strip() for line in lines[1:]).strip()
            current_title = title
            if body:
                entries.append((current_title, body))
        elif title is not None:
            current_title = title
        else:
            entries.append((current_title, block))
    return entries


def _premerge_blocks(entries: list[tuple[str, str]]) -> list[tuple[str, list[str], int]]:
    """Merge short neighbours until >= 60 words or the merge exceeds 150 words.

    Merging never crosses a section-title boundary (spec 2.5 step 3).
    """
    merged: list[tuple[str, list[str], int]] = []
    for title, body in entries:
        words = word_count(body)
        if merged and merged[-1][0] == title and merged[-1][2] < 60:
            previous_title, previous_blocks, previous_words = merged[-1]
            if previous_words + words <= 150:
                previous_blocks.append(body)
                merged[-1] = (previous_title, previous_blocks, previous_words + words)
                continue
        merged.append((title, [body], words))
    return merged


def _segment_output_estimate(block_count: int, quota: int | None) -> tuple[int, int]:
    """``(out_min, out_max)`` for one candidate segment (spec 2.5 step 4)."""
    quota_value = max(0, int(quota or 0))
    out_max = (
        block_count * SEGMENT_OUT_PER_BLOCK_MAX
        + quota_value * SEGMENT_OUT_PER_QUOTA_MAX
        + SEGMENT_OUT_BASE_MAX
    )
    out_min = (
        block_count * SEGMENT_OUT_PER_BLOCK_MIN
        + quota_value * SEGMENT_OUT_PER_QUOTA_MIN
        + SEGMENT_OUT_BASE_MIN
    )
    return out_min, out_max


def _proportional_quota(count: int | None, words: int, total_words: int) -> int | None:
    """Quota used while packing: the segment's rounded word share."""
    if count is None:
        return None
    if total_words <= 0:
        return max(1, int(count))
    return max(1, int(round(float(count) * words / total_words)))


def _allocate_quotas(count: int | None, word_list: list[int]) -> list[int | None]:
    """Largest-remainder allocation with a floor of one per segment.

    Spec 2.5 step 7: when ``count >= segments`` every segment receives at least
    one exercise. When ``count < segments`` the count largest segments receive
    one each and the rest get zero, keeping the total exact.
    """
    if count is None:
        return [None] * len(word_list)
    count = max(0, int(count))
    if not word_list:
        return []
    quotas = [0] * len(word_list)
    if count <= 0:
        return quotas
    if count < len(word_list):
        order = sorted(range(len(word_list)), key=lambda index: (-word_list[index], index))
        for index in order[:count]:
            quotas[index] = 1
        return quotas
    quotas = [1] * len(word_list)
    remaining = count - len(word_list)
    total_words = sum(word_list)
    if remaining > 0 and total_words > 0:
        exact = [words * remaining / total_words for words in word_list]
        floors = [math.floor(value) for value in exact]
        leftover = remaining - sum(floors)
        order = sorted(
            range(len(word_list)),
            key=lambda index: (floors[index] - exact[index], index),
        )
        for index in order[:leftover]:
            floors[index] += 1
        quotas = [1 + value for value in floors]
    return quotas


def _split_oversized_block(
    body: str,
    *,
    safe_budget: int,
    quota: int | None,
    warnings: list[str],
    max_segment_words: int = MAX_SEGMENT_WORDS,
) -> list[str]:
    """Split one block that alone exceeds the per-segment limits.

    Sentence-boundary splitting comes first; a single sentence that still
    exceeds the limits is hard-split by words without overlap (spec 2.5
    step 6). A warning records the loss of block integrity.
    """
    _, out_max = _segment_output_estimate(1, quota)
    if word_count(body) <= max_segment_words and out_max <= safe_budget:
        return [body]

    def fits(text: str) -> bool:
        _min, max_out = _segment_output_estimate(1, quota)
        return word_count(text) <= max_segment_words and max_out <= safe_budget

    parts: list[str] = []
    sentences = [sentence.strip() for sentence in _SENTENCE_SPLIT.split(body)]
    current = ""
    for sentence in sentences:
        if not sentence:
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if fits(candidate):
            current = candidate
            continue
        if current:
            parts.append(current)
        if fits(sentence):
            current = sentence
            continue
        # One sentence alone exceeds the limits: hard-split by words.
        warnings.append(
            "原文中有一个超长段落无法按句切分，已按词硬切为多块（译文与原文仍以本地块为准）。"
        )
        for piece in _hard_split_by_words(sentence, max_segment_words):
            parts.append(piece)
        current = ""
    if current:
        parts.append(current)
    return parts


def _hard_split_by_words(text: str, max_words: int = MAX_SEGMENT_WORDS) -> list[str]:
    """Hard-split one sentence into non-overlapping word windows.

    The per-block output estimate cannot be lowered by making pieces smaller,
    so only the word cap is actionable here; a single sentence that also
    exceeds the token budget keeps its over-budget piece count (pathological,
    recorded as a warning by the caller).
    """
    tokens = (text or "").split()
    if not tokens:
        return [text]
    window = max(1, int(max_words))
    pieces: list[str] = []
    for start in range(0, len(tokens), window):
        pieces.append(" ".join(tokens[start : start + window]))
    return pieces


def _fit_group(
    blocks: list[str],
    words: int,
    extra_words: int,
    quota: int | None,
    safe_budget: int,
    max_segment_words: int = MAX_SEGMENT_WORDS,
) -> bool:
    if words + extra_words > max_segment_words:
        return False
    _min, out_max = _segment_output_estimate(len(blocks) + 1, quota)
    return out_max <= safe_budget


def _pack_segments(
    merged: list[tuple[str, list[str], int]],
    *,
    safe_budget: int,
    total_words: int,
    exercise_count: int | None,
    warnings: list[str],
    max_segment_words: int = MAX_SEGMENT_WORDS,
) -> list[dict]:
    """Greedy bin packing with the word and budget constraints (spec 2.5 step 5)."""
    segments: list[dict] = []
    current_title = ""
    current_blocks: list[str] = []
    current_words = 0
    for title, blocks, words in merged:
        for body in blocks:
            pieces = _split_oversized_block(
                body,
                safe_budget=safe_budget,
                quota=_proportional_quota(exercise_count, word_count(body), total_words),
                warnings=warnings,
                max_segment_words=max_segment_words,
            )
            for piece in pieces:
                piece_words = word_count(piece)
                if not current_blocks:
                    current_title = title
                elif _fit_group(
                    current_blocks,
                    current_words,
                    piece_words,
                    _proportional_quota(exercise_count, current_words + piece_words, total_words),
                    safe_budget,
                    max_segment_words,
                ):
                    pass
                else:
                    segments.append(
                        {
                            "title": current_title,
                            "blocks": current_blocks,
                            "words": current_words,
                        }
                    )
                    current_title = title
                    current_blocks = []
                    current_words = 0
                current_blocks.append(piece)
                current_words += piece_words
        # The outer loop keeps titles attached to their first body piece.
    if current_blocks:
        segments.append(
            {"title": current_title, "blocks": current_blocks, "words": current_words}
        )
    return segments


def _merge_small_segments(
    segments: list[dict],
    *,
    safe_budget: int,
    total_words: int,
    exercise_count: int | None,
    max_segment_words: int = MAX_SEGMENT_WORDS,
) -> list[dict]:
    """Fold fragments below ``MIN_SEGMENT_WORDS`` into a neighbour (spec 2.5 step 5)."""

    def can_merge(one: dict, two: dict) -> bool:
        combined = one["words"] + two["words"]
        if combined > max_segment_words:
            return False
        quota = _proportional_quota(exercise_count, combined, total_words)
        _min, out_max = _segment_output_estimate(len(one["blocks"]) + len(two["blocks"]), quota)
        return out_max <= safe_budget

    while True:
        changed = False
        result: list[dict] = []
        index = 0
        while index < len(segments):
            segment = segments[index]
            if segment["words"] >= MIN_SEGMENT_WORDS:
                result.append(segment)
                index += 1
                continue
            if result and can_merge(result[-1], segment):
                previous = result[-1]
                previous["blocks"].extend(segment["blocks"])
                previous["words"] += segment["words"]
                changed = True
                index += 1
                continue
            if index + 1 < len(segments) and can_merge(segment, segments[index + 1]):
                following = segments[index + 1]
                segment["blocks"].extend(following["blocks"])
                segment["words"] += following["words"]
                result.append(segment)
                changed = True
                index += 2
                continue
            result.append(segment)
            index += 1
        segments = result
        if not changed:
            return segments


def _whole_output_estimate(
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
        max(output_min, paragraphs * WHOLE_OUT_PER_PARAGRAPH_MAX + count_max * WHOLE_OUT_PER_EXERCISE_MAX + WHOLE_OUT_BASE_MAX),
    )
    return output_min, output_max


def _whole_input_estimate(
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


def plan_hash_for(
    text: str,
    call_budget: int,
    prompt_version: str,
    depth: str,
    exercise_level: str,
    focus_ids: list[str],
    exercise_count: int | None,
) -> str:
    """Deterministic hash over every input that can change the plan."""
    parts = [
        _normalize_plan_text(text),
        str(int(call_budget)),
        str(prompt_version or ""),
        str(depth or ""),
        str(exercise_level or ""),
        ",".join(str(item) for item in (focus_ids or [])),
        "" if exercise_count is None else str(int(exercise_count)),
    ]
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def plan_segments(
    text: str,
    call_budget: int,
    exercise_count: int | None,
    exercise_level: str,
    depth: str,
    focus_presets: list[str] | None,
    prompt_version: str,
    *,
    title_hint: str = "",
    source_hint: str = "",
    focus: str = "",
    learner_description: str = "",
    context_window: int | None = None,
    max_segment_words: int = MAX_SEGMENT_WORDS,
) -> SegmentPlan:
    """Plan a ``single`` or ``segmented`` run and return a deterministic plan.

    The trigger (spec 2.4): single mode requires ``whole_out_max <=
    safe_budget`` AND ``input + whole_out_max <= context_window``; everything
    else is segmented. ``context_window=None`` means no input check.
    """
    effective_max_segment_words = max(150, int(max_segment_words or MAX_SEGMENT_WORDS))
    normalized_text = (text or "").strip()
    depth = normalize_analysis_depth(depth)
    level = normalize_exercise_level(exercise_level)
    focus_ids, _focus_warnings = normalize_focus_presets(focus_presets)
    if exercise_count is not None:
        exercise_count = normalize_exercise_count(
            exercise_count,
            depth=depth,
            article_text=normalized_text,
        )
    words = word_count(normalized_text)
    budget = max(256, int(call_budget or 0))
    safe_budget = int(math.floor(budget * SEGMENT_SAFE_RATIO))
    window = int(context_window) if context_window else 0
    whole_out_min, whole_out_max = _whole_output_estimate(
        normalized_text, exercise_count, level, words
    )
    whole_input_tokens = _whole_input_estimate(
        normalized_text,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        exercise_count=exercise_count,
        exercise_level=level,
        focus_ids=focus_ids,
        depth=depth,
        learner_description=learner_description,
    )
    plan_hash = plan_hash_for(
        normalized_text,
        budget,
        prompt_version,
        depth,
        level,
        focus_ids,
        exercise_count,
    )
    plan = SegmentPlan(
        mode="single",
        segments=[],
        call_budget=budget,
        safe_budget=safe_budget,
        reason="",
        plan_hash=plan_hash,
        whole_out_min=whole_out_min,
        whole_out_max=whole_out_max,
        whole_input_tokens=whole_input_tokens,
        context_window=window,
        exercise_count=exercise_count,
    )
    context_overflow = bool(window) and whole_input_tokens + whole_out_max > window
    if whole_out_max <= safe_budget and not context_overflow:
        entries = _split_blocks(normalized_text)
        blocks = [body for _title, body in entries]
        first_title = entries[0][0] if entries else ""
        plan.mode = "single"
        plan.reason = "预计输出在单次输出预算内"
        plan.segments = [
            Segment(
                index=0,
                blocks=blocks,
                word_count=words,
                section_title=first_title,
                exercise_quota=exercise_count,
            )
        ]
        return plan

    warnings: list[str] = []
    if context_overflow:
        plan.reason = "预计输入与输出超出上下文窗口"
    else:
        plan.reason = "预计输出超过单次输出预算"
    plan.mode = "segmented"
    entries = _split_blocks(normalized_text)
    merged = _premerge_blocks(entries)
    total_words = words or 1
    packed = _pack_segments(
        merged,
        safe_budget=safe_budget,
        total_words=total_words,
        exercise_count=exercise_count,
        warnings=warnings,
        max_segment_words=effective_max_segment_words,
    )
    packed = _merge_small_segments(
        packed,
        safe_budget=safe_budget,
        total_words=total_words,
        exercise_count=exercise_count,
        max_segment_words=effective_max_segment_words,
    )
    quotas = _allocate_quotas(exercise_count, [group["words"] for group in packed])
    segments: list[Segment] = []
    for index, (group, quota) in enumerate(zip(packed, quotas)):
        segments.append(
            Segment(
                index=index,
                blocks=group["blocks"],
                word_count=group["words"],
                section_title=group["title"],
                exercise_quota=quota,
            )
        )
    if len(segments) > MAX_SEGMENTS:
        raise ModelError(
            f"该文章需要 {len(segments)} 段，超过分段上限 {MAX_SEGMENTS}；"
            "请提高单次最大输出 tokens 或拆分文件。",
            413,
            kind="config",
        )
    # Defensive context check (spec 8.2#4): every single segment's message
    # must fit the configured context window.
    if window:
        for segment in segments:
            if segment.word_count and segment.word_count * 2 > window:
                raise ModelError(
                    f"分段后单段输入仍可能超出上下文窗口（{window} tokens）；"
                    "请调大上下文窗口或拆分文件。",
                    413,
                    kind="config",
                )
    plan.warnings = warnings
    plan.segments = segments
    return plan
