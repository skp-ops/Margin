"""Cross-cutting application services.

These functions used to live on ``server.py`` and read module-level
singletons. They now take an ``AppContext`` as their first argument so the
HTTP routes and the composition root share one explicit service graph.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workbench.core.common import utc_date, utc_now
from workbench.core.paths import WORKSPACE_SETTINGS_FILE
from workbench.core.persistence import UsageLedger
from workbench.learner.levels import difficulty_factor, difficulty_fit
from workbench.learner.plan import StudyPlanError, TodayPlanManager, build_plan_tasks
from workbench.learner.profile import (
    PLAN_BONUS_MIN_LEARNING_XP,
    XP_RULES,
    LearnerProfile,
)
from workbench.learner.retest import (
    RETEST_MIN_DAYS_AFTER_COMPLETION,
    RETEST_MIN_DAYS_BETWEEN,
    RetestError,
    build_questions as build_retest_questions,
    grade as grade_retest,
    public_questions as public_retest_questions,
)
from workbench.learner.state import LearningStateError, LearningStateStore
from workbench.learner.stats import StatsAggregator
from workbench.learner.weekly import WeeklyGuidance
from workbench.library.difficulty import DifficultyIndex
from workbench.library.exporter import DictionaryRegistry, HtmlExportService
from workbench.library.importer import ImportService
from workbench.library.index import ArticleIndex
from workbench.library.store import LibraryError, StudyLibrary
from workbench.llm.client import ModelError, estimate_article_request, normalize_model_chain
from workbench.notes.annotations import AnnotationManager
from workbench.notes.notebook import Notebook
from workbench.platform.dictionary import find_headword
from workbench.platform.security import hydrate_model_secrets
from workbench.qa.service import QAService
from workbench.search.index import SearchIndex


# ------------------------------------------------------------------ library


def get_library(ctx: Any) -> tuple[StudyLibrary, dict]:
    with ctx.locks["library"]:
        return ctx.library, dict(ctx.settings)


def synced_article_records(
    ctx: Any,
    library: StudyLibrary,
    *,
    force: bool = False,
) -> list[dict]:
    """Refresh changed files once, then serve all reads from ArticleIndex."""
    library.refresh(force=force)
    records = ctx.article_index.sync(library.list_entries())
    ctx.difficulty.sync_cached(records)
    ctx.difficulty.prune(
        {
            str(record.get("id") or "")
            for record in records
            if record.get("id")
        }
    )
    return records


def sync_search_index(ctx: Any, library: StudyLibrary, *, force: bool = False) -> dict:
    records = synced_article_records(ctx, library)
    progress = ctx.learning_state.bootstrap(recent_limit=1)["progress"]
    return ctx.search_index.sync(
        records,
        lambda entry: library.read(str(entry.get("id") or entry.get("article_uid")))[0],
        progress=progress,
        notebook_items=ctx.notebook.items(),
        patterns=ctx.notebook.patterns(),
        annotations=ctx.annotations.all(),
        wrong_attempts=ctx.learning_state.wrong_attempts(),
        force=force,
    )


def reload_persistent_state_services(ctx: Any) -> None:
    """Rebind state services after restoring files from a snapshot."""
    data_root = ctx.data_safety.data_root
    ctx.usage_ledger = UsageLedger(data_root / "usage" / "ledger.json")
    ctx.jobs._usage_ledger = ctx.usage_ledger
    ctx.profile = LearnerProfile(data_root)
    ctx.difficulty = DifficultyIndex(data_root)
    ctx.article_index = ArticleIndex(data_root)
    ctx.search_index = SearchIndex(data_root)
    ctx.notebook = Notebook(data_root)
    ctx.annotations = AnnotationManager(data_root)
    ctx.stats = StatsAggregator(data_root)
    ctx.learning_state = LearningStateStore(data_root)
    ctx.plan = TodayPlanManager(data_root)
    ctx.import_service = ImportService(data_root)
    ctx.dictionary_registry = DictionaryRegistry(
        data_root,
        builtin_script=ctx.renderer.dictionary_script,
        builtin_index=dictionary_index_path(ctx),
    )
    ctx.html_export = HtmlExportService(
        data_root,
        ctx.dictionary_registry,
        skill_dir=ctx.renderer.skill_dir,
    )
    ctx.weekly = WeeklyGuidance(data_root)
    ctx.qa = QAService(
        data_root,
        usage_ledger=ctx.usage_ledger,
    )


def _normalize_library_dir(raw_path: Any) -> Path:
    value = str(raw_path or "").strip()
    if not value:
        raise LibraryError("请填写文章库文件夹路径。", 400)
    path = Path(os.path.expandvars(value)).expanduser()
    if not path.is_absolute():
        raise LibraryError("文章库路径必须是绝对路径，或使用“选择文件夹”。", 400)
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise LibraryError("文章库文件夹不存在，请重新选择。", 400) from exc
    if not path.is_dir():
        raise LibraryError("文章库路径必须指向一个文件夹。", 400)
    if path == Path("/"):
        raise LibraryError("不能把整个磁盘根目录作为文章库。", 400)
    if not os.access(path, os.R_OK | os.X_OK):
        raise LibraryError("没有权限读取这个文章库文件夹。", 403)
    return path


def _make_library(library_dir: Path) -> StudyLibrary:
    from workbench.core.paths import WORKSPACE_ROOT

    return StudyLibrary(WORKSPACE_ROOT, library_dir)


def configure_library(ctx: Any, raw_path: Any) -> tuple[StudyLibrary, dict]:
    path = _normalize_library_dir(raw_path)
    with ctx.locks["library"]:
        candidate = _make_library(path)
        candidate.refresh(force=True)
        settings = {
            "library_dir": str(path),
        }
        WORKSPACE_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = WORKSPACE_SETTINGS_FILE.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, WORKSPACE_SETTINGS_FILE)
        ctx.library = candidate
        ctx.settings = settings
    return candidate, settings


# ----------------------------------------------------- submissions & budget


def submission_chain(
    body: dict,
    options: dict,
) -> tuple[list[dict], dict]:
    raw_chain = body.get("models")
    if raw_chain is None:
        raw_chain = body.get("model_chain")
    if raw_chain is None:
        raw_chain = body.get("api")
    fallback_limit = options.get("fallback_limit", body.get("fallback_limit", 2))
    max_attempts = options.get("max_attempts", body.get("max_attempts", 3))
    chain = normalize_model_chain(
        raw_chain,
        fallback_limit=int(fallback_limit or 0),
        max_attempts=int(max_attempts or 1),
    )
    article = body.get("article") if isinstance(body.get("article"), dict) else {}
    analysis_depth = str(options.get("analysis_depth") or "standard")
    try:
        exercise_count = (
            int(options["exercise_count"])
            if options.get("exercise_count") is not None and str(options.get("exercise_count")) != ""
            else None
        )
    except (TypeError, ValueError):
        exercise_count = None
    estimate = estimate_article_request(
        str(article.get("text") or ""),
        chain,
        title_hint=str(article.get("title_hint") or ""),
        source_hint=str(article.get("source_hint") or ""),
        focus=str(options.get("focus") or ""),
        exercise_count=exercise_count,
        analysis_depth=analysis_depth,
        learner_description=str(options.get("learner_description") or ""),
        fallback_limit=int(fallback_limit or 0),
        max_attempts=int(max_attempts or 1),
    )
    return chain, estimate


def hydrate_request_models(ctx: Any, body: dict) -> dict:
    """Resolve Keychain references only in model-chain fields."""
    hydrated = dict(body)
    for key in ("api", "models", "model_chain"):
        if hydrated.get(key) is not None:
            hydrated[key] = hydrate_model_secrets(hydrated[key], ctx.secret_store)
    rows = hydrated.get("articles")
    if isinstance(rows, list):
        safe_rows = []
        for row in rows:
            if isinstance(row, dict) and row.get("api") is not None:
                safe_row = dict(row)
                safe_row["api"] = hydrate_model_secrets(row["api"], ctx.secret_store)
                safe_rows.append(safe_row)
            else:
                safe_rows.append(row)
        hydrated["articles"] = safe_rows
    return hydrated


def enforce_budget(ctx: Any, chain: list[dict], estimate: dict, options: dict, body: dict) -> None:
    if not chain:
        return
    confirmed = options.get("budget_confirmed", body.get("budget_confirmed")) is True
    violations = []
    currencies: dict[str, dict] = {}
    for currency, currency_estimate in (estimate.get("currencies") or {}).items():
        normalized_currency = str(currency or "USD").upper()
        worst_cost = float((currency_estimate or {}).get("maximum") or 0)
        configs = [
            config
            for config in chain
            if str(config.get("currency") or "USD").upper() == normalized_currency
        ]
        task_budgets = [
            float(config.get("task_budget") or options.get("task_budget") or 0)
            for config in configs
            if float(config.get("task_budget") or options.get("task_budget") or 0) > 0
        ]
        daily_budgets = [
            float(config.get("daily_budget") or options.get("daily_budget") or 0)
            for config in configs
            if float(config.get("daily_budget") or options.get("daily_budget") or 0) > 0
        ]
        task_budget = min(task_budgets) if task_budgets else 0
        daily_budget = min(daily_budgets) if daily_budgets else 0
        spent_today = ctx.usage_ledger.today_total(normalized_currency)
        currency_violations = []
        if task_budget > 0 and worst_cost > task_budget:
            currency_violations.append(
                {
                    "type": "task_budget",
                    "currency": normalized_currency,
                    "budget": task_budget,
                    "estimated_worst_case": worst_cost,
                }
            )
        if daily_budget > 0 and spent_today + worst_cost > daily_budget:
            currency_violations.append(
                {
                    "type": "daily_budget",
                    "currency": normalized_currency,
                    "budget": daily_budget,
                    "spent_today": spent_today,
                    "estimated_worst_case": worst_cost,
                }
            )
        if currency_violations:
            currencies[normalized_currency] = {
                "estimated_worst_case": round(worst_cost, 8),
                "spent_today": spent_today,
                "violations": currency_violations,
            }
            violations.extend(currency_violations)
    if violations and not confirmed:
        raise ModelError(
            "预计最坏费用超过预算限制，需要二次确认后才能提交。",
            409,
            json.dumps(
                {
                    "code": "budget_confirmation_required",
                    "currency": (
                        next(iter(currencies))
                        if len(currencies) == 1
                        else ""
                    ),
                    "currencies": currencies,
                    "violations": violations,
                    "estimate": estimate,
                },
                ensure_ascii=False,
            ),
            kind="budget",
        )


def batch_budget_violations(
    ctx: Any,
    estimated_rows: list[dict],
    estimate_chains: list[list[dict]],
    options: dict,
) -> tuple[dict[str, dict], list[dict]]:
    """Aggregate a batch by currency without implicit exchange rates."""
    batch_by_currency: dict[str, float] = {}
    budget_by_currency: dict[str, float] = {}
    for estimate, chain_rows in zip(estimated_rows, estimate_chains):
        for currency, values in (estimate.get("currencies") or {}).items():
            normalized_currency = str(currency or "USD").upper()
            batch_by_currency[normalized_currency] = round(
                batch_by_currency.get(normalized_currency, 0.0)
                + float((values or {}).get("maximum") or 0),
                8,
            )
        for config in chain_rows:
            normalized_currency = str(
                config.get("currency") or "USD"
            ).upper()
            configured_budget = float(
                config.get("daily_budget")
                or options.get("daily_budget")
                or 0
            )
            if configured_budget > 0:
                budget_by_currency[normalized_currency] = min(
                    budget_by_currency.get(
                        normalized_currency,
                        configured_budget,
                    ),
                    configured_budget,
                )
    violations = []
    currencies = {}
    for currency, batch_worst in batch_by_currency.items():
        daily_budget = budget_by_currency.get(currency, 0)
        spent_today = ctx.usage_ledger.today_total(currency)
        if daily_budget > 0 and spent_today + batch_worst > daily_budget:
            violation = {
                "type": "daily_budget",
                "currency": currency,
                "budget": daily_budget,
                "spent_today": spent_today,
                "estimated_worst_case": batch_worst,
            }
            violations.append(violation)
            currencies[currency] = {
                "estimated_worst_case": batch_worst,
                "spent_today": spent_today,
                "violations": [violation],
            }
    return currencies, violations


def query_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


# ------------------------------------------------------- dictionary & study


def dictionary_index_path(ctx: Any) -> Path | None:
    script = ctx.renderer.dictionary_script
    if not script:
        return None
    gz_candidate = Path(str(script)).with_suffix(".json.gz")
    return gz_candidate.resolve() if gz_candidate.is_file() else None


def live_dictionary_search_result(ctx: Any, term: str) -> dict | None:
    query = str(term or "").strip()
    if not query or len(query) > 80 or not query.replace(" ", "").isalpha():
        return None
    index_path = dictionary_index_path(ctx)
    if not index_path:
        return None
    headword = find_headword(index_path, query)
    if not isinstance(headword, dict):
        return None
    canonical = str(headword.get("term") or query).strip()
    meaning = str(headword.get("meaning") or "").strip()
    if not canonical or not meaning:
        return None
    detail = " · ".join(
        value
        for value in (
            meaning,
            str(headword.get("pos") or "").strip(),
            str(headword.get("example_en") or "").strip(),
        )
        if value
    )
    return {
        "id": f"dictionary-live:{canonical.casefold()}",
        "kind": "vocabulary",
        "kind_label": "词汇",
        "title": canonical,
        "snippet": detail,
        "article_uid": "",
        "article_title": "",
        "source": "本地柯林斯词典",
        "year": "",
        "reading_status": "all",
        "paragraph_index": 0,
        "target_id": canonical,
        "route": "#/notebook",
        "match_rank": 3,
    }


def article_difficulty(ctx: Any, article_uid: str) -> dict:
    """Cached difficulty score and title for one article id or uid."""
    entry = ctx.article_index.get(article_uid) or {}
    difficulty = entry.get("difficulty_data")
    if not isinstance(difficulty, dict):
        difficulty = ctx.difficulty.get(article_uid) or {}
    return {
        "score": float(difficulty.get("score") or 0.0),
        "title": str(entry.get("title") or ""),
    }


def recommended_articles(
    ctx: Any,
    library: StudyLibrary,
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


def article_with_difficulty(ctx: Any, entry: dict, library: StudyLibrary) -> dict:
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

    library, _ = get_library(ctx)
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
        "notebook_items": int(summary.get("items") or 0),
        "notebook_patterns": int(summary.get("patterns") or 0),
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
    events.append(
        {
            "key": f"article:{article_uid}:complete",
            "source": "article_complete",
            "amount": amount,
            "label": f"完成精读《{title}》",
        }
    )
    update: dict[str, Any] = {"uid": article_uid, "completed_at": utc_now()}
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
    library, _ = get_library(ctx)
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
    library, _ = get_library(ctx)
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


def dashboard_overview(ctx: Any) -> dict:
    profile = ctx.profile.view()
    notebook_summary = ctx.notebook.summary()
    series = ctx.stats.series(30)
    last_7 = series[-7:]
    review_queue, due_count = ctx.notebook.review_queue(8)
    library, _ = get_library(ctx)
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
