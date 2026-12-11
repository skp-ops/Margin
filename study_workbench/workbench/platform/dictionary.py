"""Streaming lookups into the compressed Collins browser index.

The index is a gzipped JSON array of entries shaped like::

    {"w": "headword", "s": "", "d": [
        {"p": "POS 词性", "c": "中文释义", "e": "English definition",
         "x": [{"en": "example", "cn": "例句翻译"}]}
    ]}

The whole file is never loaded into memory: entries are decoded lazily until
the requested headword is found.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Iterator

from workbench.core.common import text_value as _text


def stream_entries(path: Path, limit: int = 400000) -> Iterator[dict]:
    """Yield dictionary entries from the gzipped browser index."""
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        decoder = json.JSONDecoder()
        buffer = ""
        count = 0
        for chunk in iter(lambda: handle.read(1 << 18), ""):
            buffer += chunk
            index = 0
            while True:
                try:
                    while index < len(buffer) and buffer[index] in " \n\r\t,":
                        index += 1
                    if index >= len(buffer):
                        break
                    if buffer[index] == "[":
                        index += 1
                        continue
                    if buffer[index] == "]":
                        buffer = buffer[index:]
                        index = 0
                        break
                    entry, end = decoder.raw_decode(buffer, index)
                    buffer = buffer[end:]
                    index = 0
                    if isinstance(entry, dict):
                        count += 1
                        yield entry
                        if count >= limit:
                            return
                except json.JSONDecodeError:
                    break


def find_headword(index_path: Path | None, term: str) -> dict | None:
    """Return {term, pos, meaning, example_en, example_cn} for an exact match."""
    normalized = " ".join(term.split()).strip().casefold()
    if not index_path or not normalized or not index_path.is_file():
        return None
    try:
        for entry in stream_entries(index_path):
            if _text(entry.get("w")).casefold() != normalized:
                continue
            senses = [
                sense for sense in entry.get("d", [])
                if isinstance(sense, dict) and (_text(sense.get("c")) or _text(sense.get("e")))
            ]
            sense = senses[0] if senses else {}
            examples = [
                example
                for example in sense.get("x", [])
                if isinstance(example, dict) and _text(example.get("en"))
            ]
            example = examples[0] if examples else {}
            meaning = _text(sense.get("c"))
            if not meaning:
                meaning = _text(sense.get("e"))
            return {
                "term": _text(entry.get("w")) or term,
                "pos": _text(sense.get("p")),
                "meaning": meaning,
                "example_en": _text(example.get("en")),
                "example_cn": _text(example.get("cn")),
            }
    except (OSError, UnicodeDecodeError, EOFError, json.JSONDecodeError):
        return None
    return None
