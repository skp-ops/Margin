"""Shared model-gateway error type."""

from __future__ import annotations

import functools


def _error_kind_for_status(status: int) -> str:
    if status in {401, 403}:
        return "auth"
    if status == 429:
        return "rate_limit"
    if status == 504:
        return "timeout"
    if status >= 500:
        return "server"
    if status == 422:
        return "json"
    return "http"


class ModelError(RuntimeError):
    """A user-facing model or JSON error."""

    def __init__(
        self,
        message: str,
        status: int = 502,
        details: str = "",
        *,
        kind: str = "",
        usage: dict | None = None,
        calls: int = 0,
        raw_response: str = "",
        model_attempts: list[dict] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.details = details
        self.kind = kind or _error_kind_for_status(status)
        self.usage = usage or {}
        self.calls = calls
        self.raw_response = raw_response
        self.model_attempts = model_attempts or []

    @property
    def fallback_allowed(self) -> bool:
        return self.kind in {
            "network",
            "timeout",
            "rate_limit",
            "server",
            "json",
            "validation",
            "output_limit",
        }



