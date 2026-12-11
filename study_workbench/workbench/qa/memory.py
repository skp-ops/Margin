"""Rolling conversation memory for grounded Q&A threads.

Long threads used to silently drop every turn outside the recent window. This
module keeps a compact Chinese summary of the older turns instead: the model
still sees a "memory" line plus the most recent turns verbatim, so early
clarifications survive without growing the request without bound.

The summarization *call* itself stays in ``qa/service.py`` (it owns the model
caller, the ledger, and the lock); this module only selects the window, builds
the summary prompt, and owns the constants and data shapes.
"""

from __future__ import annotations

from typing import Any

from workbench.core.common import list_value as _as_list
from workbench.core.common import text_value as _text
from workbench.llm.units import _estimate_tokens

# The verbatim window carried with every request.
QA_RECENT_TURNS = 6
QA_HISTORY_TOKEN_BUDGET = 6_000
QA_SINGLE_TURN_TOKEN_CAP = 2_000

# Summary call budget.
QA_SUMMARY_OUTPUT_TOKENS = 800
QA_SUMMARY_MAX_CHARS = 1_200
QA_SUMMARY_MIN_TURNS = 2

# Keep the covered-turn ledger bounded; only the newest ids are ever compared.
QA_MEMORY_MAX_COVERED_TURNS = 200

QA_SUMMARY_SYSTEM_PROMPT = """
You compress a reading-tutor conversation into a compact memory for later
turns. Summarize the turns in the user message into Chinese, in at most 300
characters, keeping only:
1. what the learner is trying to understand;
2. facts already established from the article, with [P#] paragraph citations;
3. the learner's stated preferences or constraints;
4. questions that are still open.

Rules: do not invent anything; do not answer the open questions; do not repeat
greetings; keep the selected passage description if one is given. Return only
the summary text, with no JSON, Markdown, or headings.
""".strip()


def estimate_tokens(text: str) -> int:
    """Token estimate shared by window selection and summary budgeting."""
    return _estimate_tokens(text)


def memory_for_thread(thread: dict | None) -> dict:
    """Return the thread's ``memory`` block, or an empty one for old threads."""
    if isinstance(thread, dict) and isinstance(thread.get("memory"), dict):
        memory = thread["memory"]
        return {
            "summary": _text(memory.get("summary")),
            "covered_turn_ids": [
                _text(turn_id)
                for turn_id in _as_list(memory.get("covered_turn_ids"))
                if _text(turn_id)
            ],
            "covered_count": max(0, int(memory.get("covered_count") or 0)),
            "version": max(0, int(memory.get("version") or 0)),
            "updated_at": _text(memory.get("updated_at")),
            "model": _text(memory.get("model")),
            "usage": memory.get("usage")
            if isinstance(memory.get("usage"), dict)
            else {},
        }
    return {
        "summary": "",
        "covered_turn_ids": [],
        "covered_count": 0,
        "version": 0,
        "updated_at": "",
        "model": "",
        "usage": {},
    }


def turn_window_row(turn: dict) -> dict:
    """One turn reduced to what the model prompt carries."""
    return {
        "turn_id": _text(turn.get("turn_id")),
        "question": _text(turn.get("question")),
        "answer": _text(turn.get("answer")),
        "scope": _text(turn.get("scope")),
        "selected_passage": turn.get("selected_passage"),
        "evidence_paragraphs": _as_list(turn.get("evidence_paragraphs")),
    }


def select_recent(
    turns: list[dict],
    *,
    max_turns: int = QA_RECENT_TURNS,
    token_budget: int = QA_HISTORY_TOKEN_BUDGET,
) -> tuple[list[dict], list[str]]:
    """Pick the verbatim window walking backwards from the newest turn.

    The window respects both ``max_turns`` and ``token_budget``, but always
    keeps the newest two turns; a single overlong turn is truncated instead of
    dropped and reported through the returned warnings.
    """
    rows = [turn for turn in _as_list(turns) if isinstance(turn, dict)]
    window: list[dict] = []
    warnings: list[str] = []
    used_tokens = 0
    for turn in reversed(rows):
        if len(window) >= max_turns:
            break
        row = turn_window_row(turn)
        tokens = estimate_tokens(row["question"] + "\n" + row["answer"])
        if len(window) < 2 and tokens > QA_SINGLE_TURN_TOKEN_CAP:
            combined = f"{row['question']}\n{row['answer']}"
            char_cap = QA_SINGLE_TURN_TOKEN_CAP * 4
            if len(combined) > char_cap:
                row["question"] = row["question"][: char_cap // 3]
                row["answer"] = row["answer"][: char_cap * 2 // 3]
                row["answer"] += "…（已截断）"
                warnings.append("最近的轮次内容过长，已截断后纳入上下文。")
            used_tokens += QA_SINGLE_TURN_TOKEN_CAP
        else:
            if len(window) >= 2 and used_tokens + tokens > token_budget:
                break
            used_tokens += tokens
        window.append(row)
    window.reverse()
    return window, warnings


def pending_turns_for_compression(
    turns: list[dict],
    memory: dict,
    window: list[dict],
) -> list[dict]:
    """Turns outside the window that the current memory has not covered."""
    window_turn_ids = {
        _text(row.get("turn_id")) for row in window if _text(row.get("turn_id"))
    }
    covered = set(memory.get("covered_turn_ids") or [])
    pending = []
    for turn in turns:
        turn_id = _text(turn.get("turn_id"))
        if turn_id in covered or turn_id in window_turn_ids:
            continue
        pending.append(turn)
    return pending


def build_summary_messages(
    existing_summary: str,
    turns: list[dict],
) -> list[dict]:
    """System + user messages for the compression call (plain text output)."""
    lines = ["Existing memory:", existing_summary or "(none)", "", "Turns to compress:"]
    for turn in turns:
        lines.append("Q: " + _text(turn.get("question")))
        lines.append("A: " + _text(turn.get("answer")))
        lines.append("")
    content = "\n".join(lines)
    return [
        {"role": "system", "content": QA_SUMMARY_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def updated_memory(
    memory: dict,
    summary: str,
    covered_turn_ids: list[str],
    *,
    model: str,
    usage: dict,
    updated_at: str,
) -> dict:
    """Return the memory block after a successful compression."""
    covered = [
        turn_id
        for turn_id in _as_list(memory.get("covered_turn_ids"))
        if _text(turn_id)
    ] + [turn_id for turn_id in covered_turn_ids if _text(turn_id)]
    return {
        "summary": _text(summary)[:QA_SUMMARY_MAX_CHARS],
        "covered_turn_ids": covered[-QA_MEMORY_MAX_COVERED_TURNS:],
        "covered_count": max(
            0, int(memory.get("covered_count") or 0)
        )
        + sum(1 for turn_id in covered_turn_ids if _text(turn_id)),
        "version": max(0, int(memory.get("version") or 0)) + 1,
        "updated_at": updated_at,
        "model": _text(model),
        "usage": usage if isinstance(usage, dict) else {},
    }
