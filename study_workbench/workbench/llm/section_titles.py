"""Validate source chapter titles before using them as page labels."""

from __future__ import annotations

import re

_ENGLISH_TITLE = re.compile(
    r"^(?:#{1,6}\s*)?(chapter|part|book|section)\s+([\dIVXLCDM]+)\b",
    re.IGNORECASE,
)
_CHINESE_TITLE = re.compile(r"^第\s*([一二三四五六七八九十百零\d]+)\s*[章节篇回部卷]")
_CHINESE_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CHINESE_UNITS = {"十": 10, "百": 100}


def _roman_number(value: str) -> int | None:
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total = 0
    previous = 0
    for character in reversed(value.upper()):
        amount = values.get(character)
        if amount is None:
            return None
        total += -amount if amount < previous else amount
        previous = max(previous, amount)
    return total or None


def _chinese_number(value: str) -> int | None:
    if value.isdigit():
        return int(value)
    total = 0
    current = 0
    for character in value:
        if character in _CHINESE_DIGITS:
            current = _CHINESE_DIGITS[character]
            continue
        unit = _CHINESE_UNITS.get(character)
        if unit is None:
            return None
        total += (current or 1) * unit
        current = 0
    return total + current


def _title_number(title: str) -> int | None:
    text = title.strip()
    match = _ENGLISH_TITLE.match(text)
    if match:
        raw = match.group(2)
        return int(raw) if raw.isdigit() else _roman_number(raw)
    match = _CHINESE_TITLE.match(text)
    return _chinese_number(match.group(1)) if match else None


def titles_follow_source_order(titles: list[str]) -> bool:
    """Return whether source titles uniquely identify pages in source order."""
    if not all(titles) or len({title.casefold() for title in titles}) != len(titles):
        return False
    numbers = [number for title in titles if (number := _title_number(title)) is not None]
    return all(previous < current for previous, current in zip(numbers, numbers[1:]))
