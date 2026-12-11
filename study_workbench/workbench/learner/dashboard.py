"""Dashboard, recommendations, difficulty annotation, and the daily plan."""

from __future__ import annotations

from typing import Any

from workbench.core.errors import LibraryError
from workbench.learner.levels import difficulty_fit
from workbench.learner.plan import StudyPlanError, build_plan_tasks
from workbench.learner.records import synced_article_records
from workbench.learner.xp import xp_context


def recommended_articles(
    ctx: Any,
    library: Any,
    limit: int = 4,
    *,
    entries: list[dict] | None = None,
) -> list[dict]:
    """Articles at or slightly above the learner's estimated ability."""
    entries = entries if entries is not None else synced_article_records(ctx, library)
    ability = ctx.profile.ability()
    target_score = ability * 1.05
    scored = []
    for entry in entries:
        if entry.get("word_count", 0) < 120:
            continue
        difficulty = entry.get("difficulty_data") or {}
        score = float(difficulty.get("score") or 0.0)
        fit = difficulty_fit(score, ability)
        if fit == "below" or score > ability * 1.4:
            continue
        scored.append(
            {
                "id": entry.get("id"),
                "title": entry.get("title") or "",
                "source": entry.get("source") or "",
                "difficulty_score": round(score, 1),
                "difficulty_fit": fit,
                "word_count": entry.get("word_count") or 0,
                "paragraph_count": entry.get("paragraph_count") or 0,
                "analysis_depth": entry.get("analysis_depth") or "standard",
            }
        )
    scored.sort(
        key=lambda item: (
            abs(float(item.get("difficulty_score") or 0) - target_score),
            -(float(item.get("difficulty_score") or 0)),
        )
    )
    return scored[: max(0, int(limit))]


def article_with_difficulty(ctx: Any, entry: dict, library: Any) -> dict:
    """Attach the cached article difficulty and how it fits the learner."""
    article_id = str(entry.get("id") or "")
    indexed = ctx.article_index.get(article_id) if article_id else None
    difficulty_candidates = [
        entry.get("difficulty_data"),
        indexed.get("difficulty_data") if isinstance(indexed, dict) else None,
        ctx.difficulty.get(article_id) if article_id else None,
    ]
    difficulty = next(
        (
            candidate
            for candidate in difficulty_candidates
            if isinstance(candidate, dict)
        ),
        None,
    )
    if (
        not difficulty
        or difficulty.get("modified_at") != entry.get("modified_at")
    ):
        try:
            data, _loaded = library.read(article_id)
            difficulty = ctx.difficulty.upsert(
                article_id,
                data,
                str(entry.get("modified_at") or ""),
            )
        except (LibraryError, OSError):
            difficulty = None
    result = dict(entry)
    result.pop("_progress_percent", None)
    result.pop("difficulty_data", None)
    score = round(float((difficulty or {}).get("score") or 0), 1)
    result.update(
        {
            "difficulty_score": score,
            "difficulty_fit": difficulty_fit(score, ctx.profile.ability()),
        }
    )
    return result


def today_plan(
    ctx: Any,
    *,
    local_date: Any = "",
    timezone_name: Any = "UTC",
    rebuild: bool = False,
) -> dict:
    preferences = ctx.plan.preferences()
    existing = ctx.plan.today(local_date)
    if existing and not rebuild:
        return {"plan": existing, "preferences": preferences}

    library = ctx.library
    entries = synced_article_records(ctx, library)
    articles = []
    for entry in entries:
        item = dict(entry)
        difficulty = entry.get("difficulty_data") or {}
        item["difficulty_score"] = float((difficulty or {}).get("score") or 0)
        articles.append(item)
    progress = ctx.learning_state.bootstrap(recent_limit=1)["progress"]
    due_vocab, due_total = ctx.notebook.review_queue(12)
    tasks = build_plan_tasks(
        articles=articles,
        progress=progress,
        due_vocab=due_vocab,
        due_vocab_total=due_total,
        patterns=ctx.notebook.patterns(),
        target_minutes=int(preferences["daily_minutes"]),
        goal=str(preferences["goal"]),
    )
    plan = ctx.plan.ensure_day(
        local_date=local_date,
        timezone_name=timezone_name,
        tasks=tasks,
        target_minutes=int(preferences["daily_minutes"]),
        goal=str(preferences["goal"]),
        replace=rebuild,
    )
    return {"plan": plan, "preferences": preferences}


def record_plan_task_completion(ctx: Any, plan: dict, task_id: str) -> None:
    task = next(
        (
            item
            for item in plan.get("tasks", [])
            if str(item.get("id") or "") == str(task_id)
        ),
        None,
    )
    if not task:
        return
    ctx.stats.record_activity(
        {
            "date": plan.get("local_date"),
            "plan_tasks_completed": 1,
            "plan_minutes": int(task.get("actual_minutes") or 0),
        }
    )


def dashboard_overview(ctx: Any) -> dict:
    profile = ctx.profile.view(context=xp_context(ctx))
    notebook_summary = ctx.notebook.summary()
    series = ctx.stats.series(30)
    last_7 = series[-7:]
    review_queue, due_count = ctx.notebook.review_queue(8)
    library = ctx.library
    entries = synced_article_records(ctx, library)
    return {
        "level": profile["level"],
        "learning": {
            "streak_days": ctx.stats.streak(),
            "articles_7d": sum(day.get("articles_read") or 0 for day in last_7),
            "exercises_7d": sum(day.get("exercises_done") or 0 for day in last_7),
            "new_vocab_7d": sum(day.get("vocab_saved") or 0 for day in last_7),
            "mastered_vocab": notebook_summary["mastered"],
            "saved_vocab": notebook_summary["items"],
            "saved_patterns": notebook_summary["patterns"],
            "due_vocab": due_count,
        },
        "trend": {
            "activity_7d": last_7,
            "accuracy_by_type_7d": ctx.stats.accuracy_by_type(7),
        },
        "actions": {
            "review_vocab": [
                {
                    "term": item.get("term"),
                    "meaning": item.get("meaning"),
                    "pos": item.get("pos"),
                    "phonetic": item.get("phonetic"),
                }
                for item in review_queue
            ],
            "patterns": ctx.notebook.patterns()[:6],
            "recommended_articles": recommended_articles(
                ctx,
                library,
                4,
                entries=entries,
            ),
        },
        "profile": {
            "xp": profile["xp"],
            "ability": profile["ability"],
            "recommended_depth": profile["recommended_depth"],
            "today": profile["today"],
            "achievements": profile["achievements"],
            "rules": profile["rules"],
        },
        "library": {
            "articles": len(entries),
            "words": sum(int(entry.get("word_count") or 0) for entry in entries),
        },
    }
