"""The public ``workbench.llm`` facade.

Sibling modules own transport, usage, study normalization, estimation, chain
normalization, and analysis. ``client`` re-exports the names the rest of the
workbench imports so call sites stay stable while the internals split.
"""

from __future__ import annotations

from workbench.llm.analyze import analyze_article, judge_free_answer
from workbench.llm.chain import normalize_api_config, normalize_model_chain, public_api_config
from workbench.llm.estimate import estimate_article_request
from workbench.llm.normalize import (
    _normalize_exercise,
    assign_exercise_paragraphs,
    extract_json_object,
    normalize_study,
)
from workbench.llm.errors import ModelError
from workbench.llm.limits import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_OUTPUT_TOKENS,
    MAX_CONTEXT_WINDOW,
    MAX_FALLBACK_MODELS,
    MAX_MODEL_ATTEMPTS,
    MAX_OUTPUT_TOKENS,
    MAX_TIMEOUT_SECONDS,
)
from workbench.llm.transport import (
    _provider_token_limit,
    _ssl_context,
    call_model,
    test_model,
)
from workbench.llm.usage import usage_cost

__all__ = [
    "ModelError",
    "analyze_article",
    "assign_exercise_paragraphs",
    "call_model",
    "estimate_article_request",
    "extract_json_object",
    "judge_free_answer",
    "normalize_api_config",
    "normalize_model_chain",
    "normalize_study",
    "public_api_config",
    "test_model",
    "usage_cost",
]
