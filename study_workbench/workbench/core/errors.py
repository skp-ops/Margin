"""Small shared error types with an HTTP status attached."""

from __future__ import annotations


class LibraryError(RuntimeError):
    """A user-facing error raised by the local study library."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
