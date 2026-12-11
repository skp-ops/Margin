"""Cross-cutting application services.

These functions used to live on ``server.py`` and read module-level
singletons. They now take an ``AppContext`` as their first argument so the
HTTP routes and the composition root share one explicit service graph.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workbench.core.persistence import UsageLedger
from workbench.learner.plan import TodayPlanManager
from workbench.learner.profile import LearnerProfile
from workbench.learner.records import synced_article_records
from workbench.learner.state import LearningStateStore
from workbench.learner.stats import StatsAggregator
from workbench.learner.weekly import WeeklyGuidance
from workbench.library.difficulty import DifficultyIndex
from workbench.library.exporter import DictionaryRegistry, HtmlExportService
from workbench.library.importer import ImportService
from workbench.library.index import ArticleIndex
from workbench.library.store import StudyLibrary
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
    exercise_level = options.get("exercise_level")
    estimate = estimate_article_request(
        str(article.get("text") or ""),
        chain,
        title_hint=str(article.get("title_hint") or ""),
        source_hint=str(article.get("source_hint") or ""),
        focus=str(options.get("focus") or ""),
        exercise_count=exercise_count,
        exercise_level=exercise_level,
        focus_presets=options.get("focus_presets"),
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


