"""Local assessment questions, quality gates, and item calibration."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import random
import re
import threading
from pathlib import Path
from typing import Any, Iterable

from common import text_value as _text, utc_now as _now
from persistence import atomic_write_json, recover_json_file


QUALITY_VERSION = 1
CALIBRATION_MIN_EXPOSURE = 5
PRIOR_WEIGHT = 8.0
LOCAL_BANK_VERSION = 1
MIN_LOCAL_QUESTIONS = {
    "quick": 12,
    "standard": 20,
    "deep": 30,
}

LOCAL_PROMPT_TEMPLATES = (
    "请选出单词“{term}”最符合的中文释义。",
    "读到“{term}”时，下面哪一项最接近它的核心意思？",
    "“{term}”在柯林斯词典中的主要含义是哪一项？",
)


class QuestionBankError(RuntimeError):
    """Raised when the local bank cannot satisfy a requested exam."""


def _fold(value: Any) -> str:
    return re.sub(r"\s+", " ", _text(value)).casefold()


def prompt_fingerprint(question: dict) -> str:
    """Return a stable identity for the visible task, excluding options."""
    canonical = "\n".join(
        [
            _text(question.get("type")),
            _fold(question.get("prompt_cn")),
            _fold(question.get("prompt_en")),
            _fold(question.get("target")),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def template_fingerprint(question: dict) -> str:
    """Fingerprint a prompt frame with its tested wording masked out."""
    prompt_cn = _text(question.get("prompt_cn"))
    prompt_en = _text(question.get("prompt_en"))
    variables = [
        _text(question.get("target")),
        _text(question.get("dictionary_seed")),
    ]
    for option in question.get("options") or []:
        if isinstance(option, dict) and option.get("correct"):
            variables.append(_text(option.get("text")))
    for variable in sorted(
        {value for value in variables if len(value) >= 2},
        key=len,
        reverse=True,
    ):
        prompt_cn = re.sub(re.escape(variable), "<target>", prompt_cn, flags=re.IGNORECASE)
        prompt_en = re.sub(re.escape(variable), "<target>", prompt_en, flags=re.IGNORECASE)
    prompt_cn = re.sub(r"\b\d+\b", "<n>", prompt_cn)
    prompt_en = re.sub(r"\b\d+\b", "<n>", prompt_en)
    canonical = f"{_text(question.get('type'))}\n{_fold(prompt_cn)}\n{_fold(prompt_en)}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def question_content_key(question: dict) -> str:
    """Stable item identity across sessions and option shuffles."""
    options = sorted(
        _fold(option.get("text"))
        for option in question.get("options") or []
        if isinstance(option, dict)
    )
    canonical = "\n".join(
        [
            _text(question.get("type")),
            _fold(question.get("prompt_cn")),
            _fold(question.get("prompt_en")),
            _fold(question.get("target")),
            "|".join(options),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def validate_normalized_question(
    question: dict,
    *,
    difficulty_range: tuple[float, float] | None = None,
    seen_prompts: set[str] | None = None,
    recent_templates: Iterable[str] = (),
    strict_explanation: bool = True,
) -> tuple[dict, list[str]]:
    """Apply the shared quality gate to an already-normalized question."""
    candidate = copy.deepcopy(question)
    errors: list[str] = []
    checks: dict[str, bool] = {}
    qtype = _text(candidate.get("type"))
    judge = _text(candidate.get("judge") or "auto")
    prompt_cn = _text(candidate.get("prompt_cn"))
    prompt_en = _text(candidate.get("prompt_en"))
    target = _text(candidate.get("target"))

    checks["schema_valid"] = bool(qtype and (prompt_cn or prompt_en))
    if not checks["schema_valid"]:
        errors.append("schema_valid")

    answer_unique = True
    options_distinct = True
    answer_consistent = True
    if judge == "auto":
        options = [
            option
            for option in candidate.get("options") or []
            if isinstance(option, dict)
        ]
        if len(options) < 3 or len(options) > 4:
            answer_unique = False
            errors.append("option_count")
        texts = [_text(option.get("text")) for option in options]
        ids = [_text(option.get("id")).upper() for option in options]
        if any(not text for text in texts):
            checks["schema_valid"] = False
            errors.append("empty_option")
        normalized_texts = {_fold(text) for text in texts if text}
        if len(normalized_texts) != len([text for text in texts if text]):
            options_distinct = False
            errors.append("option_duplicate")
        correct = [
            index
            for index, option in enumerate(options)
            if bool(option.get("correct"))
        ]
        if len(correct) != 1:
            answer_unique = False
            errors.append("answer_not_unique")
        answer = _text(candidate.get("answer")).upper()
        if len(ids) != len(set(ids)) or answer not in ids:
            answer_consistent = False
            errors.append("answer_id_invalid")
        elif correct and ids[correct[0]] != answer:
            answer_consistent = False
            errors.append("answer_mismatch")
    checks["answer_unique"] = answer_unique
    checks["option_distinct"] = options_distinct
    checks["answer_consistent"] = answer_consistent

    target_present = True
    if target:
        target_present = _fold(target) in _fold(prompt_en)
        if not target_present:
            errors.append("target_missing")
    elif qtype == "synonym":
        target_present = False
        errors.append("target_missing")
    checks["target_present"] = target_present

    try:
        difficulty = float(candidate.get("difficulty"))
        difficulty_valid = math.isfinite(difficulty)
    except (TypeError, ValueError):
        difficulty = 0.0
        difficulty_valid = False
    if not difficulty_valid:
        errors.append("difficulty_invalid")
    if difficulty_range:
        low, high = difficulty_range
        in_range = low <= difficulty <= high
        if not in_range:
            errors.append("difficulty_out_of_range")
    else:
        in_range = True
    checks["difficulty_in_range"] = in_range

    explanation = _text(candidate.get("explanation"))
    anchor_terms = [
        target,
        _text(candidate.get("dictionary_seed")),
        _text(candidate.get("answer")),
        _text(candidate.get("answer_en")),
    ]
    anchor_terms.extend(
        _text(option.get("text"))
        for option in candidate.get("options") or []
        if isinstance(option, dict) and option.get("correct")
    )
    folded_explanation = _fold(explanation)
    explanation_consistent = bool(explanation) and any(
        len(_text(term)) >= 2 and _fold(term) in folded_explanation
        for term in anchor_terms
    )
    if not explanation_consistent:
        # A concise Chinese explanation can be useful even when it paraphrases
        # the option. It is accepted only if it is clearly non-empty and carries
        # enough detail; otherwise the item is withheld from the learner.
        explanation_consistent = len(explanation) >= 18
    if strict_explanation and not explanation_consistent:
        errors.append("explanation_inconsistent")
    checks["explanation_consistent"] = explanation_consistent

    prompt_key = prompt_fingerprint(candidate)
    duplicate_prompt = bool(seen_prompts and prompt_key in seen_prompts)
    if duplicate_prompt:
        errors.append("prompt_duplicate")
    checks["prompt_not_duplicated"] = not duplicate_prompt

    template_key = template_fingerprint(candidate)
    recent = list(recent_templates)[-2:]
    repeated_template = len(recent) == 2 and all(value == template_key for value in recent)
    if repeated_template:
        errors.append("template_repeated")
    checks["template_varied"] = not repeated_template

    candidate["prompt_fingerprint"] = prompt_key
    candidate["template_fingerprint"] = template_key
    candidate["content_key"] = question_content_key(candidate)
    candidate["quality_version"] = QUALITY_VERSION
    candidate["quality_checks"] = checks
    candidate["quality_flags"] = sorted(
        set(_text(flag) for flag in candidate.get("quality_flags") or [] if _text(flag))
    )
    return candidate, errors


class LocalQuestionBank:
    """Versioned, offline vocabulary bank derived from the local dictionary."""

    def __init__(self, data_root: Path):
        self.data_root = Path(data_root)
        self.dictionary_path = self.data_root / "questions" / "dictionary.json"
        self._lock = threading.RLock()
        self._items: list[dict] | None = None
        self._variants: list[dict] | None = None
        self._source_meta: dict = {}
        self._load_error = ""

    def _load(self) -> None:
        if self._items is not None:
            return
        with self._lock:
            if self._items is not None:
                return
            items: list[dict] = []
            variants: list[dict] = []
            try:
                stored = json.loads(self.dictionary_path.read_text(encoding="utf-8"))
                raw_questions = (
                    stored.get("questions")
                    if isinstance(stored, dict)
                    else stored
                )
                raw_questions = raw_questions if isinstance(raw_questions, list) else []
                for raw in raw_questions:
                    item = self._parse_item(raw)
                    if not item:
                        continue
                    items.append(item)
                    for template_id, template in enumerate(LOCAL_PROMPT_TEMPLATES):
                        variants.append(
                            {
                                "id": (
                                    f"local_{item['dictionary_id'] or item['term_key']}"
                                    f"_{template_id}"
                                ),
                                "type": "choice",
                                "difficulty": item["difficulty"],
                                "discrimination": item["discrimination"],
                                "prompt_cn": template.format(term=item["term"]),
                                "prompt_en": item["term"],
                                "target": item["term"],
                                "options": copy.deepcopy(item["options"]),
                                "answer": item["answer"],
                                "explanation": (
                                    f"“{item['term']}”的核心释义是“{item['meaning']}”。"
                                ),
                                "skills": ["vocabulary"],
                                "source": "local",
                                "source_kind": "local_bank",
                                "source_bank_version": LOCAL_BANK_VERSION,
                                "dictionary_id": item["dictionary_id"],
                                "bank_item_id": item["bank_item_id"],
                                "template_id": template_id,
                                "difficulty_source": "dictionary_prior",
                                "calibration_status": "initial",
                                "quality_flags": [
                                    "local_dictionary",
                                    "initial_difficulty",
                                ],
                            }
                        )
                self._source_meta = {
                    "version": (
                        stored.get("version")
                        if isinstance(stored, dict)
                        else None
                    ),
                    "generated_at": (
                        stored.get("generated_at")
                        if isinstance(stored, dict)
                        else ""
                    ),
                }
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._load_error = f"本地题库读取失败：{exc}"
            self._items = items
            self._variants = variants

    def _parse_item(self, raw: Any) -> dict | None:
        if not isinstance(raw, dict):
            return None
        term = _text(raw.get("prompt_en") or raw.get("target") or raw.get("word"))
        term = term.strip(" \t\r\n.,:;!?，。；：！？\"'“”‘’")
        if not term or len(term) > 80 or not re.search(r"[A-Za-z]", term):
            return None
        raw_options = [
            option
            for option in raw.get("options") or []
            if isinstance(option, dict)
        ]
        if len(raw_options) < 3 or len(raw_options) > 4:
            return None
        options = []
        for index, raw_option in enumerate(raw_options):
            option_id = _text(raw_option.get("id")) or "ABCD"[index]
            option_text = _text(raw_option.get("text"))
            if not option_text:
                return None
            options.append(
                {
                    "id": option_id.upper(),
                    "text": option_text,
                    "correct": bool(raw_option.get("correct")),
                }
            )
        answer = _text(raw.get("answer")).upper()
        flagged = [option for option in options if option["correct"]]
        if len(flagged) != 1:
            return None
        if not answer:
            answer = flagged[0]["id"]
        if answer != flagged[0]["id"]:
            return None
        if len({_fold(option["text"]) for option in options}) != len(options):
            return None
        try:
            difficulty = float(raw.get("difficulty"))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(difficulty):
            return None
        try:
            discrimination = float(raw.get("discrimination") or 0.95)
        except (TypeError, ValueError):
            discrimination = 0.95
        difficulty = round(max(-3.9, min(3.9, difficulty)), 2)
        discrimination = round(max(0.35, min(2.0, discrimination)), 2)
        dictionary_id = _text(raw.get("id"))
        term_key = hashlib.sha256(term.casefold().encode("utf-8")).hexdigest()[:16]
        meaning = _text(flagged[0].get("text"))
        return {
            "dictionary_id": dictionary_id,
            "term": term,
            "term_key": term_key,
            "bank_item_id": dictionary_id or f"dict_{term_key}",
            "difficulty": difficulty,
            "discrimination": discrimination,
            "options": options,
            "answer": answer,
            "meaning": meaning,
        }

    def summary(self) -> dict:
        self._load()
        items = self._items or []
        variants = self._variants or []
        buckets = {"below_0": 0, "0_to_1": 0, "1_to_2": 0, "2_plus": 0}
        for item in items:
            difficulty = float(item["difficulty"])
            if difficulty < 0:
                buckets["below_0"] += 1
            elif difficulty < 1:
                buckets["0_to_1"] += 1
            elif difficulty < 2:
                buckets["1_to_2"] += 1
            else:
                buckets["2_plus"] += 1
        return {
            "available": len(items) >= min(MIN_LOCAL_QUESTIONS.values()),
            "error": self._load_error,
            "bank_version": LOCAL_BANK_VERSION,
            "source_version": self._source_meta.get("version"),
            "generated_at": self._source_meta.get("generated_at") or "",
            "item_count": len(items),
            "variant_count": len(variants),
            "by_difficulty": buckets,
            "minimum_counts": dict(MIN_LOCAL_QUESTIONS),
            "calibration_min_exposure": CALIBRATION_MIN_EXPOSURE,
            "quality_version": QUALITY_VERSION,
        }

    def bank_available(self) -> bool:
        return bool(self.summary().get("available"))

    def select(
        self,
        theta: float,
        count: int,
        *,
        excluded_prompt_fingerprints: set[str] | None = None,
        excluded_content_keys: set[str] | None = None,
        recent_templates: Iterable[str] = (),
    ) -> list[dict]:
        self._load()
        needed = max(1, int(count))
        excluded_prompts = set(excluded_prompt_fingerprints or set())
        excluded_content = set(excluded_content_keys or set())
        variants = copy.deepcopy(self._variants or [])
        target = max(-3.6, min(3.6, float(theta) - 0.35))
        randomizer = random.SystemRandom()
        scored = []
        for question in variants:
            if question_content_key(question) in excluded_content:
                continue
            if prompt_fingerprint(question) in excluded_prompts:
                continue
            distance = abs(float(question["difficulty"]) - target)
            scored.append((distance + randomizer.random() * 0.75, question))
        scored.sort(key=lambda pair: pair[0])
        recent = list(recent_templates)[-2:]
        selected: list[dict] = []
        used_items: set[str] = set()
        for _, question in scored:
            item_id = _text(question.get("bank_item_id"))
            if item_id in used_items:
                continue
            template_key = template_fingerprint(question)
            if len(recent) == 2 and all(value == template_key for value in recent):
                continue
            selected.append(question)
            used_items.add(item_id)
            recent.append(template_key)
            recent = recent[-2:]
            if len(selected) >= needed:
                break
        if len(selected) < needed:
            error = self._load_error or (
                f"本地题库当前只能提供 {len(selected)} 道不重复题目，"
                f"本次需要 {needed} 道。"
            )
            raise QuestionBankError(error)
        return selected


class QuestionStats:
    """Persist response counts and shrink item difficulty toward observations."""

    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "questions" / "item_stats.json"
        self._lock = threading.RLock()

    def _load_items(self) -> dict[str, dict]:
        stored, _diagnostic = recover_json_file(
            self.path,
            {"version": 1, "items": {}},
            lambda value: isinstance(value, dict),
        )
        items = stored.get("items") if isinstance(stored, dict) else {}
        return {
            _text(key): value
            for key, value in (items if isinstance(items, dict) else {}).items()
            if _text(key) and isinstance(value, dict)
        }

    @staticmethod
    def _effective_difficulty(row: dict, prior: float) -> tuple[float, str]:
        exposure = max(0, int(row.get("exposure_count") or 0))
        if not exposure:
            return prior, "initial"
        empirical_raw = row.get("empirical_difficulty")
        try:
            empirical = float(empirical_raw)
        except (TypeError, ValueError):
            empirical = prior
        effective = (
            PRIOR_WEIGHT * prior + exposure * empirical
        ) / (PRIOR_WEIGHT + exposure)
        status = (
            "calibrated"
            if exposure >= CALIBRATION_MIN_EXPOSURE
            else "calibrating"
        )
        return round(effective, 3), status

    def decorate(self, question: dict) -> dict:
        decorated = copy.deepcopy(question)
        key = question_content_key(decorated)
        row = self._load_items().get(key, {})
        try:
            prior = float(decorated.get("difficulty") or 0.0)
        except (TypeError, ValueError):
            prior = 0.0
        effective, status = self._effective_difficulty(row, prior)
        decorated["content_key"] = key
        decorated["difficulty_prior"] = round(prior, 3)
        decorated["effective_difficulty"] = effective
        decorated["calibration_status"] = status
        decorated["difficulty_source"] = (
            "observed"
            if status == "calibrated"
            else "dictionary_prior"
            if decorated.get("source") == "local"
            else "model_prior"
            if decorated.get("source") == "model"
            else "article_prior"
        )
        flags = {
            _text(flag)
            for flag in decorated.get("quality_flags") or []
            if _text(flag)
        }
        if status == "initial":
            flags.add("initial_difficulty")
        elif status == "calibrating":
            flags.add("difficulty_calibrating")
        else:
            flags.discard("initial_difficulty")
            flags.discard("difficulty_calibrating")
            flags.add("difficulty_calibrated")
        decorated["quality_flags"] = sorted(flags)
        return decorated

    def record(self, question: dict, *, theta: float, correct: bool) -> dict:
        with self._lock:
            key = question_content_key(question)
            items = self._load_items()
            previous = items.get(key, {})
            exposure = max(0, int(previous.get("exposure_count") or 0)) + 1
            correct_count = (
                max(0, int(previous.get("correct_count") or 0))
                + (1 if correct else 0)
            )
            theta_sum = float(previous.get("theta_sum") or 0.0) + float(theta)
            mean_theta = theta_sum / exposure
            smoothed_p = (correct_count + 1.0) / (exposure + 2.0)
            logit = math.log(smoothed_p / (1.0 - smoothed_p))
            try:
                discrimination = float(question.get("discrimination") or 0.95)
            except (TypeError, ValueError):
                discrimination = 0.95
            empirical = max(
                -3.9,
                min(
                    3.9,
                    mean_theta - logit / max(0.35, discrimination),
                ),
            )
            row = {
                "question_id": _text(question.get("id")),
                "source": _text(question.get("source")),
                "exposure_count": exposure,
                "correct_count": correct_count,
                "theta_sum": round(theta_sum, 6),
                "empirical_difficulty": round(empirical, 4),
                "difficulty_prior": float(question.get("difficulty") or 0.0),
                "calibration_status": (
                    "calibrated"
                    if exposure >= CALIBRATION_MIN_EXPOSURE
                    else "calibrating"
                ),
                "last_calibrated_at": _now(),
            }
            items[key] = row
            atomic_write_json(
                self.path,
                {
                    "version": 1,
                    "updated_at": _now(),
                    "items": items,
                },
            )
            return {
                "content_key": key,
                **row,
            }
