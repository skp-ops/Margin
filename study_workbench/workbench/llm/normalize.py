"""Study JSON normalization: fences, exercises, and paragraph anchors."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import random
import re
from typing import Any

from workbench.core.common import list_value as _as_list, strict_text_value as _text
from workbench.llm.errors import ModelError
from workbench.llm.prompts import (
    EXERCISE_LEVEL_LABELS,
    exercise_bounds,
    normalize_exercise_level,
)
from workbench.llm.units import _number


def _strip_fence(text: str) -> str:
    value = text.strip().lstrip("\ufeff")
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", value, re.IGNORECASE | re.DOTALL)
    if match:
        return match.group(1).strip()
    if value.lower().startswith("json\n"):
        return value[5:].strip()
    return value


def _remove_trailing_commas(text: str) -> str:
    return re.sub(r",(\s*[}\]])", r"\1", text)


def extract_json_object(text: str) -> dict:
    value = _strip_fence(text)
    decoder = json.JSONDecoder()
    starts = [index for index, char in enumerate(value) if char == "{"]
    for start in starts:
        try:
            parsed, _ = decoder.raw_decode(value[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    repaired = _remove_trailing_commas(value)
    for start in [index for index, char in enumerate(repaired) if char == "{"]:
        try:
            parsed, _ = decoder.raw_decode(repaired[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    excerpt = value[:600].replace("\n", " ")
    raise ModelError(
        "模型没有返回可解析的精读 JSON。可以重试，或换用更擅长结构化输出的模型。",
        422,
        excerpt,
        kind="json",
        raw_response=value[:60000],
    )


def _dict_list(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _normalize_alt(value: Any) -> dict:
    output = {"expr": "", "usage": "", "example": ""}
    if isinstance(value, dict):
        output = {
            "expr": _text(value.get("expr") or value.get("expression")),
            "usage": _text(value.get("usage") or value.get("note")),
            "example": _text(value.get("example") or value.get("example_en")),
        }
    else:
        output["expr"] = _text(value)
    # The upstream renderer treats a non-empty object as content. Keep missing
    # alternatives as {} so it does not draw an empty upgrade box.
    return output if any(output.values()) else {}


def _normalize_choice_answer(exercise: dict, options: list[Any]) -> str:
    """Map every validator-accepted answer form to a canonical option letter.

    Conventions:
    - A canonical letter (``"A"``..) always wins when present.
    - Numeric ``answer`` / ``answer_index`` / ``correct`` values are one-based
      (``1..len(options)``), matching the compatibility endpoints the aliases
      exist for; ``0`` is tolerated as the first option. The validator accepts
      the same value range, so nothing accepted by validation can crash here.
    - A value matching an option's text is resolved as a last resort.
    """
    answer = exercise.get("answer")
    answer_index = exercise.get("answer_index")
    if answer_index is None:
        answer_index = exercise.get("correct")
    option_count = len(options)
    letter_answer = _text(answer).upper()
    if letter_answer in {chr(65 + index) for index in range(option_count)}:
        return letter_answer
    for candidate in (answer_index, answer):
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int):
            number = candidate
        elif isinstance(candidate, float) and candidate.is_integer():
            number = int(candidate)
        else:
            candidate_text = _text(candidate)
            if not candidate_text.isdigit():
                continue
            number = int(candidate_text)
        if 1 <= number <= option_count:
            return chr(64 + number)
        if number == 0:
            return "A"
    for index, option in enumerate(options, start=0):
        option_text = _text(option.get("text") if isinstance(option, dict) else option)
        if letter_answer == option_text.upper():
            return chr(65 + index)
    return ""


def _normalize_exercise(raw: Any, paragraph_index: int | None = None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    exercise = copy.deepcopy(raw)
    ex_type = _text(exercise.get("type")).lower().replace("-", "_")
    aliases = {
        "multiple_choice": "choice",
        "translation": "c2e",
        "chinese_to_english": "c2e",
        "grammar_correction": "correction",
    }
    ex_type = aliases.get(ex_type, ex_type)
    if ex_type not in {"choice", "cloze", "correction", "paraphrase", "c2e", "speaking", "writing", "recall"}:
        ex_type = "cloze"
    exercise["type"] = ex_type
    exercise["prompt_cn"] = _text(exercise.get("prompt_cn") or exercise.get("prompt"))
    exercise["prompt_en"] = _text(exercise.get("prompt_en") or exercise.get("question_en"))
    exercise["hints"] = [_text(item) for item in _as_list(exercise.get("hints")) if _text(item)]
    exercise["explanation"] = _text(exercise.get("explanation"))
    if paragraph_index is not None:
        exercise["_paragraph"] = paragraph_index
    if ex_type == "choice":
        options = _as_list(exercise.get("options"))
        normalized_options = []
        for option in options:
            if isinstance(option, dict):
                normalized_options.append(_text(option.get("text") or option.get("label")))
            else:
                normalized_options.append(_text(option))
        normalized_options = [option for option in normalized_options if option]
        exercise["options"] = normalized_options
        answer = _normalize_choice_answer(exercise, normalized_options)
        if answer:
            exercise["answer"] = answer
        # The renderer trusts only the letter answer. Numeric aliases use
        # different bases here (one-based) and in the renderer (zero-based),
        # so keeping them would produce two data-correct options (spec 4.5).
        exercise.pop("answer_index", None)
        exercise.pop("correct", None)
        if len(normalized_options) not in {3, 4} or not answer:
            raise ModelError(
                f"第 {paragraph_index or '文章级'} 段的选择题格式不完整：需要 3-4 个选项且恰好一个有效答案。",
                422,
                kind="validation",
            )
    else:
        exercise["answer_en"] = _text(
            exercise.get("answer_en") or exercise.get("reference") or exercise.get("answer")
        )
    return exercise


_EXERCISE_TYPES = {
    "choice",
    "cloze",
    "correction",
    "paraphrase",
    "c2e",
    "speaking",
    "writing",
    "recall",
}
_EXERCISE_TYPE_ALIASES = {
    "multiple_choice": "choice",
    "translation": "c2e",
    "chinese_to_english": "c2e",
    "grammar_correction": "correction",
}
_EXERCISE_TYPE_LABELS = {
    "choice": "选择题",
    "cloze": "填空题",
    "correction": "改错题",
    "paraphrase": "改写题",
    "c2e": "中译英练习",
    "speaking": "口语练习",
    "writing": "写作练习",
    "recall": "回忆题",
}


def _infer_exercise_type(item: dict, *, fallback: str) -> str:
    ex_type = _text(item.get("type")).lower().replace("-", "_")
    ex_type = _EXERCISE_TYPE_ALIASES.get(ex_type, ex_type)
    if ex_type in _EXERCISE_TYPES:
        return ex_type
    if len(_as_list(item.get("options"))) >= 3:
        return "choice"
    return fallback


def prepare_study_for_validation(data: Any) -> Any:
    """Fill inferable exercise fields and prune unusable items pre-validation.

    Very long segments can make a model omit fields that are trivially
    inferable (exercise ``type`` / ``prompt_cn`` / answer aliases). The repair
    loop may only replace existing fields, so it can never fix a missing one;
    filling them deterministically keeps the article instead of failing the
    whole job. Items that stay unusable (no answer at all, a short sentence
    that is not an exact quote) are dropped so the rest of the study survives.
    """
    if not isinstance(data, dict):
        return data
    prepared = copy.deepcopy(data)

    def prepare_items(container: dict, key: str, fallback_type: str) -> None:
        items = container.get(key)
        if not isinstance(items, list):
            return
        cleaned: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            ex_type = _infer_exercise_type(item, fallback=fallback_type)
            item["type"] = ex_type
            prompt_cn = _text(item.get("prompt_cn") or item.get("prompt"))
            prompt_en = _text(item.get("prompt_en") or item.get("question_en"))
            if not prompt_cn:
                prompt_cn = (
                    prompt_en
                    or f"根据原文完成这道{_EXERCISE_TYPE_LABELS.get(ex_type, '练习')}。"
                )
            item["prompt_cn"] = prompt_cn
            if ex_type == "choice":
                has_answer = (
                    _text(item.get("answer"))
                    or item.get("answer_index") is not None
                    or item.get("correct") is not None
                )
                if not has_answer:
                    continue
            else:
                answer = _text(
                    item.get("answer_en")
                    or item.get("reference")
                    or item.get("answer")
                )
                if not answer:
                    continue
                item["answer_en"] = answer
            cleaned.append(item)
        container[key] = cleaned

    for paragraph in _as_list(prepared.get("paragraphs")):
        if not isinstance(paragraph, dict):
            continue
        source = re.sub(r"\s+", " ", _text(paragraph.get("en"))).strip()
        sentences = paragraph.get("short_sentences")
        if isinstance(sentences, list):
            kept: list[dict] = []
            for item in sentences:
                if not isinstance(item, dict):
                    continue
                en = re.sub(r"\s+", " ", _text(item.get("en"))).strip()
                if en and source and en not in source:
                    continue
                kept.append(item)
            paragraph["short_sentences"] = kept
        prepare_items(paragraph, "exercises", "cloze")
        prepare_items(paragraph, "c2e_practice", "c2e")
    prepare_items(prepared, "exercises", "cloze")
    return prepared


def _choice_exercises(data: dict):
    """Yield every choice exercise: paragraph-local first, then top-level."""
    for paragraph in _as_list(data.get("paragraphs")):
        for exercise in _as_list(paragraph.get("exercises")):
            if isinstance(exercise, dict) and exercise.get("type") == "choice":
                yield exercise
    for exercise in _as_list(data.get("exercises")):
        if isinstance(exercise, dict) and exercise.get("type") == "choice":
            yield exercise


def _balance_seed(data: dict) -> str:
    """Deterministic seed from the normalized paragraph text (spec 4.4)."""
    parts = []
    for paragraph in _as_list(data.get("paragraphs")):
        text = re.sub(r"\s+", " ", _text(paragraph.get("en"))).strip()
        parts.append(text)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def balance_choice_answers(data: dict, seed: str) -> dict:
    """Rebalance choice answers locally so A/B/C/D are used evenly.

    Implements the shuffled-bag algorithm from spec 4.4: only the option order
    changes, the correct option and every option's content stay identical, and
    the numeric aliases ``answer_index`` / ``correct`` are dropped so the
    renderer's letter-based single-correct marking cannot double-count.
    """
    rng = random.Random(seed)
    bag: list[str] = []
    last_target = ""
    for exercise in _choice_exercises(data):
        if exercise.get("_balanced"):
            continue
        options = list(exercise.get("options") or [])
        letters = [chr(65 + index) for index in range(len(options))]
        answer = _text(exercise.get("answer")).upper()
        if len(letters) < 2 or answer not in letters:
            continue
        while bag and bag[-1] not in letters:
            bag.pop()
        if not bag:
            bag = letters[:]
            rng.shuffle(bag)
            if bag[-1] == last_target and len(bag) > 1:
                bag[0], bag[-1] = bag[-1], bag[0]
        target = bag.pop()
        last_target = target
        correct_index = letters.index(answer)
        correct = options[correct_index]
        others = [
            option
            for index, option in enumerate(options)
            if index != correct_index
        ]
        rng.shuffle(others)
        position = letters.index(target)
        exercise["options"] = others[:position] + [correct] + others[position:]
        exercise["answer"] = target
        exercise.pop("answer_index", None)
        exercise.pop("correct", None)
        exercise["_balanced"] = True
    return data


def normalize_study(
    raw: Any,
    *,
    exercise_level: str | None = None,
) -> tuple[dict, list[str]]:
    """Normalize tolerant model output into the skill's JSON contract."""
    if not isinstance(raw, dict):
        raise ModelError("模型返回的顶层内容不是 JSON 对象。", 422, kind="validation")
    data = copy.deepcopy(raw)
    for wrapper in ("study", "data", "article"):
        nested = data.get(wrapper)
        if isinstance(nested, dict) and isinstance(nested.get("meta"), dict):
            data = copy.deepcopy(nested)
            break
    warnings: list[str] = []
    meta = data.get("meta")
    if not isinstance(meta, dict):
        raise ModelError("模型返回的 JSON 缺少 meta。", 422, kind="validation")
    meta["title_en"] = _text(meta.get("title_en"))
    meta["title_cn"] = _text(meta.get("title_cn"))
    meta["source"] = _text(meta.get("source"))
    meta["difficulty"] = _text(meta.get("difficulty")) or "外刊进阶 / C1"
    meta["category"] = _text(meta.get("category")) or "综合外刊"
    meta["background"] = _text(meta.get("background"))
    meta["reading_question"] = _text(meta.get("reading_question"))
    meta["argument_map"] = [
        {"label": _text(item.get("label")), "text": _text(item.get("text"))}
        for item in _dict_list(meta.get("argument_map"))
        if _text(item.get("text"))
    ][:5]
    if not meta["title_en"] and not meta["title_cn"]:
        raise ModelError("模型返回的精读 JSON 没有文章标题。", 422, kind="validation")
    if not meta["argument_map"]:
        warnings.append("论证地图为空，精读页的全局结构提示会较弱。")
    data["meta"] = meta

    paragraphs = _as_list(data.get("paragraphs"))
    if not paragraphs:
        raise ModelError("模型返回的 paragraphs 为空。", 422, kind="validation")
    normalized_paragraphs = []
    seen_indices: set[int] = set()
    for number, paragraph in enumerate(paragraphs, start=1):
        if not isinstance(paragraph, dict):
            raise ModelError(f"第 {number} 个段落不是 JSON 对象。", 422, kind="validation")
        para = copy.deepcopy(paragraph)
        try:
            index = int(para.get("index") or number)
        except (TypeError, ValueError):
            index = number
        if index in seen_indices:
            index = number
        seen_indices.add(index)
        para["index"] = index
        para["topic"] = _text(para.get("topic")) or f"第 {index} 段"
        para["reading_note"] = _text(para.get("reading_note"))
        para["en"] = _text(para.get("en"))
        para["cn"] = _text(para.get("cn"))
        if not para["en"]:
            raise ModelError(f"第 {index} 段缺少英文原文。", 422, kind="validation")
        if not para["cn"]:
            warnings.append(f"第 {index} 段缺少中文译文。")

        vocab = []
        for item in _dict_list(para.get("vocab")):
            entry = copy.deepcopy(item)
            entry["term"] = _text(entry.get("term"))
            if not entry["term"]:
                continue
            kind = _text(entry.get("kind")).lower().replace("-", "_")
            if kind not in {"word", "phrase", "short_sentence", "pattern"}:
                kind = "phrase" if len(re.findall(r"[A-Za-z]+", entry["term"])) > 1 else "word"
            tier = _text(entry.get("tier")).lower().replace("-", "_")
            if tier not in {"must_master", "writing_upgrade", "obscure"}:
                tier = "must_master"
            entry["kind"] = kind
            entry["tier"] = tier
            entry["phonetic"] = _text(entry.get("phonetic"))
            entry["pos"] = _text(entry.get("pos"))
            entry["meaning"] = _text(entry.get("meaning"))
            entry["example_en"] = _text(entry.get("example_en"))
            entry["example_cn"] = _text(entry.get("example_cn"))
            entry["writing_alt"] = _normalize_alt(entry.get("writing_alt"))
            entry["spoken_alt"] = _normalize_alt(entry.get("spoken_alt"))
            if not entry["writing_alt"].get("expr") or not entry["spoken_alt"].get("expr"):
                warnings.append(f"第 {index} 段的“{entry['term']}”缺少一个写作或口语替换表达。")
            vocab.append(entry)
        para["vocab"] = vocab

        sentences = []
        normalized_source = re.sub(r"\s+", " ", para["en"]).strip()
        for item in _dict_list(para.get("short_sentences")):
            entry = copy.deepcopy(item)
            entry["en"] = _text(entry.get("en"))
            entry["cn"] = _text(entry.get("cn"))
            entry["function"] = _text(entry.get("function"))
            entry["note"] = _text(entry.get("note"))
            if not entry["en"]:
                continue
            if re.sub(r"\s+", " ", entry["en"]).strip() not in normalized_source:
                warnings.append(f"第 {index} 段有一个短句并非原文精确摘录，已保留供检查。")
            sentences.append(entry)
        para["short_sentences"] = sentences[:2]

        grammar = []
        for item in _dict_list(para.get("grammar")):
            entry = copy.deepcopy(item)
            entry["point"] = _text(entry.get("point") or entry.get("pattern"))
            entry["quote"] = _text(entry.get("quote"))
            entry["explanation"] = _text(entry.get("explanation"))
            if entry["point"] or entry["explanation"]:
                grammar.append(entry)
        para["grammar"] = grammar

        exercises = []
        for item in _as_list(para.get("exercises")):
            normalized = _normalize_exercise(item, index)
            if normalized:
                exercises.append(normalized)
        para["exercises"] = exercises
        para["c2e_practice"] = [
            item for item in _as_list(para.get("c2e_practice")) if isinstance(item, dict)
        ]
        normalized_paragraphs.append(para)
    data["paragraphs"] = normalized_paragraphs

    top_exercises = []
    for item in _as_list(data.get("exercises")):
        normalized = _normalize_exercise(item)
        if normalized:
            top_exercises.append(normalized)
    data["exercises"] = top_exercises

    summary = data.get("vocab_summary")
    if not isinstance(summary, dict):
        summary = {}
    summary["notes"] = _text(summary.get("notes"))
    summary["extra_items"] = _dict_list(summary.get("extra_items"))
    data["vocab_summary"] = summary

    balance_choice_answers(data, _balance_seed(data))

    all_exercises = top_exercises + [
        exercise for para in normalized_paragraphs for exercise in para["exercises"]
    ]
    total_exercises = len(all_exercises) + sum(
        len(para["c2e_practice"]) for para in normalized_paragraphs
    )
    if exercise_level is not None:
        level = normalize_exercise_level(exercise_level)
        word_count = sum(
            len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", para["en"]))
            for para in normalized_paragraphs
        )
        lo, hi, _cap = exercise_bounds(level, word_count)
        if total_exercises < lo:
            warnings.append(
                f"本次仅生成 {total_exercises} 道练习，低于"
                f"「{EXERCISE_LEVEL_LABELS[level]}」档建议的 {lo}–{hi} 道。"
            )
    choice_total = sum(1 for item in all_exercises if item.get("type") == "choice")
    if total_exercises and round(100 * choice_total / total_exercises) < 40:
        warnings.append(
            f"选择题仅占 {round(100 * choice_total / total_exercises)}%，低于建议的 50%。"
        )
    types = {item.get("type") for item in all_exercises}
    if len(types) < 4:
        warnings.append(f"本次使用了 {len(types)} 种练习类型，少于建议的 4 种。")
    assign_exercise_paragraphs(data)
    return data, list(dict.fromkeys(warnings))


def _estimated_paragraph_count(text: str) -> int:
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    words = len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", text))
    return max(1, min(60, len(blocks) or math.ceil(words / 120)))


def assign_exercise_paragraphs(data: dict) -> dict:
    """Map top-level exercises to the paragraph they belong to.

    The renderer displays ``P-?`` when an exercise carries no ``_paragraph``
    value. Paragraph-local exercises already receive one during normalization;
    this helper back-fills top-level exercises by matching the exercise stem
    against the paragraph text, falling back to round-robin assignment.
    """
    paragraphs = _as_list(data.get("paragraphs"))
    paragraph_texts: list[str] = []
    paragraph_indices: list[int] = []
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            continue
        raw_index = paragraph.get("index")
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            continue
        paragraph_texts.append(
            re.sub(r"\s+", " ", _text(paragraph.get("en"))).strip().casefold()
        )
        paragraph_indices.append(index)
    if not paragraph_indices:
        return data

    def best_paragraph(prompt_en: Any) -> int | None:
        prompt = re.sub(r"\s+", " ", _text(prompt_en)).strip().casefold()
        if not prompt:
            return None
        for text, index in zip(paragraph_texts, paragraph_indices):
            if prompt in text:
                return index
        prompt_words = set(re.findall(r"[a-z]+", prompt))
        if len(prompt_words) < 2:
            return None
        best: int | None = None
        best_score = 0
        for text, index in zip(paragraph_texts, paragraph_indices):
            overlap = len(prompt_words & set(re.findall(r"[a-z]+", text)))
            if overlap > best_score:
                best, best_score = index, overlap
        return best if best_score >= 2 else None

    counter = 0
    for exercise in _as_list(data.get("exercises")):
        if not isinstance(exercise, dict):
            continue
        if exercise.get("_paragraph") not in {None, "", "-"}:
            continue
        assigned = best_paragraph(
            exercise.get("prompt_en") or exercise.get("question_en")
        )
        if assigned is None:
            assigned = paragraph_indices[counter % len(paragraph_indices)]
            counter += 1
        exercise["_paragraph"] = assigned
    return data


