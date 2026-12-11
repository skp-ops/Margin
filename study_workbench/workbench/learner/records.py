"""Article-record refresh shared by search and learner dashboards."""

from __future__ import annotations

from typing import Any


def synced_article_records(
    ctx: Any,
    library: Any,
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


