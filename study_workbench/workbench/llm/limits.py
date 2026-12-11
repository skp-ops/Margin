"""Gateway limits shared by chain normalization and transport."""

from __future__ import annotations


DEFAULT_OUTPUT_TOKENS = 16_000
MAX_OUTPUT_TOKENS = 384_000
DEFAULT_CONTEXT_WINDOW = 1_000_000
MAX_CONTEXT_WINDOW = 2_000_000
MAX_TIMEOUT_SECONDS = 3_600
MAX_FALLBACK_MODELS = 5
MAX_MODEL_ATTEMPTS = 8
# Article length ceiling accepted by analyze/estimate (spec 2.4): past this,
# a single study JSON is no longer a sensible unit of work.
MAX_ARTICLE_CHARS = 2_000_000
