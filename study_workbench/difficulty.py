"""Article difficulty scoring (0-3000) with a rank recommendation.

Features are extracted from the study JSON only; the original article files
are never modified. Scores live in ``data/index/difficulty.json`` keyed by
article id and are rebuilt lazily whenever an article changes.
"""

from __future__ import annotations

import copy
import math
import re
import threading
from pathlib import Path

from common import list_value as _as_list
from common import text_value as _text, utc_now as _now
from persistence import atomic_write_json, recover_json_file
from ranks import rank_block, score_to_rank


WORD = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
ABSTRACT_SUFFIX = re.compile(
    r"(tion|sion|ism|ity|ness|ology|ance|ence|ment|tude|ocracy)$",
    re.IGNORECASE,
)
SUBORDINATOR = re.compile(
    r"\b(that|which|although|though|whereas|while|despite|because|since|unless|whose|whom|whereby|thereby|insofar|nonetheless|nevertheless)\b",
    re.IGNORECASE,
)
METAPHOR_HINT = re.compile(
    r"\b(like|as if|as though|metaphor|figure of speech|reminiscent of|akin to)\b",
    re.IGNORECASE,
)


def _clip(value: float) -> float:
    return max(0.0, min(3000.0, value))


def _scale(value: float, low: float, high: float) -> float:
    """Map a raw value onto the 0-3000 scale with a linear low/high bracket."""
    if high <= low:
        return 1500.0
    return _clip((value - low) / (high - low) * 3000.0)


def model_prior_from_meta(meta: dict) -> float:
    """Turn the model-provided difficulty description into a prior score."""
    text = _text(meta.get("difficulty")) + " " + _text(meta.get("category"))
    lowered = text.casefold()
    if re.search(r"\bc2\b|母语|精通|高阶以上", lowered):
        return 2650.0
    if re.search(r"\bc1\b|进阶|高级", lowered):
        return 2050.0
    if re.search(r"\bb2\b|中高级|中高阶", lowered):
        return 1500.0
    if re.search(r"\bb1\b|中级", lowered):
        return 950.0
    if re.search(r"\ba2\b|基础|入门|初级", lowered):
        return 420.0
    return 1500.0


def compute_difficulty(data: dict) -> dict:
    """Extract difficulty features from one study JSON."""
    paragraphs = _as_list(data.get("paragraphs"))
    text = " ".join(_text(paragraph.get("en")) for paragraph in paragraphs if isinstance(paragraph, dict))
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    words = WORD.findall(text)
    if not words:
        return {
            "score": 1500.0,
            "recommended_rank": score_to_rank(1500.0),
            "lexical": 1500.0,
            "syntax": 1500.0,
            "abstraction": 1500.0,
            "idiom": 1500.0,
            "structure": 1500.0,
            "model_prior": model_prior_from_meta(meta),
            "word_count": 0,
        }
    word_count = len(words)
    sentence_lengths = [
        len(WORD.findall(sentence))
        for sentence in SENTENCE_SPLIT.split(text)
        if WORD.search(sentence)
    ]
    avg_word_len = sum(len(word) for word in words) / word_count
    long_word_ratio = sum(1 for word in words if len(word) >= 9) / word_count
    type_token_ratio = len({word.casefold() for word in words}) / word_count
    lexical = (
        0.55 * _scale(avg_word_len, 4.1, 5.8)
        + 0.35 * _scale(long_word_ratio, 0.02, 0.16)
        + 0.10 * _scale(type_token_ratio, 0.32, 0.68)
    )
    avg_sentence_len = (
        sum(sentence_lengths) / len(sentence_lengths) if sentence_lengths else 0
    )
    long_sentence_ratio = (
        sum(1 for length in sentence_lengths if length >= 28) / len(sentence_lengths)
        if sentence_lengths
        else 0
    )
    subordinator_ratio = len(SUBORDINATOR.findall(text)) / max(1, word_count)
    syntax = (
        0.45 * _scale(avg_sentence_len, 12, 30)
        + 0.35 * _scale(long_sentence_ratio, 0.0, 0.38)
        + 0.20 * _scale(subordinator_ratio * 100, 1.5, 6.5)
    )
    abstract_ratio = (
        sum(1 for word in words if ABSTRACT_SUFFIX.search(word)) / word_count
    )
    abstraction = _scale(abstract_ratio * 100, 2.0, 9.0)
    phrase_items = 0
    pattern_items = 0
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            continue
        for item in _as_list(paragraph.get("vocab")):
            kind = _text(item.get("kind"))
            if kind in {"phrase", "short_sentence"}:
                phrase_items += 1
            if kind == "pattern":
                pattern_items += 1
    metaphor_ratio = len(METAPHOR_HINT.findall(text)) / max(1, word_count)
    idiom = (
        0.45 * _scale(phrase_items / max(1, len(paragraphs)), 0.0, 4.5)
        + 0.25 * _scale(pattern_items / max(1, len(paragraphs)), 0.0, 1.6)
        + 0.30 * _scale(metaphor_ratio * 1000, 0.0, 2.2)
    )
    paragraph_sizes = [
        len(WORD.findall(_text(paragraph.get("en"))))
        for paragraph in paragraphs
        if isinstance(paragraph, dict)
    ]
    mean_size = sum(paragraph_sizes) / len(paragraph_sizes) if paragraph_sizes else 0
    size_variance = (
        sum((size - mean_size) ** 2 for size in paragraph_sizes) / len(paragraph_sizes)
        if paragraph_sizes
        else 0
    )
    argument_map = _as_list(meta.get("argument_map"))
    structure = (
        0.35 * _scale(len(paragraphs), 3, 18)
        + 0.25 * _scale(math.sqrt(max(size_variance, 0.0)), 0.0, 90.0)
        + 0.20 * _scale(len(argument_map), 2, 6)
        + 0.20 * _scale(mean_size, 40, 170)
    )
    prior = model_prior_from_meta(meta)
    score = _clip(
        0.25 * lexical
        + 0.20 * syntax
        + 0.15 * abstraction
        + 0.10 * idiom
        + 0.10 * structure
        + 0.20 * prior
    )
    return {
        "score": round(score, 1),
        "recommended_rank": score_to_rank(score),
        "rank_block": rank_block(score)["name"],
        "lexical": round(lexical, 1),
        "syntax": round(syntax, 1),
        "abstraction": round(abstraction, 1),
        "idiom": round(idiom, 1),
        "structure": round(structure, 1),
        "model_prior": round(prior, 1),
        "features": {
            "word_count": word_count,
            "paragraph_count": len(paragraphs),
            "avg_word_len": round(avg_word_len, 3),
            "long_word_ratio": round(long_word_ratio, 4),
            "type_token_ratio": round(type_token_ratio, 4),
            "avg_sentence_len": round(avg_sentence_len, 2),
            "long_sentence_ratio": round(long_sentence_ratio, 4),
            "subordinator_ratio": round(subordinator_ratio * 100, 3),
            "abstract_ratio": round(abstract_ratio * 100, 3),
            "phrase_density": round(phrase_items / max(1, len(paragraphs)), 3),
            "pattern_density": round(pattern_items / max(1, len(paragraphs)), 3),
            "argument_steps": len(argument_map),
        },
        "computed_at": _now(),
    }


class DifficultyIndex:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "index" / "difficulty.json"
        self._lock = threading.RLock()
        self._entries: dict[str, dict] = {}
        self._signals: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            {"version": 1, "entries": {}, "signals": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("entries", {}), dict),
        )
        entries = stored.get("entries") if isinstance(stored, dict) else {}
        signals = stored.get("signals") if isinstance(stored, dict) else {}
        self._entries = {
            key: value for key, value in entries.items() if isinstance(value, dict)
        }
        self._signals = {
            key: value for key, value in signals.items() if isinstance(value, dict)
        }

    def _persist(self) -> None:
        atomic_write_json(
            self.path,
            {
                "version": 1,
                "updated_at": _now(),
                "entries": self._entries,
                "signals": self._signals,
            },
        )

    def upsert(self, article_id: str, data: dict, modified_at: str) -> dict:
        with self._lock:
            cached = self._entries.get(article_id)
            if cached and cached.get("modified_at") == modified_at:
                return copy.deepcopy(cached)
            result = compute_difficulty(data)
            result["article_id"] = article_id
            result["modified_at"] = modified_at
            self._entries[article_id] = result
            self._persist()
            return copy.deepcopy(result)

    def sync_cached(self, records: list[dict]) -> int:
        """Update cached difficulty entries without reopening article files."""
        changed = 0
        with self._lock:
            for record in records:
                if not isinstance(record, dict):
                    continue
                article_id = _text(record.get("id"))
                difficulty = record.get("difficulty_data")
                if not article_id or not isinstance(difficulty, dict):
                    continue
                result = copy.deepcopy(difficulty)
                result["article_id"] = article_id
                result["modified_at"] = _text(record.get("modified_at"))
                previous = self._entries.get(article_id)
                if previous != result:
                    self._entries[article_id] = result
                    changed += 1
            if changed:
                self._persist()
        return changed

    def get(self, article_id: str) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._entries.get(article_id))

    def all_entries(self) -> dict[str, dict]:
        with self._lock:
            return copy.deepcopy(self._entries)

    def signal(self, article_id: str, correct: int, total: int) -> dict:
        """Record learner performance to steer future calibration."""
        with self._lock:
            signal = self._signals.setdefault(
                article_id,
                {"answered": 0, "correct": 0, "accuracy": 0.0},
            )
            signal["answered"] = int(signal.get("answered") or 0) + int(total)
            signal["correct"] = int(signal.get("correct") or 0) + int(correct)
            signal["accuracy"] = round(
                signal["correct"] / signal["answered"], 4
            ) if signal["answered"] else 0.0
            self._persist()
            return copy.deepcopy(signal)

    def prune(self, known_ids: set[str]) -> int:
        with self._lock:
            stale = [key for key in self._entries if key not in known_ids]
            for key in stale:
                self._entries.pop(key, None)
                self._signals.pop(key, None)
            if stale:
                self._persist()
            return len(stale)
