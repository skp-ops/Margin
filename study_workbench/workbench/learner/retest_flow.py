"""Delayed re-test orchestration: candidate selection, quiz, and grading flow."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from workbench.core.common import utc_date, utc_now
from workbench.core.errors import LibraryError
from workbench.learner.retest import (
    RETEST_MIN_DAYS_AFTER_COMPLETION,
    RETEST_MIN_DAYS_BETWEEN,
    RetestError,
    build_questions as build_retest_questions,
    grade as grade_retest,
    public_questions as public_retest_questions,
)
from workbench.learner.xp import apply_xp_events, parse_iso


def retest_candidates(ctx: Any) -> list[tuple[str, datetime]]:
    """Articles due for a re-test: 7 days after completion, then every 30 days."""
    now = datetime.now(timezone.utc)
    rows: list[tuple[str, datetime]] = []
    for uid, state in ctx.profile.completed_articles().items():
        completed_at = parse_iso(state.get("completed_at"))
        if completed_at is None:
            continue
        last_retest = parse_iso(state.get("last_retest_at"))
        if last_retest is None:
            if now - completed_at < timedelta(days=RETEST_MIN_DAYS_AFTER_COMPLETION):
                continue
            last = completed_at
        else:
            if now - last_retest < timedelta(days=RETEST_MIN_DAYS_BETWEEN):
                continue
            last = last_retest
        rows.append((uid, last))
    rows.sort(key=lambda item: item[1])
    return rows


def retest_next(ctx: Any) -> dict:
    """Next delayed re-test quiz, without the answer key."""
    candidates = retest_candidates(ctx)
    library = ctx.library
    for uid, _last in candidates:
        try:
            data, entry = library.read(uid)
        except (LibraryError, OSError):
            continue
        questions = build_retest_questions(data)
        if not questions:
            continue
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        return {
            "eligible": len(candidates),
            "quiz": {
                "article_uid": uid,
                "title": str(
                    entry.get("title")
                    or meta.get("title_cn")
                    or meta.get("title_en")
                    or "精读文章"
                ),
                "questions": public_retest_questions(questions),
            },
        }
    return {
        "eligible": len(candidates),
        "quiz": None,
        "message": (
            "还没有可复测的文章。完成一篇精读 7 天后，它的练习会出现在这里。"
            if not candidates
            else "可复测的文章暂时无法读取，请稍后再试。"
        ),
    }


def retest_submit(ctx: Any, body: dict) -> dict:
    """Grade a re-test, record the attempts, and pay XP for correct answers."""
    article_uid = str(body.get("article_uid") or "").strip()
    if not article_uid:
        raise RetestError("缺少要复测的文章。", 400)
    library = ctx.library
    data, _entry = library.read(article_uid)
    results = grade_retest(data, body.get("answers"))
    timezone_name = str(body.get("timezone") or "UTC")
    occurred_at = utc_now()
    today = utc_date()
    events: list[dict] = []
    for row in results:
        ctx.learning_state.record_attempt(
            {
                "op_id": uuid.uuid4().hex,
                "article_uid": article_uid,
                "exercise_id": row["exercise_id"],
                "exercise_type": "choice",
                "correct": bool(row["correct"]),
                "prompt": row["prompt"],
                "occurred_at": occurred_at,
                "timezone": timezone_name,
                "source": "retest",
            }
        )
        if row["correct"]:
            events.append(
                {
                    "key": f"retest:{article_uid}:{row['exercise_id']}:{today}",
                    "source": "retest_correct",
                }
            )
    events.append(
        {"key": f"retest:{article_uid}:{today}", "source": "retest", "label": "完成记忆复测"}
    )
    xp = apply_xp_events(
        ctx, events, article_updates=[{"uid": article_uid, "last_retest_at": occurred_at}]
    )
    return {
        "article_uid": article_uid,
        "results": results,
        "correct": sum(1 for row in results if row["correct"]),
        "total": len(results),
        "xp": xp,
    }


# ---------------------------------------------------------------- dashboard


