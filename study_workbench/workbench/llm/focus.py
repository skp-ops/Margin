"""Learner focus presets: curated extra-learning-focus templates (需求四).

``FOCUS_PRESETS`` mirrors appendix A.3 of the LLM 功能完善修改说明书. Each
preset carries ``id`` / ``label`` / ``description`` (served by ``/api/config``)
and a ``block`` of English prompt text appended to the user message on top of
the static system contract. The system prompt stays static so it can be cached.
"""

from __future__ import annotations

from typing import Any

MAX_FOCUS_PRESETS = 3

FOCUS_WRAPPER = (
    "EXTRA LEARNING FOCUS (chosen by the learner; apply on top of the contract)\n"
    "When presets conflict, follow this priority: custom text > earlier preset > later preset."
)


FOCUS_PRESETS: list[dict[str, str]] = [
    {
        "id": "kaoyan",
        "label": "考研英语",
        "description": "考研高频词、熟词僻义与固定搭配；细节、推理、词义、主旨、态度题加完形填空。",
        "block": """[考研英语 · kaoyan]
- Vocabulary: prioritise words and phrases that frequently appear in the
  Chinese postgraduate entrance examination (考研英语): high-frequency core
  words, familiar words with uncommon meanings (熟词僻义), and fixed
  collocations. Mark such items with tier `must_master` and prefix `meaning`
  with "考研高频". Skip rare proper nouns and narrow technical jargon.
- Exercises: at least 70% `choice` in 考研 reading styles — 细节理解, 推理判断,
  词义猜测, 主旨大意, 观点态度 — with 4 options and one best answer. Use `cloze`
  in 完形填空 style for the rest.
- Explanations: name the question type in `explanation` and quote the sentence
  that locates the answer.""",
    },
    {
        "id": "ielts_reading",
        "label": "雅思阅读",
        "description": "学术高频词、学术搭配与同义替换；True/False/Not Given、段落标题与信息匹配、摘要填空。",
        "block": """[雅思阅读 · ielts_reading]
- Vocabulary: prioritise academic vocabulary common in IELTS Reading (AWL-style
  words, academic collocations, discourse markers), especially words that the
  questions paraphrase.
- Exercises: write `choice` items in IELTS Reading formats, always within the
  allowed types: True/False/Not Given as a 3-option `choice` whose options are
  exactly TRUE, FALSE, NOT GIVEN; Matching Headings as a 4-option `choice`
  whose options are short headings; Paragraph Information Matching as a
  4-option `choice` whose options are paragraph labels such as "Paragraph A".
  Put the exact statement or heading stem in `prompt_en`. Use `cloze` in
  摘要填空 style and `paraphrase` for synonym substitution for the rest.
- Explanations: show the original sentence and the paraphrase (同义替换) that
  proves the answer.""",
    },
    {
        "id": "cet4",
        "label": "大学英语四级",
        "description": "四级核心词与短语；仔细阅读、选词填空、汉译英。",
        "block": """[大学英语四级 · cet4]
- Vocabulary: prioritise core CET-4 words and phrases; prefix `meaning` with
  "四级高频" for high-frequency items.
- Exercises: 仔细阅读 style 4-option `choice` (细节, 推断, 词义, 主旨);
  选词填空 as `cloze`; 翻译 as `c2e`.
- Explanations: keep them short and point to the locating sentence.""",
    },
    {
        "id": "cet6",
        "label": "大学英语六级",
        "description": "六级核心词、短语与学术表达；仔细阅读、信息匹配、选词填空、汉译英。",
        "block": """[大学英语六级 · cet6]
- Vocabulary: prioritise core CET-6 words, phrases and academic expressions;
  prefix `meaning` with "六级高频" for high-frequency items.
- Exercises: 仔细阅读 style 4-option `choice`; 长篇阅读 information matching as
  a 4-option `choice` whose options are paragraph labels; 选词填空 as `cloze`;
  翻译 as `c2e`.
- Explanations: name the question type and quote the locating sentence.""",
    },
    {
        "id": "toefl",
        "label": "托福阅读",
        "description": "学术讲座与学科词汇；词义、句子简化、句子插入、段落主旨。",
        "block": """[托福阅读 · toefl]
- Vocabulary: prioritise academic and subject vocabulary from university
  lectures and textbooks; explain discipline-specific meanings.
- Exercises: 词义题, 句子简化 (4 paraphrase options), 句子插入 (4 positions),
  段落主旨 — all as 4-option `choice`.
- Explanations: state what the passage does in this paragraph and why the
  distractors fail.""",
    },
    {
        "id": "academic_writing",
        "label": "学术写作",
        "description": "侧重写作升级表达，强调搭配与句式；改写、仿写、论证结构与语法纠错。",
        "block": """[学术写作 · academic_writing]
- Vocabulary: favour tier `writing_upgrade`; make `writing_alt` the strongest
  part of each item (register, hedging, cohesion, concision).
- Exercises: emphasise `paraphrase`, `writing`, and `correction`.
- Explanations: say when the upgraded expression beats the plainer one in
  academic prose.""",
    },
    {
        "id": "business",
        "label": "职场商务",
        "description": "商务、财经、科技报道语域；摘要写作、汇报口语、商务邮件汉译英。",
        "block": """[职场商务 · business]
- Vocabulary: prioritise business, finance and technology reporting register;
  explain tone and pragmatic effect.
- Exercises: emphasise summary `writing`, `speaking` (short briefings), and
  `c2e` for emails and reports.
- Explanations: note formality level and typical workplace use.""",
    },
    {
        "id": "spoken",
        "label": "口语表达",
        "description": "地道口语替换与语用；口语复述与回忆提取。",
        "block": """[口语表达 · spoken]
- Vocabulary: make `spoken_alt` the strongest part of each item; explain
  natural spoken usage, contractions and pragmatic nuance.
- Exercises: emphasise `speaking` (retell, role-play) and `recall`.
- Explanations: describe the situation where the spoken form is appropriate.""",
    },
]

FOCUS_PRESET_IDS = [preset["id"] for preset in FOCUS_PRESETS]
_FOCUS_PRESETS_BY_ID = {preset["id"]: preset for preset in FOCUS_PRESETS}


def normalize_focus_presets(values: Any) -> tuple[list[str], list[str]]:
    """Coerce a focus-preset selection into known ids plus human warnings.

    Contract (spec 5.2 / 5.4):
    - Non-list input (including ``None``) yields an empty selection.
    - Blank strings are skipped; duplicates are removed, keeping first order.
    - Unknown ids are ignored and reported in the returned warnings.
    - More than :data:`MAX_FOCUS_PRESETS` ids keep the first three and warn.
    """
    warnings: list[str] = []
    if not isinstance(values, (list, tuple)):
        return [], warnings
    ids: list[str] = []
    for value in values:
        item = str(value or "").strip()
        if not item:
            continue
        if item in ids:
            continue
        if item not in _FOCUS_PRESETS_BY_ID:
            warnings.append(f"未知的学习重点预设已忽略：{item}")
            continue
        ids.append(item)
    if len(ids) > MAX_FOCUS_PRESETS:
        overflow = ids[MAX_FOCUS_PRESETS:]
        ids = ids[:MAX_FOCUS_PRESETS]
        warnings.append(
            f"学习重点预设最多选择 {MAX_FOCUS_PRESETS} 个，已忽略：{'、'.join(overflow)}"
        )
    return ids, warnings


def focus_preset_block(ids: Any) -> str:
    """Return the focus wrapper plus the selected preset blocks in order.

    Empty (or entirely invalid) selections return ``""`` so callers can skip
    the block without leaving a stray header behind.
    """
    selected, _warnings = normalize_focus_presets(ids)
    if not selected:
        return ""
    blocks = [_FOCUS_PRESETS_BY_ID[preset_id]["block"] for preset_id in selected]
    return FOCUS_WRAPPER + "\n\n" + "\n\n".join(blocks)


def build_focus_hint(focus_presets: Any = None, custom_focus: str = "") -> str:
    """Assemble the extra-learning-focus block for the user message.

    Presets (if any) produce the ``EXTRA LEARNING FOCUS`` wrapper with the
    priority rule, followed by the selected preset blocks in selection order.
    A non-blank ``custom_focus`` is appended as ``Custom focus: …`` and, per
    the priority rule, always overrides presets. Both empty returns ``""``.
    """
    block = focus_preset_block(focus_presets)
    custom = str(custom_focus or "").strip()
    if block and custom:
        return block + "\n\nCustom focus: " + custom
    if block:
        return block
    if custom:
        return "Custom focus: " + custom
    return ""
