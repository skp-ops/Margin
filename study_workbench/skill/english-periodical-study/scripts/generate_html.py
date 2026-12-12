#!/usr/bin/env python3
"""Generate a tabbed, interactive English periodical study guide from JSON."""

from __future__ import annotations

import argparse
import base64
import gzip
import html
import json
import re
from pathlib import Path
from typing import Any

try:
    from collins_dict import CollinsDictionary
except ImportError:
    CollinsDictionary = None


TIER_META = {
    "must_master": {
        "label": "重点掌握",
        "short": "核心",
        "desc": "高频核心表达，应能主动调用",
        "class": "tier-must",
    },
    "writing_upgrade": {
        "label": "表达进阶",
        "short": "进阶",
        "desc": "提升书面表达与语域切换的亮点",
        "class": "tier-upgrade",
    },
    "obscure": {
        "label": "低频识别",
        "short": "识别",
        "desc": "语境色彩强或低频，读懂即可",
        "class": "tier-obscure",
    },
}

VOCAB_KIND_META = {
    "word": {"label": "词汇", "class": "kind-word"},
    "phrase": {"label": "词组", "class": "kind-phrase"},
    "short_sentence": {"label": "短句", "class": "kind-sentence"},
    "pattern": {"label": "句式", "class": "kind-pattern"},
}

EXERCISE_META = {
    "choice": {"label": "语境选择", "class": "ex-choice", "open": False},
    "cloze": {"label": "语境填空", "class": "ex-cloze", "open": True},
    "correction": {"label": "纠错改写", "class": "ex-correction", "open": True},
    "paraphrase": {"label": "同义改写", "class": "ex-paraphrase", "open": True},
    "c2e": {"label": "主动中译英", "class": "ex-c2e", "open": True},
    "speaking": {"label": "口语微任务", "class": "ex-speaking", "open": True},
    "writing": {"label": "写作微任务", "class": "ex-writing", "open": True},
    "recall": {"label": "回想提取", "class": "ex-recall", "open": True},
}

VALID_TIERS = set(TIER_META)
VALID_KINDS = set(VOCAB_KIND_META)
VALID_EXERCISES = set(EXERCISE_META)


def esc(value: Any) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def exercise_prompt_texts(exercise: dict) -> tuple[str, str]:
    """Resolve Chinese and English stems across common model output aliases."""
    prompt_cn = next(
        (
            str(exercise.get(key) or "").strip()
            for key in ("prompt_cn", "question_cn", "stem_cn")
            if str(exercise.get(key) or "").strip()
        ),
        "",
    )
    prompt_en = next(
        (
            str(exercise.get(key) or "").strip()
            for key in ("prompt_en", "question_en", "stem_en")
            if str(exercise.get(key) or "").strip()
        ),
        "",
    )
    for key in ("instruction", "task", "question", "stem", "prompt"):
        value = str(exercise.get(key) or "").strip()
        if not value:
            continue
        if re.search(r"[\u3400-\u9fff]", value):
            prompt_cn = prompt_cn or value
        else:
            prompt_en = prompt_en or value
    return prompt_cn, prompt_en


def as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def safe_json_for_html(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def find_default_dict() -> tuple[Path | None, Path | None]:
    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir.parent / "dict" / "柯林斯高阶英汉词典.mdx",
        script_dir.parent / "dict" / "collins.sqlite",
    ]
    for path in candidates:
        if path.exists():
            return (None, path) if path.suffix == ".sqlite" else (path, None)
    return None, None


def _normalize_compare(text: str) -> str:
    return (
        re.sub(r"\s+", " ", str(text))
        .strip()
        .casefold()
        .replace("’", "'")
        .replace("“", '"')
        .replace("”", '"')
    )


def validate_data(data: dict) -> tuple[list[str], list[str]]:
    """Fail on structural errors and return useful editorial warnings."""
    errors = []
    warnings = []
    meta = data.get("meta") or {}
    if not str(meta.get("title_en", "")).strip():
        errors.append("meta.title_en is required")
    if not meta.get("argument_map"):
        warnings.append("meta.argument_map is empty; the reading overview will be less useful")
    paragraphs = as_list(data.get("paragraphs"))
    if not paragraphs:
        errors.append("paragraphs must contain at least one item")

    seen_indices = set()
    type_counts = {key: 0 for key in EXERCISE_META}
    for paragraph_number, paragraph in enumerate(paragraphs, start=1):
        idx = paragraph.get("index", paragraph_number)
        if idx in seen_indices:
            errors.append(f"duplicate paragraph index: {idx}")
        seen_indices.add(idx)
        if not str(paragraph.get("en", "")).strip():
            errors.append(f"paragraph {idx}: en is empty")
        if not str(paragraph.get("cn", "")).strip():
            warnings.append(f"paragraph {idx}: cn is empty")
        for item in as_list(paragraph.get("vocab")):
            term = str(item.get("term", "")).strip()
            if not term:
                errors.append(f"paragraph {idx}: a vocab item has no term")
                continue
            if item.get("tier", "must_master") not in VALID_TIERS:
                errors.append(f"paragraph {idx}, '{term}': invalid tier {item.get('tier')!r}")
            if vocabulary_kind(item) not in VALID_KINDS:
                errors.append(f"paragraph {idx}, '{term}': invalid kind")
        source_text = _normalize_compare(paragraph.get("en", ""))
        for sentence in as_list(paragraph.get("short_sentences")):
            quote = _normalize_compare(sentence.get("en", ""))
            if quote and quote not in source_text:
                errors.append(
                    f"paragraph {idx}: short_sentence is not an exact excerpt: "
                    f"{sentence.get('en', '')[:60]}"
                )
        for exercise in as_list(paragraph.get("exercises")):
            ex_type = exercise.get("type", "cloze")
            if ex_type not in VALID_EXERCISES:
                errors.append(f"paragraph {idx}: invalid exercise type {ex_type!r}")
                continue
            type_counts[ex_type] += 1
            options = as_list(exercise.get("options"))
            if ex_type == "choice":
                if len(options) < 3:
                    errors.append(f"paragraph {idx}: choice exercise needs at least 3 options")
                answer = str(exercise.get("answer", "")).strip()
                valid_labels = {chr(65 + i) for i in range(len(options))}
                if answer and answer not in valid_labels:
                    errors.append(
                        f"paragraph {idx}: choice answer {answer!r} is outside the option labels"
                    )
                if not answer and exercise.get("answer_index") is None:
                    errors.append(f"paragraph {idx}: choice exercise is missing an answer")
            elif not str(exercise.get("answer_en", exercise.get("reference", ""))).strip():
                warnings.append(f"paragraph {idx}: open exercise {ex_type!r} has no answer_en")

    used_types = sum(1 for count in type_counts.values() if count)
    if sum(type_counts.values()) and used_types < 4:
        warnings.append(
            "fewer than four exercise types are used; consider adding recall, paraphrase, speaking or writing"
        )
    return errors, warnings


def enrich_with_collins(data: dict, dictionary) -> dict:
    if not dictionary:
        return data
    for para in as_list(data.get("paragraphs")):
        for item in as_list(para.get("vocab")):
            term = str(item.get("term", "")).strip()
            if not term:
                continue
            entry = dictionary.lookup(term)
            if not entry:
                continue
            item["_collins_stars"] = entry.get("stars", "")
            senses = as_list(entry.get("senses"))
            if not senses:
                continue
            sense = senses[0]
            item["_collins_en_def"] = sense.get("en_def", "")
            item["_collins_grammar"] = sense.get("grammar", "")
            item["_collins_cn"] = sense.get("cn", "")
            examples = as_list(sense.get("examples"))
            if not item.get("example_en") and examples:
                item["example_en"] = examples[0].get("en", "")
                item["example_cn"] = examples[0].get("cn", "")
    return data


def vocabulary_kind(item: dict) -> str:
    kind = str(item.get("kind", "")).strip().lower().replace("-", "_")
    aliases = {
        "expression": "phrase",
        "phrase": "phrase",
        "word": "word",
        "sentence": "short_sentence",
        "short_sentence": "short_sentence",
        "pattern": "pattern",
        "structure": "pattern",
    }
    if kind in aliases:
        return aliases[kind]
    term = str(item.get("term", "")).strip()
    if re.search(r"(?:\.\.\.|\+|/|sb\.|sth\.)", term, re.IGNORECASE):
        return "pattern"
    if len(re.findall(r"[A-Za-z][A-Za-z'-]*", term)) > 1:
        return "phrase"
    return "word"


def tier_info(item: dict) -> dict:
    tier = item.get("tier", "must_master")
    return TIER_META.get(tier, TIER_META["must_master"])


def collect_vocab(data: dict) -> list[dict]:
    seen = set()
    items = []
    for para in as_list(data.get("paragraphs")):
        paragraph_index = para.get("index", "")
        paragraph_topic = para.get("topic", "")
        for source_item in as_list(para.get("vocab")):
            term = str(source_item.get("term", "")).strip()
            key = term.casefold()
            if not term or key in seen:
                continue
            seen.add(key)
            item = dict(source_item)
            item["_paragraph"] = paragraph_index
            item["_topic"] = paragraph_topic
            item["_kind"] = vocabulary_kind(item)
            items.append(item)
    for source_item in as_list((data.get("vocab_summary") or {}).get("extra_items")):
        term = str(source_item.get("term", "")).strip()
        key = term.casefold()
        if not term or key in seen:
            continue
        seen.add(key)
        item = dict(source_item)
        item["_paragraph"] = "-"
        item["_topic"] = "补充"
        item["_kind"] = vocabulary_kind(item)
        items.append(item)
    return items


def collect_short_sentences(data: dict) -> list[dict]:
    output = []
    for para in as_list(data.get("paragraphs")):
        for item in as_list(para.get("short_sentences")):
            entry = dict(item)
            entry["_paragraph"] = para.get("index", "")
            entry["_topic"] = para.get("topic", "")
            output.append(entry)
        for item in as_list(para.get("vocab")):
            if vocabulary_kind(item) != "short_sentence":
                continue
            output.append(
                {
                    "en": item.get("example_en") or item.get("term", ""),
                    "cn": item.get("meaning", ""),
                    "function": item.get("pos", "文章表达"),
                    "note": item.get("usage") or item.get("meaning", ""),
                    "_paragraph": para.get("index", ""),
                    "_topic": para.get("topic", ""),
                }
            )
    return output


def collect_patterns(data: dict) -> list[dict]:
    output = []
    for para in as_list(data.get("paragraphs")):
        for item in as_list(para.get("grammar")):
            entry = dict(item)
            entry["_paragraph"] = para.get("index", "")
            entry["_topic"] = para.get("topic", "")
            output.append(entry)
        for item in as_list(para.get("vocab")):
            if vocabulary_kind(item) != "pattern":
                continue
            output.append(
                {
                    "point": item.get("term", ""),
                    "quote": item.get("example_en", ""),
                    "explanation": item.get("meaning", ""),
                    "_paragraph": para.get("index", ""),
                    "_topic": para.get("topic", ""),
                }
            )
    return output


def collect_exercises(data: dict) -> list[dict]:
    output = []
    for para in as_list(data.get("paragraphs")):
        idx = para.get("index", "")
        for source in as_list(para.get("exercises")):
            item = dict(source)
            item.setdefault("type", "cloze")
            item["_paragraph"] = idx
            output.append(item)
        for source in as_list(para.get("c2e_practice")):
            output.append(
                {
                    "type": "c2e",
                    "prompt_cn": source.get("prompt_cn", ""),
                    "hints": source.get("hints", []),
                    "answer_en": source.get("answer_en", ""),
                    "explanation": source.get("explanation", ""),
                    "_paragraph": idx,
                }
            )
    for source in as_list(data.get("exercises")):
        item = dict(source)
        item.setdefault("type", "cloze")
        item["_paragraph"] = item.get("_paragraph", "-")
        output.append(item)
    for i, item in enumerate(output, start=1):
        item["_id"] = f"exercise-{i}"
    return output


def highlight_terms(text: str, vocab_items: list[dict]) -> str:
    output = esc(text)
    terms = sorted(
        {
            str(item.get("term", "")).strip()
            for item in vocab_items
            if vocabulary_kind(item) in {"word", "phrase"} and str(item.get("term", "")).strip()
        },
        key=len,
        reverse=True,
    )
    for term in terms:
        escaped_term = esc(term)
        pattern = re.compile(
            r"(?<![A-Za-z0-9_])(" + re.escape(escaped_term) + r")(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )
        output = pattern.sub(
            lambda match: (
                f'<button type="button" class="inline-term" data-lookup="{esc(term)}">'
                f"{match.group(1)}</button>"
            ),
            output,
            count=1,
        )
    return output


def render_alt(alt_data: Any, kind: str) -> str:
    if not alt_data:
        return ""
    label = "书面升级" if kind == "write" else "口语替换"
    tag_class = "tag-write" if kind == "write" else "tag-speak"
    if isinstance(alt_data, dict):
        expr = esc(alt_data.get("expr", ""))
        usage = esc(alt_data.get("usage", ""))
        example = esc(alt_data.get("example", ""))
    else:
        expr, usage, example = esc(alt_data), "", ""
    return f"""
    <div class="alt-box alt-{kind}">
      <div class="alt-heading"><span class="mini-tag {tag_class}">{label}</span><strong>{expr}</strong></div>
      {f'<p class="alt-usage">{usage}</p>' if usage else ''}
      {f'<p class="alt-example">{example}</p>' if example else ''}
    </div>
    """


def render_collins(item: dict) -> str:
    definition = esc(item.get("_collins_en_def", ""))
    grammar = esc(item.get("_collins_grammar", ""))
    if not definition and not grammar:
        return ""
    return f"""
    <div class="collins-block">
      <span class="mini-tag collins-tag">COLLINS</span>
      {f'<p>{definition.lstrip("; ")}</p>' if definition else ''}
      {f'<p class="grammar-note">{grammar}</p>' if grammar else ''}
    </div>
    """


def render_vocab_card(item: dict) -> str:
    term = esc(item.get("term", ""))
    kind = item["_kind"]
    kind_meta = VOCAB_KIND_META[kind]
    info = tier_info(item)
    phonetic = esc(item.get("phonetic", ""))
    pos = esc(item.get("pos", ""))
    meaning = esc(item.get("meaning", ""))
    stars = esc(item.get("_collins_stars", ""))
    example_en = esc(item.get("example_en", ""))
    example_cn = esc(item.get("example_cn", ""))
    alts = render_alt(item.get("writing_alt"), "write") + render_alt(item.get("spoken_alt"), "speak")
    para = esc(item.get("_paragraph", ""))
    search_text = esc(
        " ".join(
            str(item.get(key, ""))
            for key in ("term", "meaning", "pos", "phonetic", "_collins_cn", "_collins_en_def")
        )
    )
    return f"""
    <details class="analysis-card" data-kind="vocab-{kind}" data-paragraph-index="{para}" data-search="{search_text}">
      <summary>
        <div class="analysis-summary-main">
          <div class="term-line">
            <span class="mini-tag {kind_meta['class']}">{kind_meta['label']}</span>
            <strong class="analysis-term">{term}</strong>
            {f'<span class="stars">{stars}</span>' if stars else ''}
            {f'<span class="phonetic">{phonetic}</span>' if phonetic else ''}
            {f'<span class="pos-chip">{pos}</span>' if pos else ''}
          </div>
          <p class="analysis-preview">{meaning}</p>
        </div>
        <div class="analysis-summary-side">
          <span class="tier-badge {info['class']}">{info['label']}</span>
          <span class="para-link">P{para}</span>
          <span class="chevron">⌄</span>
        </div>
      </summary>
      <div class="analysis-body">
        {render_collins(item)}
        {f'<div class="example-line"><span class="line-label">例句</span><div><p class="example-en">{example_en}</p><p class="example-cn">{example_cn}</p></div></div>' if example_en else ''}
        <div class="alt-grid">{alts}</div>
      </div>
    </details>
    """


def render_short_sentence(item: dict) -> str:
    en = esc(item.get("en", ""))
    cn = esc(item.get("cn", ""))
    function = esc(item.get("function", "值得模仿的表达"))
    note = esc(item.get("note", ""))
    para = esc(item.get("_paragraph", ""))
    search_text = esc(f"{en} {cn} {function} {note}")
    return f"""
    <details class="analysis-card sentence-card" data-kind="vocab-short_sentence" data-paragraph-index="{para}" data-search="{search_text}">
      <summary>
        <div class="analysis-summary-main">
          <div class="term-line"><span class="mini-tag kind-sentence">短句</span><span class="function-chip">{function}</span></div>
          <p class="sentence-quote">{en}</p>
        </div>
        <div class="analysis-summary-side"><span class="para-link">P{para}</span><span class="chevron">⌄</span></div>
      </summary>
      <div class="analysis-body">
        <p class="sentence-translation">{cn}</p>
        {f'<p class="study-note"><strong>仿写提示：</strong>{note}</p>' if note else ''}
      </div>
    </details>
    """


def render_pattern(item: dict) -> str:
    point = esc(item.get("point", item.get("pattern", "")))
    quote = esc(item.get("quote", ""))
    explanation = esc(item.get("explanation", ""))
    example = esc(item.get("example", ""))
    para = esc(item.get("_paragraph", ""))
    search_text = esc(f"{point} {quote} {explanation} {example}")
    return f"""
    <details class="analysis-card pattern-card" data-kind="vocab-pattern" data-paragraph-index="{para}" data-search="{search_text}">
      <summary>
        <div class="analysis-summary-main">
          <div class="term-line"><span class="mini-tag kind-pattern">句式</span><strong class="pattern-title">{point}</strong></div>
          {f'<p class="analysis-preview">{quote}</p>' if quote else ''}
        </div>
        <div class="analysis-summary-side"><span class="para-link">P{para}</span><span class="chevron">⌄</span></div>
      </summary>
      <div class="analysis-body">
        <p class="pattern-explanation">{explanation}</p>
        {f'<div class="pattern-example"><span class="line-label">仿写</span><p>{example}</p></div>' if example else ''}
      </div>
    </details>
    """


def render_inline_analysis(para: dict) -> str:
    """Render the same paragraph-level analysis as a self-contained inline fold."""
    idx = para.get("index", "")
    entries: list[tuple[str, dict]] = []
    for source in as_list(para.get("vocab")):
        item = dict(source)
        item["_kind"] = vocabulary_kind(item)
        item["_paragraph"] = idx
        item["_topic"] = para.get("topic", "")
        entries.append((item["_kind"], item))
    for source in as_list(para.get("short_sentences")):
        item = dict(source)
        item["_paragraph"] = idx
        item["_topic"] = para.get("topic", "")
        entries.append(("short_sentence", item))
    for source in as_list(para.get("grammar")):
        item = dict(source)
        item["_paragraph"] = idx
        item["_topic"] = para.get("topic", "")
        entries.append(("pattern", item))
    if not entries:
        return ""

    kind_order = {"word": 0, "phrase": 1, "short_sentence": 2, "pattern": 3}
    entries.sort(key=lambda pair: kind_order.get(pair[0], 9))
    cards = []
    for kind, item in entries:
        if kind == "short_sentence":
            cards.append(render_short_sentence(item))
        elif kind == "pattern":
            cards.append(render_pattern(item))
        else:
            cards.append(render_vocab_card(item))

    counts = {
        "word": sum(1 for kind, _ in entries if kind in {"word", "phrase"}),
        "sentence": sum(1 for kind, _ in entries if kind == "short_sentence"),
        "pattern": sum(1 for kind, _ in entries if kind == "pattern"),
    }
    count_text = " · ".join(
        part
        for part in (
            f"词/组 {counts['word']}" if counts["word"] else "",
            f"短句 {counts['sentence']}" if counts["sentence"] else "",
            f"句式 {counts['pattern']}" if counts["pattern"] else "",
        )
        if part
    )
    return f"""
    <details class="inline-analysis-panel" id="inline-analysis-{esc(idx)}">
      <summary>
        <div><strong>本段解析</strong><span>{count_text}</span></div>
        <span class="fold-hint"><span class="when-closed">展开</span><span class="when-open">收起</span></span>
        <span class="chevron">⌄</span>
      </summary>
      <div class="inline-analysis-body">
        <div class="analysis-list">{''.join(cards)}</div>
      </div>
    </details>
    """


def render_topic_map(data: dict) -> str:
    items = as_list((data.get("meta") or {}).get("argument_map"))
    if not items:
        return ""
    cards = []
    for number, item in enumerate(items, start=1):
        cards.append(
            f"""
            <li>
              <div class="map-step-line">
                <span class="map-number">{number:02d}</span>
                <span class="map-step-label">STEP {number:02d}</span>
              </div>
              <strong>{esc(item.get('label', ''))}</strong>
              <p>{esc(item.get('text', ''))}</p>
            </li>
            """
        )
    return f"""
    <section class="argument-map-shell" aria-labelledby="argument-map-heading">
      <header class="argument-map-head">
        <div>
          <p class="eyebrow">ARGUMENT PATH</p>
          <h3 id="argument-map-heading">层层递进</h3>
        </div>
        <p>沿着论证路径阅读，先看文章如何展开，再进入逐段精读。</p>
      </header>
      <ol class="argument-map">{"".join(cards)}</ol>
    </section>
    """


_ROMAN_VALUES = [
    (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
    (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
    (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
]


def _roman_to_int(value: str) -> int | None:
    text = str(value or "").strip().upper()
    if not text:
        return None
    total = 0
    offset = 0
    for amount, numeral in _ROMAN_VALUES:
        while text.startswith(numeral, offset):
            total += amount
            offset += len(numeral)
    return total if offset == len(text) else None


def _chinese_number(value: int) -> str:
    """1-9999 → 中文数字（一二三四…），用于章节标题。"""
    digits = "零一二三四五六七八九"
    units = ["", "十", "百", "千"]
    if value <= 0:
        return str(value)
    parts = []
    number = value
    for unit in units:
        digit = number % 10
        number //= 10
        if digit:
            parts.append((digits[digit] if not (unit == "十" and digit == 1) else "") + unit)
    if number:
        parts.append(digits[number] + "万" if number < 10 else _chinese_number(number) + "万")
    return "".join(reversed(parts))


def chapter_label(title: str) -> str:
    """Turn a detected section heading into a novel-like chapter label.

    ``Chapter 2`` / ``Part IV`` / ``第3章`` keep their identity but get a
    Chinese numeral; anything else is shown verbatim.
    """
    text = str(title or "").strip()
    if not text:
        return "正文"
    match = re.match(r"^(chapter|part|book|section)\s+([\dIVXLCDM]+)", text, re.IGNORECASE)
    if match:
        number = int(match.group(2)) if match.group(2).isdigit() else _roman_to_int(match.group(2))
        kind = {"chapter": "章", "part": "部", "book": "卷", "section": "节"}[match.group(1).lower()]
        if number:
            return f"第{_chinese_number(number)}{kind}"
    match = re.match(r"^第\s*([一二三四五六七八九十百零\d]+)\s*([章节篇回部卷])", text)
    if match:
        raw = match.group(1)
        number = int(raw) if raw.isdigit() else next(
            (index for index, char in enumerate("一二三四五六七八九十百零") if char == raw),
            None,
        )
        if number is None:
            chinese = raw
        else:
            chinese = raw if "百" in raw or "十" in raw else _chinese_number(number)
        return f"第{chinese}{match.group(2)}"
    return text


def normalize_sections(sections: list[dict], paragraphs: list[dict]) -> list[dict]:
    """Normalize mixed legacy/new section ranges to sorted 1-based ranges."""
    rows = [row for row in sections if isinstance(row, dict)]
    if not rows:
        return []
    paragraph_indices: list[int] = []
    for position, paragraph in enumerate(paragraphs, start=1):
        try:
            paragraph_indices.append(int(paragraph.get("index") or position))
        except (TypeError, ValueError):
            paragraph_indices.append(position)
    if not paragraph_indices:
        return []
    minimum, maximum = min(paragraph_indices), max(paragraph_indices)
    try:
        zero_based = int(rows[0].get("start") or 0) == 0
    except (TypeError, ValueError):
        zero_based = False
    normalized = []
    for position, row in enumerate(rows, start=1):
        try:
            start = int(row.get("start"))
            end = int(row.get("end") if row.get("end") is not None else start)
        except (TypeError, ValueError):
            continue
        if zero_based:
            start += 1
            end += 1
        start = max(minimum, start)
        end = min(maximum, max(start, end))
        if start > maximum or end < minimum:
            continue
        normalized.append(
            {
                "title": str(row.get("title") or f"Chapter {position}").strip(),
                "start": start,
                "end": end,
            }
        )
    normalized = sorted(normalized, key=lambda row: (row["start"], row["end"]))
    labels = [chapter_label(row.get("title")) for row in normalized]
    if len(labels) != len(set(labels)):
        for position, row in enumerate(normalized, start=1):
            row["title"] = f"Chapter {position}"
    return normalized


def render_chapter_nav(sections: list[dict]) -> str:
    """Render one page button per parsed section."""
    if not sections:
        return ""
    buttons = []
    for index, row in enumerate(sections):
        active = " active" if index == 0 else ""
        current = ' aria-current="page"' if index == 0 else ""
        buttons.append(
            f'<button type="button" class="chapter-block{active}" '
            f'data-section-index="{index}" data-section-start="{row["start"]}" '
            f'data-section-end="{row["end"]}"{current}>'
            f"<b>{esc(chapter_label(row.get('title')))}</b>"
            f'<small>第 {row["start"]}–{row["end"]} 段</small></button>'
        )
    return (
        f'<nav class="chapter-nav" aria-label="精读章节分页">'
        f'{"".join(buttons)}</nav>'
    )


def fallback_chapter_sections(data: dict, paragraphs: list[dict]) -> list[dict]:
    """Give legacy long studies a chapter index without changing their JSON."""
    workspace = data.get("_workspace") if isinstance(data.get("_workspace"), dict) else {}
    source_words = int(workspace.get("source_text_words") or 0)
    if source_words <= 3_000 or len(paragraphs) < 2:
        return []
    chapter_count = min(len(paragraphs), 12)
    chunk_size = (len(paragraphs) + chapter_count - 1) // chapter_count
    sections = []
    for number, position in enumerate(range(0, len(paragraphs), chunk_size), start=1):
        group = paragraphs[position : position + chunk_size]
        if not group:
            continue
        start = int(group[0].get("index") or position + 1)
        end = int(group[-1].get("index") or position + len(group))
        sections.append({"title": f"Chapter {number}", "start": start, "end": end})
    return sections


def render_paragraph(para: dict, total: int, position: int) -> str:
    idx = para.get("index", position + 1)
    topic = esc(para.get("topic", f"段落 {idx}"))
    en = highlight_terms(para.get("en", ""), as_list(para.get("vocab")))
    cn = esc(para.get("cn", ""))
    vocab_count = len(as_list(para.get("vocab")))
    sentence_count = len(as_list(para.get("short_sentences")))
    pattern_count = len(as_list(para.get("grammar")))
    exercise_count = len(as_list(para.get("exercises"))) + len(as_list(para.get("c2e_practice")))
    note = esc(para.get("reading_note", ""))
    stats = []
    if vocab_count:
        stats.append(f'<span>词/组 {vocab_count}</span>')
    if sentence_count:
        stats.append(f"<span>短句 {sentence_count}</span>")
    if pattern_count:
        stats.append(f"<span>句式 {pattern_count}</span>")
    if exercise_count:
        stats.append(f"<span>练习 {exercise_count}</span>")
    stats_html = "".join(stats) or "<span>仅译文</span>"
    inline_analysis = render_inline_analysis(para)
    return f"""
    <article class="reading-card" id="para-{esc(idx)}" data-paragraph="{esc(position)}" data-paragraph-index="{esc(idx)}">
      <header class="reading-head">
        <div class="paragraph-index"><span>{idx:02d}</span><small>/ {max(total, 1):02d}</small></div>
        <div class="paragraph-title-wrap">
          <p class="eyebrow">PARAGRAPH {idx}</p>
          <h3>{topic}</h3>
        </div>
        <div class="reading-stats">{stats_html}</div>
      </header>
      <p class="english-text">{en}</p>
      {f'<p class="reading-note"><strong>阅读抓手：</strong>{note}</p>' if note else ''}
      <div class="translation-fold">
        <button type="button" class="paragraph-action-button translation-toggle"
                data-translation-toggle aria-controls="translation-{esc(idx)}"
                aria-expanded="false">
          <span>中文译文</span>
          <span class="fold-hint">需要时展开</span>
          <span class="chevron" aria-hidden="true">⌄</span>
        </button>
        <div class="translation-content" id="translation-{esc(idx)}" hidden>
        <p class="chinese-text">{cn}</p>
        </div>
      </div>
      <footer class="paragraph-actions">
        <button type="button" class="paragraph-action-button" data-goto-view="practice" data-paragraph-jump="{esc(idx)}">
          <span>练本段表达</span><span class="action-arrow" aria-hidden="true">→</span>
        </button>
      </footer>
      {inline_analysis}
    </article>
    """


def render_analysis(data: dict) -> str:
    vocab = collect_vocab(data)
    sentences = collect_short_sentences(data)
    patterns = collect_patterns(data)
    items_by_para: dict[str, list[tuple[str, dict]]] = {}
    for item in vocab:
        items_by_para.setdefault(str(item.get("_paragraph", "")), []).append((item["_kind"], item))
    for item in sentences:
        items_by_para.setdefault(str(item.get("_paragraph", "")), []).append(("short_sentence", item))
    for item in patterns:
        items_by_para.setdefault(str(item.get("_paragraph", "")), []).append(("pattern", item))

    groups = []
    for para in as_list(data.get("paragraphs")):
        idx = str(para.get("index", ""))
        entries = items_by_para.get(idx, [])
        if not entries:
            continue
        kind_order = {"word": 0, "phrase": 1, "short_sentence": 2, "pattern": 3}
        entries.sort(key=lambda pair: kind_order.get(pair[0], 9))
        cards = []
        for kind, item in entries:
            if kind == "short_sentence":
                cards.append(render_short_sentence(item))
            elif kind == "pattern":
                cards.append(render_pattern(item))
            else:
                cards.append(render_vocab_card(item))
        topic = esc(para.get("topic", f"段落 {idx}"))
        groups.append(
            f"""
            <section class="analysis-group" data-group-paragraph="{esc(idx)}">
              <div class="group-heading"><span>P{esc(idx)}</span><h3>{topic}</h3></div>
              <div class="analysis-list">{''.join(cards)}</div>
            </section>
            """
        )

    counts = {
        "all": len(vocab) + len(sentences) + len(patterns),
        "word": sum(1 for item in vocab if item["_kind"] == "word"),
        "phrase": sum(1 for item in vocab if item["_kind"] == "phrase"),
        "short_sentence": len(sentences),
        "pattern": len(patterns),
    }
    return f"""
    <section class="view-panel" id="view-analysis" aria-labelledby="tab-analysis">
      <div class="section-intro">
        <div>
          <p class="eyebrow">LANGUAGE LAB</p>
          <h2>词语与句式</h2>
          <p>按“词 → 组 → 句 → 式”逐层提取。每个卡片默认收起，需要时再展开。</p>
        </div>
        <div class="analysis-search-wrap">
          <label class="sr-only" for="analysis-search">搜索解析</label>
          <input type="search" id="analysis-search" class="search-input" placeholder="搜索词汇、释义或句式…">
        </div>
      </div>
      <div class="filter-row" role="tablist" aria-label="解析分类">
        <button type="button" class="filter-pill active" data-analysis-filter="all">全部 <span data-analysis-count="all">{counts['all']}</span></button>
        <button type="button" class="filter-pill" data-analysis-filter="word">词汇 <span data-analysis-count="word">{counts['word']}</span></button>
        <button type="button" class="filter-pill" data-analysis-filter="phrase">词组 <span data-analysis-count="phrase">{counts['phrase']}</span></button>
        <button type="button" class="filter-pill" data-analysis-filter="short_sentence">短句 <span data-analysis-count="short_sentence">{counts['short_sentence']}</span></button>
        <button type="button" class="filter-pill" data-analysis-filter="pattern">句式 <span data-analysis-count="pattern">{counts['pattern']}</span></button>
      </div>
      <div id="analysis-groups">{''.join(groups)}</div>
      <div class="empty-state" id="analysis-empty" hidden>没有匹配的解析，换个关键词试试。</div>
    </section>
    """


def option_rows(exercise: dict) -> list[dict]:
    raw_options = as_list(exercise.get("options"))
    correct = str(exercise.get("answer", "")).strip()
    correct_index = exercise.get("answer_index")
    output = []
    for index, option in enumerate(raw_options):
        if isinstance(option, dict):
            text = str(option.get("text", option.get("label", "")))
            label = str(option.get("key", option.get("id", chr(65 + index))))
        else:
            text = str(option)
            label = chr(65 + index)
        is_correct = False
        if isinstance(correct_index, int) and index == correct_index:
            is_correct = True
        elif correct in {label, chr(65 + index), text}:
            is_correct = True
        output.append({"label": label, "text": text, "correct": is_correct})
    return output


def render_exercise(exercise: dict, number: int) -> str:
    ex_type = exercise.get("type", "cloze")
    meta = EXERCISE_META.get(ex_type, EXERCISE_META["cloze"])
    prompt_cn_raw, prompt_en_raw = exercise_prompt_texts(exercise)
    prompt_cn = esc(prompt_cn_raw)
    prompt_en = esc(prompt_en_raw)
    summary_prompt = prompt_cn or prompt_en or esc(f"请完成这道{meta['label']}。")
    hints = [esc(hint) for hint in as_list(exercise.get("hints")) if hint]
    answer = esc(
        exercise.get("answer_en")
        or exercise.get("reference")
        or (exercise.get("answer") if not as_list(exercise.get("options")) else "")
    )
    explanation = esc(exercise.get("explanation", ""))
    paragraph = esc(exercise.get("_paragraph", "-"))
    ex_id = esc(exercise["_id"])
    hint_html = (
        '<div class="exercise-hints"><span>提示</span>'
        + "".join(f"<code>{hint}</code>" for hint in hints)
        + "</div>"
        if hints
        else ""
    )
    if ex_type == "choice":
        options = option_rows(exercise)
        options_html = "".join(
            f'<button type="button" class="option-button" data-correct="{"true" if option["correct"] else "false"}">'
            f'<span>{esc(option["label"])}</span>{esc(option["text"])}</button>'
            for option in options
        )
        task_html = f'<div class="option-list" role="group" aria-label="选项">{options_html}</div><p class="choice-feedback" aria-live="polite"></p>'
    else:
        task_html = f"""
        <label class="sr-only" for="{ex_id}-input">作答</label>
        <textarea id="{ex_id}-input" class="exercise-input" rows="3" placeholder="先自己写，再对照参考表达…"></textarea>
        <button type="button" class="btn btn-small reveal-answer" aria-expanded="false">对照参考</button>
        """
    explanation_html = f'<p class="answer-explanation">{explanation}</p>' if explanation else ""
    answer_html = (
        f'<div class="reference-answer" hidden><span class="line-label">参考</span>'
        f"<p>{answer}</p>{explanation_html}</div>"
        if answer or explanation
        else ""
    )
    confidence_html = f"""
    <div class="confidence-row" hidden>
      <span>这次掌握得怎么样？</span>
      <button type="button" data-confidence="again">还要重练</button>
      <button type="button" data-confidence="fuzzy">有点模糊</button>
      <button type="button" data-confidence="easy">已经会用</button>
    </div>
    """
    return f"""
    <details class="exercise-card" data-exercise-id="{ex_id}" data-type="{esc(ex_type)}" data-paragraph="{paragraph}" data-paragraph-index="{paragraph}">
      <summary>
        <div class="exercise-number">{number:02d}</div>
        <div class="exercise-summary-text">
          <span class="mini-tag {meta['class']}">{meta['label']}</span>
          <p>{summary_prompt}</p>
        </div>
        <div class="exercise-summary-meta"><span>P{paragraph}</span><span class="chevron">⌄</span></div>
      </summary>
      <div class="exercise-body">
        {f'<p class="prompt-en">{prompt_en}</p>' if prompt_cn and prompt_en and prompt_en != prompt_cn else ''}
        {hint_html}
        {task_html}
        {answer_html}
        {confidence_html}
      </div>
    </details>
    """


def render_practice(data: dict) -> str:
    exercises = collect_exercises(data)
    counts = {key: 0 for key in EXERCISE_META}
    for item in exercises:
        ex_type = item.get("type", "cloze")
        if ex_type in counts:
            counts[ex_type] += 1
    filters = [
        ("all", "混合练习", len(exercises)),
        ("choice", "语境选择", counts["choice"]),
        ("cloze", "语境填空", counts["cloze"]),
        ("paraphrase", "同义改写", counts["paraphrase"]),
        ("correction", "纠错改写", counts["correction"]),
        ("c2e", "中译英", counts["c2e"]),
        ("speaking", "口语", counts["speaking"]),
        ("writing", "写作", counts["writing"]),
    ]
    filter_html = "".join(
        f'<button type="button" class="filter-pill {"active" if key == "all" else ""}" '
        f'data-exercise-filter="{key}">{label} <span data-practice-count="{key}">{count}</span></button>'
        for key, label, count in filters
        if key == "all" or count
    )
    exercise_html = "".join(render_exercise(item, number) for number, item in enumerate(exercises, start=1))
    return f"""
    <section class="view-panel" id="view-practice" aria-labelledby="tab-practice">
      <div class="section-intro practice-intro">
        <div>
          <p class="eyebrow">ACTIVE RECALL</p>
          <h2>主动练习</h2>
          <p>混合选择、填空、改写、翻译和输出任务。每个题先作答，再对照参考答案。</p>
        </div>
        <div class="review-progress">
          <div class="progress-label"><span>已标记掌握</span><strong id="practice-progress-text">0 / {len(exercises)}</strong></div>
          <div class="progress-track"><span id="practice-progress-bar"></span></div>
          <button type="button" class="btn btn-ghost btn-small" id="reset-practice">清除记录</button>
        </div>
      </div>
      <div class="filter-row practice-filters" role="tablist" aria-label="练习类型">{filter_html}</div>
      <div id="exercise-list">{exercise_html}</div>
      <div class="empty-state" id="exercise-empty" hidden>没有匹配的练习题。</div>
    </section>
    """


def render_summary(data: dict, vocab: list[dict]) -> str:
    counts = {key: 0 for key in TIER_META}
    for item in vocab:
        tier = item.get("tier", "must_master")
        if tier in counts:
            counts[tier] += 1
    rows = []
    for item in sorted(
        vocab,
        key=lambda entry: (
            {"must_master": 0, "writing_upgrade": 1, "obscure": 2}.get(entry.get("tier"), 9),
            str(entry.get("term", "")).casefold(),
        ),
    ):
        info = tier_info(item)
        term = esc(item.get("term", ""))
        meaning = esc(item.get("meaning", ""))
        phonetic = esc(item.get("phonetic", ""))
        pos = esc(item.get("pos", ""))
        paragraph = esc(item.get("_paragraph", "-"))
        kind_meta = VOCAB_KIND_META[item["_kind"]]
        rows.append(
            f"""
            <tr class="summary-row" data-tier="{esc(item.get('tier', 'must_master'))}" data-term="{esc(str(item.get('term', '')).lower())}" data-paragraph-index="{paragraph}">
              <td><input type="checkbox" class="mastered-check" data-key="{esc(str(item.get('term', '')).lower())}" aria-label="标记已掌握"></td>
              <td><div class="summary-term">{term}</div><div class="summary-meta">{phonetic} {pos}</div></td>
              <td><span class="mini-tag {kind_meta['class']}">{kind_meta['label']}</span></td>
              <td><span class="tier-badge {info['class']}">{info['label']}</span></td>
              <td>{meaning}</td>
              <td>P{paragraph}</td>
            </tr>
            """
        )
    notes = esc((data.get("vocab_summary") or {}).get("notes", ""))
    return f"""
    <section class="view-panel" id="view-vocab" aria-labelledby="tab-vocab">
      <div class="section-intro">
        <div>
          <p class="eyebrow">MASTER LIST</p>
          <h2>词汇总表</h2>
          <p>{notes or '先筛出核心表达，再按掌握程度逐项清理。'}</p>
        </div>
        <button type="button" class="btn btn-primary" id="copy-vocab-btn">复制生词本</button>
      </div>
      <div class="tier-strip">
        <span class="tier-badge tier-must">重点 <b data-vocab-count="must_master">{counts['must_master']}</b></span>
        <span class="tier-badge tier-upgrade">进阶 <b data-vocab-count="writing_upgrade">{counts['writing_upgrade']}</b></span>
        <span class="tier-badge tier-obscure">识别 <b data-vocab-count="obscure">{counts['obscure']}</b></span>
      </div>
      <div class="table-controls">
        <div class="filter-row">
          <button type="button" class="filter-pill active" data-vocab-filter="all">全部</button>
          <button type="button" class="filter-pill" data-vocab-filter="must_master">重点掌握</button>
          <button type="button" class="filter-pill" data-vocab-filter="writing_upgrade">表达进阶</button>
          <button type="button" class="filter-pill" data-vocab-filter="obscure">低频识别</button>
        </div>
        <input type="search" class="search-input" id="vocab-search" placeholder="筛选词汇或释义…">
      </div>
      <div class="table-wrap">
        <table class="vocab-table">
          <thead><tr><th>已会</th><th>表达</th><th>类型</th><th>分级</th><th>语境义</th><th>段落</th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>
      </div>
    </section>
    """


def build_glossary(vocab: list[dict]) -> dict:
    output = {}
    for item in vocab:
        key = str(item.get("term", "")).strip().casefold()
        if not key:
            continue
        output[key] = {
            "term": item.get("term", ""),
            "phonetic": item.get("phonetic", ""),
            "pos": item.get("pos", ""),
            "meaning": item.get("meaning", ""),
            "example": item.get("example_en", ""),
            "exampleCn": item.get("example_cn", ""),
            "paragraph": item.get("_paragraph", ""),
            "tier": tier_info(item)["label"],
            "kind": VOCAB_KIND_META[item["_kind"]]["label"],
        }
    return output


def build_tsv(vocab: list[dict]) -> str:
    lines = ["Term\tPhonetic\tPOS\tKind\tTier\tMeaning\tParagraph"]
    for item in vocab:
        values = [
            item.get("term", ""),
            item.get("phonetic", ""),
            item.get("pos", ""),
            VOCAB_KIND_META[item["_kind"]]["label"],
            tier_info(item)["label"],
            item.get("meaning", ""),
            item.get("_paragraph", ""),
        ]
        lines.append("\t".join(str(value).replace("\t", " ").replace("\n", " ") for value in values))
    return "\n".join(lines)


def ensure_browser_dictionary_cache(dictionary, cache_path: Path | None = None) -> Path | None:
    """Build the compressed browser index once and reuse it across all articles."""
    if not dictionary or not cache_path:
        return None
    if cache_path and cache_path.exists():
        source_mtime = max(
            path.stat().st_mtime
            for path in (getattr(dictionary, "mdx_path", None), getattr(dictionary, "db_path", None))
            if path and Path(path).exists()
        )
        if cache_path.stat().st_mtime >= source_mtime:
            return cache_path
    items = dictionary.browser_index()
    if not items:
        return None
    raw = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=7)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(compressed)
    return cache_path


def browser_dictionary_base64(dictionary, cache_path: Path | None = None) -> str:
    cache = ensure_browser_dictionary_cache(dictionary, cache_path)
    return base64.b64encode(cache.read_bytes()).decode("ascii") if cache else ""


def ensure_external_dictionary_script(cache_path: Path | None) -> Path | None:
    """Create one shared classic-script dictionary file usable by many local HTML files."""
    if not cache_path or not cache_path.exists():
        return None
    script_path = cache_path.with_name(cache_path.name.removesuffix(".json.gz") + ".js")
    if script_path.exists() and script_path.stat().st_mtime >= cache_path.stat().st_mtime:
        return script_path
    encoded = base64.b64encode(cache_path.read_bytes()).decode("ascii")
    script_path.write_text(
        f'window.__PERIODICAL_COLLINS_DICT_B64__ = "{encoded}";\n',
        encoding="utf-8",
    )
    return script_path


def load_asset(name: str) -> str:
    path = Path(__file__).resolve().parent.parent / "assets" / name
    return path.read_text(encoding="utf-8")


def load_brand_mark() -> str:
    """Inline the Margin mark so the page stays a single self-contained file."""
    try:
        svg = load_asset("logo-mark.svg").strip()
    except OSError:
        return '<span class="brand-mark">M</span>'
    svg = svg.replace('fill="#172033"', 'fill="currentColor"')
    svg = svg.replace('fill="#d85a43"', 'class="mark-accent"')
    return f'<span class="brand-mark">{svg}</span>'


def render_dictionary_mode_notice(mode: str, source_path: str = "") -> str:
    if mode == "embedded":
        return """
        <div class="dictionary-mode-card is-embedded">
          <strong>词典已内嵌</strong>
          <p>完整离线词典已写入本 HTML，可单独移动文件，无需源词典。</p>
        </div>
        """
    if mode == "external":
        return f"""
        <div class="dictionary-mode-card is-external">
          <strong>本地词典未内嵌</strong>
          <code>{esc(source_path)}</code>
          <p>完整离线查询读取上述共享词典脚本。请勿移动或重命名词典；若浏览器限制本地脚本加载，将回退到在线查询。</p>
        </div>
        """
    return """
    <div class="dictionary-mode-card is-none">
      <strong>未配置离线词典</strong>
      <p>使用本篇词表与在线词典查询。</p>
    </div>
    """


def build_html(
    data: dict,
    offline_dictionary_b64: str = "",
    dictionary_mode: str = "none",
    dictionary_source_path: str = "",
    dictionary_source_url: str = "",
) -> str:
    meta = data.get("meta") or {}
    paragraphs = as_list(data.get("paragraphs"))
    vocab = collect_vocab(data)
    exercises = collect_exercises(data)
    title_en = esc(meta.get("title_en", "English Periodical Study"))
    title_cn = esc(meta.get("title_cn", ""))
    source = esc(meta.get("source", ""))
    difficulty = esc(meta.get("difficulty", "外刊进阶 / C1"))
    category = esc(meta.get("category", "综合外刊"))
    background = esc(meta.get("background", ""))
    reading_question = esc(meta.get("reading_question", ""))
    storage_key = "periodical_study_v2_" + re.sub(
        r"[^a-zA-Z0-9]+", "_", meta.get("title_en", "article")
    )[:56]
    reading_html = "".join(
        render_paragraph(para, len(paragraphs), position)
        for position, para in enumerate(paragraphs)
    )
    sections = as_list(data.get("sections"))
    if not sections:
        sections = fallback_chapter_sections(data, paragraphs)
    sections = normalize_sections(sections, paragraphs)
    chapter_nav = render_chapter_nav(sections)
    glossary = build_glossary(vocab)
    payload = {
        "storageKey": storage_key,
        "offlineDictionary": offline_dictionary_b64,
        "dictionaryMode": dictionary_mode,
        "dictionarySourcePath": dictionary_source_path,
        "dictionarySourceUrl": dictionary_source_url,
        "glossary": glossary,
        "tsv": build_tsv(vocab),
        "sections": sections,
        "exerciseTotal": len(exercises),
        "dictionaryName": "柯林斯高阶英汉词典" if dictionary_mode != "none" else "",
    }
    dictionary_mode_notice = render_dictionary_mode_notice(dictionary_mode, dictionary_source_path)
    dictionary_status_default = {
        "embedded": "内嵌词典将在首次查询时载入",
        "external": "完整词典读取本地压缩索引",
        "none": "本篇词表优先，在线词典兜底",
    }.get(dictionary_mode, "本篇词表优先，在线词典兜底")
    suggestions = "".join(
        f'<button type="button" class="word-chip" data-lookup="{esc(item.get("term", ""))}">{esc(item.get("term", ""))}</button>'
        for item in vocab[:8]
    )
    css = load_asset("study.css")
    js = load_asset("study.js")
    brand_mark = load_brand_mark()
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="color-scheme" content="light">
  <title>{title_en}｜Margin 深读</title>
  <style>{css}</style>
</head>
<body>
  <div class="reading-progress" aria-hidden="true"><span id="reading-progress-bar"></span></div>
  <header class="topbar">
    <a class="brand" href="#top" aria-label="返回文章顶部">
      {brand_mark}
      <span><strong>MARGIN</strong><small>深读工作台</small></span>
    </a>
    <nav class="main-tabs" aria-label="学习视图">
      <button type="button" class="main-tab active" id="tab-reading" data-view="reading">精读</button>
      <button type="button" class="main-tab" id="tab-analysis" data-view="analysis">词语与句式 <span data-tab-count="analysis">{len(vocab) + len(collect_short_sentences(data)) + len(collect_patterns(data))}</span></button>
      <button type="button" class="main-tab" id="tab-practice" data-view="practice">主动练习 <span data-tab-count="practice">{len(exercises)}</span></button>
      <button type="button" class="main-tab" id="tab-vocab" data-view="vocab">词汇总表 <span data-tab-count="vocab">{len(vocab)}</span></button>
    </nav>
  </header>

  <div class="page-shell" id="top">
    <header class="hero">
      <div class="hero-kicker">
        <span>{category}</span>
        <span>{difficulty}</span>
        {f'<span>{source}</span>' if source else ''}
      </div>
      <h1>{title_en}</h1>
      {f'<p class="hero-deck">{title_cn}</p>' if title_cn else ''}
      <div class="hero-bottom">
        <p class="background-text"><strong>读前背景</strong>{background or '暂无额外背景补充。'}</p>
        <div class="hero-numbers">
          <div><strong>{len(paragraphs)}</strong><span>精读段落</span></div>
          <div><strong>{len(vocab)}</strong><span>重点表达</span></div>
          <div><strong>{len(exercises)}</strong><span>主动练习</span></div>
        </div>
      </div>
      {f'<div class="reading-question"><span>带着问题读</span><p>{reading_question}</p></div>' if reading_question else ''}
    </header>

    <div class="workspace">
      <main class="main-column">
        <section class="view-panel active" id="view-reading" aria-labelledby="tab-reading">
          <div class="section-intro reading-intro">
            <div><p class="eyebrow">CLOSE READING</p><h2>原文精读</h2><p>先读完整段，再展开译文。浅黄标记可直接查词。</p></div>
            <div class="reading-controls">
              <button type="button" class="btn btn-ghost btn-small" id="open-all-translations">展开全部译文</button>
              <button type="button" class="btn btn-ghost btn-small" id="close-all-translations">收起译文</button>
            </div>
          </div>
          {render_topic_map(data)}
          {chapter_nav}
          <div class="reading-list">{reading_html}</div>
        </section>

        {render_analysis(data)}
        {render_practice(data)}
        {render_summary(data, vocab)}
      </main>

      <aside class="dictionary-panel" id="dictionary-panel" aria-label="词典查询">
        <div class="dictionary-head">
          <div><p class="eyebrow">QUICK LOOKUP</p><h2>词典</h2></div>
        </div>
        {dictionary_mode_notice}
        <div class="dictionary-search">
          <form class="dictionary-form" id="dictionary-form">
            <label class="sr-only" for="dictionary-input">输入英文单词或词组</label>
            <input type="search" id="dictionary-input" autocomplete="off" spellcheck="false"
                   placeholder="输入英文单词或词组…" role="combobox"
                   aria-autocomplete="list" aria-controls="dictionary-autocomplete" aria-expanded="false">
            <button type="submit" aria-label="查询">→</button>
          </form>
          <div class="dictionary-autocomplete" id="dictionary-autocomplete" role="listbox" hidden></div>
        </div>
        <div class="dictionary-tools">
          <span id="dictionary-status">{dictionary_status_default}</span>
          <button type="button" id="clear-dictionary">清空</button>
        </div>
        <div class="word-chips" id="dictionary-suggestions">{suggestions}</div>
        <div class="dictionary-result" id="dictionary-result">
          <div class="dictionary-placeholder">
            <span class="placeholder-letter">Aa</span>
            <p>点文中的标记词，或直接输入查询。</p>
            <small>优先使用本地词条；只有未命中时才尝试在线词典。</small>
          </div>
        </div>
      </aside>
    </div>
  </div>

  <script id="study-data" type="application/json">{safe_json_for_html(payload)}</script>
  <script>{js}</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="Generate a tabbed English periodical study HTML.")
    parser.add_argument("--input", "-i", required=True, help="Input JSON path.")
    parser.add_argument("--output", "-o", required=True, help="Output HTML path.")
    parser.add_argument("--dict", "-d", help="Optional Collins .mdx or .sqlite path.")
    dictionary_mode = parser.add_mutually_exclusive_group()
    dictionary_mode.add_argument(
        "--embed-dict",
        action="store_true",
        help="Embed the full compressed Collins index in this HTML. Use only after explicit user approval.",
    )
    dictionary_mode.add_argument(
        "--no-offline-dict",
        action="store_true",
        help="Use only the article glossary and online lookup; do not reference or embed an offline dictionary.",
    )
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with input_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    errors, warnings = validate_data(data)
    if errors:
        raise SystemExit("Invalid study JSON:\n- " + "\n- ".join(errors))
    for warning in warnings:
        print(f"Warning: {warning}")

    dictionary = None
    dictionary_path = None
    if CollinsDictionary is not None:
        if args.dict:
            dictionary_path = Path(args.dict)
        else:
            mdx_path, db_path = find_default_dict()
            dictionary_path = mdx_path or db_path
        if dictionary_path and dictionary_path.exists():
            if dictionary_path.suffix == ".sqlite":
                dictionary = CollinsDictionary(db_path=dictionary_path)
            else:
                dictionary = CollinsDictionary(mdx_path=dictionary_path)

    offline_b64 = ""
    active_dictionary_mode = "none"
    dictionary_source_path = ""
    dictionary_source_url = ""
    if dictionary:
        data = enrich_with_collins(data, dictionary)
        if not args.no_offline_dict:
            dictionary_source = dictionary.mdx_path or dictionary.db_path
            cache_path = Path(str(dictionary_source) + ".browser-index.json.gz")
            cache_path = ensure_browser_dictionary_cache(dictionary, cache_path)
            if cache_path:
                if args.embed_dict:
                    offline_b64 = base64.b64encode(cache_path.read_bytes()).decode("ascii")
                    active_dictionary_mode = "embedded" if offline_b64 else "none"
                    dictionary_source_path = str(cache_path.resolve())
                    dictionary_source_url = cache_path.resolve().as_uri()
                else:
                    script_path = ensure_external_dictionary_script(cache_path)
                    if script_path:
                        dictionary_source_path = str(script_path.resolve())
                        dictionary_source_url = script_path.resolve().as_uri()
                        active_dictionary_mode = "external"
        dictionary.close()

    output_path.write_text(
        build_html(
            data,
            offline_b64,
            dictionary_mode=active_dictionary_mode,
            dictionary_source_path=dictionary_source_path,
            dictionary_source_url=dictionary_source_url,
        ),
        encoding="utf-8",
    )
    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(
        f"Generated study HTML: {output_path} ({size_mb:.1f} MB, "
        f"dictionary={active_dictionary_mode})"
    )
    if active_dictionary_mode == "external":
        print(f"Local dictionary script: {dictionary_source_url}")
        print(
            "Dictionary is external and not embedded. Moving the index breaks offline lookup; "
            "use --embed-dict only when the user explicitly requests a self-contained copy."
        )


if __name__ == "__main__":
    main()
