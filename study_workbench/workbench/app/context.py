"""Application context: one explicit bag of runtime services.

The composition root assembles every runtime service into an ``AppContext``
and hands it to the HTTP adapter. Routes and services read services from the
context instead of reaching back into the entry point, so the same context can
be swapped wholesale in tests without touching module globals.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AppContext:
    library: Any
    settings: dict
    usage_ledger: Any
    jobs: Any
    batches: Any
    profile: Any
    difficulty: Any
    article_index: Any
    search_index: Any
    notebook: Any
    annotations: Any
    stats: Any
    learning_state: Any
    data_safety: Any
    import_service: Any
    dictionary_registry: Any
    html_export: Any
    plan: Any
    weekly: Any
    qa: Any
    renderer: Any
    secret_store: Any
    request_guard: Any = None
    code_fingerprint: str = ""
    locks: dict[str, Any] = field(default_factory=dict)
