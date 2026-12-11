"""Search index error type."""

from __future__ import annotations


class SearchIndexError(RuntimeError):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status



