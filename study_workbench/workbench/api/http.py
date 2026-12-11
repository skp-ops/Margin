"""Framework-independent HTTP primitives shared by the route adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Response:
    """A route outcome.

    ``payload`` is serialized as JSON. ``handled=True`` marks requests whose
    bytes were already written directly by the handler (SSE streams, file
    downloads, rendered study HTML), where a plain JSON body cannot apply.
    """

    status: int = 200
    payload: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes | None = None
    content_type: str = "application/json; charset=utf-8"
    handled: bool = False


def json_response(
    status: int,
    payload: Any,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    return Response(status=status, payload=payload, headers=dict(extra_headers or {}))


def handled_response() -> Response:
    return Response(handled=True)
