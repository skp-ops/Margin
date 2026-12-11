"""XP engine: completion detection, XP events, plan bonus, and retest-agnostic XP flows."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from workbench.core.common import utc_date, utc_now
from workbench.learner.achievements import (
    festival_label,
    is_late_night,
    is_morning,
    local_moment,
    normalize_topic,
)
from workbench.learner.levels import difficulty_factor, difficulty_fit
from workbench.learner.plan import StudyPlanError
from workbench.learner.profile import PLAN_BONUS_MIN_LEARNING_XP, XP_RULES
from workbench.learner.state import LearningStateError


def article_difficulty(ctx: Any, article_uid: str) -> dict:
    """Cached difficulty score and title for one article id or uid."""
    entry = ctx.article_index.get(article_uid) or {}
    difficulty = entry.get("difficulty_data")
    if not isinstance(difficulty, dict):
        difficulty = ctx.difficulty.get(article_uid) or {}
    exercise_types = entry.get("exercise_types")
    choice_count = 0
    if isinstance(exercise_types, dict):
        try:
            choice_count = int(exercise_types.get("choice") or 0)
        except (TypeError, ValueError):
            choice_count = 0
    return {
        "score": float(difficulty.get("score") or 0.0),
        "title": str(entry.get("title") or ""),
        "category": str(entry.get("category") or ""),
        "word_count": int(entry.get("word_count") or 0),
        "choice_count": choice_count,
    }


# ---------------------------------------------------------------- XP engine

ARTICLE_COMPLETION_READING = 95.0
# Share of an article's exercises that must be attempted for it to count as
# finished. Not 100%: long articles include open-ended items learners skip.
ARTICLE_COMPLETION_PRACTICE_PERCENT = 80
REREAD_MIN_DAYS = 7


def parse_iso(value: Any) -> datetime | None:
    try:
        text = str(value or "")
        if not text:
            return None
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def xp_context(ctx: Any) -> dict:
    summary = ctx.notebook.summary()
    return {
        "streak_days": int(ctx.stats.streak() or 0),
        "mastered_vocab": int(
            summary.get("mastered_total", summary.get("mastered", 0)) or 0
        ),
        "notebook_items": int(summary.get("items") or 0),
        "notebook_patterns": int(summary.get("patterns") or 0),
        "days_since_activity": round(ctx.profile.days_since_activity(), 2),
    }


def completion_requirements_met(ctx: Any, article_uid: str) -> tuple[bool, dict]:
    """Whether an article counts as finished, plus its attempt summary."""
    progress = ctx.learning_state.article_progress(article_uid) or {}
    summary = ctx.learning_state.attempt_summary(article_uid)
    entry = ctx.article_index.get(article_uid) or {}
    total = max(
        int(progress.get("practice_total") or 0),
        int(entry.get("exercise_count") or 0),
    )
    required = (
        (total * ARTICLE_COMPLETION_PRACTICE_PERCENT + 99) // 100 if total else 0
    )
    reading = float(progress.get("reading_percent") or 0)
    return reading >= ARTICLE_COMPLETION_READING and summary["attempted"] >= required, summary


def backfill_completed_articles(ctx: Any) -> None:
    """Record articles finished before XP existed, without paying for them."""
    if not ctx.profile.needs_progress_backfill():
        return
    progress_map = ctx.learning_state.bootstrap(recent_limit=1)["progress"]
    updates = []
    for uid, progress in progress_map.items():
        try:
            done, _summary = completion_requirements_met(ctx, str(uid))
        except LearningStateError:
            continue
        if not done:
            continue
        completed_at = str(
            (progress or {}).get("last_studied_at")
            or (progress or {}).get("updated_at")
            or utc_now()
        )
        updates.append({"uid": str(uid), "completed_at": completed_at, "backfilled": True})
    ctx.profile.apply_events([], article_updates=updates)
    ctx.profile.mark_progress_backfilled()


def collect_completion_xp(
    ctx: Any,
    article_uid: str,
    events: list[dict],
    article_updates: list[dict],
    checked: set[str] | None = None,
) -> None:
    if checked is not None:
        if article_uid in checked:
            return
        checked.add(article_uid)
    if ctx.profile.article_completed(article_uid):
        return
    try:
        done, summary = completion_requirements_met(ctx, article_uid)
    except LearningStateError:
        return
    if not done:
        return
    info = article_difficulty(ctx, article_uid)
    ability = ctx.profile.ability()
    fit = difficulty_fit(info["score"], ability)
    amount = int(round(XP_RULES["article_complete"]["xp"] * difficulty_factor(info["score"], ability)))
    title = info["title"] or "精读文章"
    first_completion = not ctx.profile.completed_articles()
    moment = local_moment()
    local_date = moment.date().isoformat()
    events.append(
        {
            "key": f"article:{article_uid}:complete",
            "source": "article_complete",
            "amount": amount,
            "label": f"完成精读《{title}》",
        }
    )
    update: dict[str, Any] = {
        "uid": article_uid,
        "completed_at": utc_now(),
        "completed_local_date": local_date,
        "topic": normalize_topic(info["category"]),
        "word_count": int(info["word_count"]),
        "difficulty_score": round(float(info["score"]), 1),
    }
    if summary["choice_attempted"]:
        update["ability"] = {
            "score": info["score"],
            "accuracy": summary["choice_first_correct"] / summary["choice_attempted"],
        }
    article_updates.append(update)
    if fit == "above":
        events.append(
            {"key": f"hard:{article_uid}", "source": "hard_article", "label": title}
        )
        if first_completion:
            events.append(
                {
                    "key": f"hard-first:{article_uid}",
                    "source": "hard_first",
                    "label": "硬核首秀",
                }
            )
    if int(info["word_count"]) > 3000:
        events.append(
            {
                "key": f"long-article:{article_uid}",
                "source": "long_article",
                "label": "长篇巨制",
            }
        )
    if is_late_night(moment):
        events.append(
            {
                "key": f"late-night:{article_uid}",
                "source": "late_night",
                "label": "深夜灯火",
            }
        )
    festival = festival_label(moment.date())
    if festival:
        events.append(
            {
                "key": f"festival:{article_uid}",
                "source": "festival_reading",
                "label": f"岁月刻度 · {festival}",
            }
        )
    if ctx.profile.days_since_activity() > 30:
        events.append(
            {
                "key": f"returning:{article_uid}",
                "source": "returning_reader",
                "label": "久别重逢",
            }
        )
    try:
        first_attempts = ctx.learning_state.first_attempts(article_uid)
    except (AttributeError, LearningStateError):
        first_attempts = []
    choice_attempts = [
        row
        for row in first_attempts
        if str(row.get("exercise_type") or "") == "choice"
    ]
    expected_choices = int(info.get("choice_count") or 0)
    complete_choice_set = (
        expected_choices <= 0 or len(choice_attempts) >= expected_choices
    )
    if (
        choice_attempts
        and complete_choice_set
        and all(row.get("correct") for row in choice_attempts)
    ):
        events.append(
            {
                "key": f"perfect:{article_uid}",
                "source": "perfect_quiz",
                "label": "零失误通关",
            }
        )
        elapsed = [int(row.get("elapsed_ms") or 0) for row in choice_attempts]
        if all(elapsed) and (sum(elapsed) / len(elapsed)) < 10_000:
            events.append(
                {
                    "key": f"fast-perfect:{article_uid}",
                    "source": "fast_perfect",
                    "label": "秒速破局",
                }
            )


def collect_attempt_xp(
    ctx: Any,
    event: dict,
    result: dict,
    events: list[dict],
    article_updates: list[dict],
    checked: set[str] | None = None,
) -> None:
    article_uid = str(event.get("article_uid") or "")
    exercise_id = str(event.get("exercise_id") or "")
    if not article_uid or not exercise_id:
        return
    if str(event.get("source") or "") == "retest":
        return
    if event.get("exercise_type") == "choice":
        attempt_key = str(event.get("op_id") or f"{article_uid}:{exercise_id}:{event.get('occurred_at') or ''}")
        if event.get("correct") is True:
            events.append(
                {
                    "key": f"answer-correct:{attempt_key}",
                    "source": "answer_correct",
                }
            )
            if int(result.get("prior_wrong_count") or 0) >= 3:
                events.append(
                    {
                        "key": f"stubborn:{attempt_key}",
                        "source": "stubborn_correct",
                        "label": "死磕到底",
                    }
                )
        else:
            events.append(
                {
                    "key": f"answer-wrong:{attempt_key}",
                    "source": "answer_wrong",
                }
            )
    if event.get("exercise_type") == "choice" and event.get("correct") is True:
        if result.get("first_attempt"):
            events.append(
                {
                    "key": f"exercise:{article_uid}:{exercise_id}",
                    "source": "exercise_first_correct",
                }
            )
        elif result.get("previously_wrong"):
            events.append(
                {
                    "key": f"redo:{article_uid}:{exercise_id}",
                    "source": "redo_correct",
                }
            )
    state = ctx.profile.article_state(article_uid)
    if state and state.get("completed_at"):
        last = parse_iso(state.get("last_reread_at") or state.get("completed_at"))
        if last is None or datetime.now(timezone.utc) - last >= timedelta(days=REREAD_MIN_DAYS):
            events.append(
                {
                    "key": f"reread:{article_uid}:{utc_date()}",
                    "source": "reread",
                    "label": f"间隔重读《{article_difficulty(ctx, article_uid)['title'] or '精读文章'}》",
                }
            )
            article_updates.append({"uid": article_uid, "last_reread_at": utc_now()})
    collect_completion_xp(ctx, article_uid, events, article_updates, checked)


def plan_bonus_pending(ctx: Any, local_dates: list[str] | None = None) -> bool:
    """True when today's plan is done but real learning XP is still missing."""
    for day in {utc_date(), *(local_dates or [])}:
        if not day:
            continue
        try:
            plan = ctx.plan.today(day)
        except StudyPlanError:
            continue
        if not plan or plan.get("status") != "completed":
            continue
        if (
            max(ctx.profile.learning_xp(utc_date()), ctx.profile.learning_xp(day))
            < PLAN_BONUS_MIN_LEARNING_XP
        ):
            return True
    return False


def apply_xp_events(
    ctx: Any,
    events: list[dict],
    *,
    article_updates: list[dict] | None = None,
    local_dates: list[str] | None = None,
) -> dict:
    """Apply XP events, then the daily-plan bonus, and report the outcome."""
    events = [event for event in events if isinstance(event, dict)]
    if ctx.profile.needs_progress_backfill():
        backfill_completed_articles(ctx)
    if not any(event.get("source") == "plan_complete" for event in events):
        for day in {utc_date(), *(local_dates or [])}:
            if not day:
                continue
            try:
                plan = ctx.plan.today(day)
            except StudyPlanError:
                continue
            if not plan or plan.get("status") != "completed":
                continue
            if (
                max(ctx.profile.learning_xp(utc_date()), ctx.profile.learning_xp(day))
                < PLAN_BONUS_MIN_LEARNING_XP
            ):
                continue
            events.append(
                {
                    "key": f"plan:{plan.get('session_id')}",
                    "source": "plan_complete",
                }
            )
            if is_morning(local_moment()):
                events.append(
                    {
                        "key": f"morning-plan:{plan.get('session_id') or day}",
                        "source": "morning_plan",
                        "label": "晨读第一缕光",
                    }
                )
            break
    if not events and not article_updates:
        return {
            "changed": False,
            "awards": [],
            "achievements": [],
            "level_ups": [],
            "plan_bonus_pending": plan_bonus_pending(ctx, local_dates),
        }
    result = ctx.profile.apply_events(
        events,
        context=xp_context(ctx),
        article_updates=article_updates,
    )
    result["changed"] = bool(
        result["awards"] or result["achievements"] or result["level_ups"]
    )
    result["plan_bonus_pending"] = plan_bonus_pending(ctx, local_dates)
    return result


def xp_for_sync_results(ctx: Any, results: list[dict]) -> dict:
    """Turn learning-state sync results into XP events."""
    events: list[dict] = []
    article_updates: list[dict] = []
    local_dates: list[str] = []
    checked: set[str] = set()
    for result in results:
        if not isinstance(result, dict) or not result.get("ok"):
            continue
        payload = result.get("result") or {}
        if result.get("type") == "attempt":
            event = payload.get("event") or {}
            collect_attempt_xp(ctx, event, payload, events, article_updates, checked)
            if event.get("local_date"):
                local_dates.append(str(event["local_date"]))
        elif result.get("type") == "article_progress":
            progress = payload.get("progress") or {}
            article_uid = str(progress.get("article_uid") or "")
            if article_uid:
                collect_completion_xp(ctx, article_uid, events, article_updates, checked)
    return apply_xp_events(
        ctx, events, article_updates=article_updates, local_dates=local_dates
    )


def xp_for_attempt_result(ctx: Any, result: dict) -> dict:
    events: list[dict] = []
    article_updates: list[dict] = []
    event = (result or {}).get("event") or {}
    collect_attempt_xp(ctx, event, result or {}, events, article_updates)
    local_dates = [str(event["local_date"])] if event.get("local_date") else []
    return apply_xp_events(
        ctx, events, article_updates=article_updates, local_dates=local_dates
    )


def xp_for_article_progress(ctx: Any, progress: dict) -> dict:
    events: list[dict] = []
    article_updates: list[dict] = []
    article_uid = str((progress or {}).get("article_uid") or "")
    if article_uid:
        collect_completion_xp(ctx, article_uid, events, article_updates)
    return apply_xp_events(ctx, events, article_updates=article_updates)


# ------------------------------------------------------------------ retest


