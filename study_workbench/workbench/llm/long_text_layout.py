"""Section indexing and section-local paragraph compaction for long studies."""

from __future__ import annotations

import copy
from typing import Any

from workbench.core.common import strict_text_value as _text
from workbench.llm.section_titles import titles_follow_source_order
from workbench.llm.segment import word_count

MIN_PARAGRAPH_WORDS = 60
MAX_PARAGRAPH_WORDS = 300

_LIST_FIELDS = ("vocab", "short_sentences", "grammar", "exercises", "c2e_practice")


def build_sections(segment_infos: list[dict[str, Any]]) -> list[dict]:
    """Return one reading page for every parsed segment, in source order."""
    source_titles = [
        _text(info.get("section_title") or "").strip() for info in segment_infos
    ]
    preserve_titles = titles_follow_source_order(source_titles)
    sections: list[dict] = []
    for position, info in enumerate(segment_infos, start=1):
        start = int(info.get("start") or 1)
        end = max(start, int(info.get("end") or start))
        source_title = source_titles[position - 1]
        sections.append(
            {
                "title": source_title
                if preserve_titles and source_title
                else f"Chapter {position}",
                "start": start,
                "end": end,
            }
        )
    return sections


def _paragraph_key(paragraph: dict, position: int) -> int:
    try:
        return int(paragraph.get("index") or position)
    except (TypeError, ValueError):
        return position


def _combine_text(left: Any, right: Any, separator: str = "\n\n") -> str:
    first = _text(left).strip()
    second = _text(right).strip()
    if not first:
        return second
    if not second:
        return first
    return f"{first}{separator}{second}"


def _append_items(target: dict, source: dict, field: str) -> None:
    current = target.get(field)
    incoming = source.get(field)
    target[field] = list(current if isinstance(current, list) else []) + list(
        incoming if isinstance(incoming, list) else []
    )


def _combine_paragraphs(left: dict, right: dict) -> dict:
    combined = copy.deepcopy(left)
    combined["en"] = _combine_text(left.get("en"), right.get("en"))
    combined["cn"] = _combine_text(left.get("cn"), right.get("cn"))
    combined["topic"] = _text(left.get("topic")).strip() or _text(
        right.get("topic")
    ).strip()
    combined["reading_note"] = _combine_text(
        left.get("reading_note"), right.get("reading_note"), " "
    )
    for field in _LIST_FIELDS:
        _append_items(combined, right, field)
    return combined


def merge_short_paragraphs(
    paragraphs: list[Any],
    *,
    start_index: int = 1,
    min_words: int = MIN_PARAGRAPH_WORDS,
    max_words: int = MAX_PARAGRAPH_WORDS,
) -> tuple[list[dict], dict[int, int]]:
    """Compact short adjacent paragraphs inside one section.

    A paragraph shorter than ``min_words`` is merged with either neighbour
    while the combined paragraph stays within ``max_words``. The caller invokes
    this once per section, so paragraphs never cross a section boundary.
    """
    minimum = max(0, int(min_words))
    maximum = max(minimum, int(max_words))
    merged: list[dict] = []
    source_keys: list[list[int]] = []
    for position, paragraph in enumerate(paragraphs, start=1):
        if not isinstance(paragraph, dict):
            continue
        key = _paragraph_key(paragraph, position)
        current = copy.deepcopy(paragraph)
        current_words = word_count(_text(current.get("en")))
        if merged:
            previous_words = word_count(_text(merged[-1].get("en")))
            if (
                (previous_words < minimum or current_words < minimum)
                and previous_words + current_words <= maximum
            ):
                merged[-1] = _combine_paragraphs(merged[-1], current)
                source_keys[-1].append(key)
                continue
        merged.append(current)
        source_keys.append([key])

    index_map: dict[int, int] = {}
    for offset, (paragraph, keys) in enumerate(zip(merged, source_keys)):
        index = int(start_index) + offset
        paragraph["index"] = index
        for field in ("exercises", "c2e_practice"):
            for item in paragraph.get(field) or []:
                if isinstance(item, dict):
                    item["_paragraph"] = index
        for key in keys:
            index_map[key] = index
    return merged, index_map
