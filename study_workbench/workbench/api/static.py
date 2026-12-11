"""Framework-independent response writers and static file serving.

These helpers keep byte-level HTTP concerns out of the route functions. They
operate on a ``BaseHTTPRequestHandler``-shaped object, so the only code that
knows about ``http.server`` is this adapter.
"""

from __future__ import annotations

import json
import mimetypes
import urllib.parse
from http import HTTPStatus
from pathlib import Path
from typing import Any

from workbench.api.http import Response
from workbench.core.common import json_safe
from workbench.core.errors import LibraryError
from workbench.core.paths import WEB_ROOT


def send_json(
    handler: Any,
    status: int,
    payload: Any,
    extra_headers: dict[str, str] | None = None,
) -> None:
    encoded = json.dumps(json_safe(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(encoded)))
    handler.send_header("Cache-Control", "no-store")
    handler._common_headers()
    for key, value in (extra_headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(encoded)


def send_error_json(
    handler: Any,
    status: int,
    message: str,
    *,
    details: str | dict[str, Any] = "",
) -> None:
    payload = {"error": message}
    if details:
        payload["details"] = (
            details if isinstance(details, dict) else details[:12000]
        )
    send_json(handler, status, payload)


def send_file(
    handler: Any,
    path: Path,
    *,
    cache_control: str = "no-cache",
    download_name: str = "",
) -> None:
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise LibraryError("文件不存在。", 404) from exc
    size = resolved.stat().st_size
    content_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
        content_type += "; charset=utf-8"
    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(size))
    handler.send_header("Cache-Control", cache_control)
    handler._common_headers()
    if download_name:
        safe_ascii = download_name.encode("ascii", "ignore").decode("ascii") or "study.json"
        quoted = urllib.parse.quote(download_name)
        handler.send_header(
            "Content-Disposition",
            f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{quoted}",
        )
    handler.end_headers()
    with resolved.open("rb") as handle:
        while chunk := handle.read(1024 * 128):
            handler.wfile.write(chunk)


def send_html(handler: Any, content: str, status: int = 200) -> None:
    send_bytes(
        handler,
        status,
        content.encode("utf-8"),
        content_type="text/html; charset=utf-8",
    )


def send_bytes(
    handler: Any,
    status: int,
    encoded: bytes,
    *,
    content_type: str,
    cache_control: str = "no-store",
    extra_headers: dict[str, str] | None = None,
) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(encoded)))
    handler.send_header("Cache-Control", cache_control)
    handler._common_headers()
    for key, value in (extra_headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(encoded)


def send_download_text(
    handler: Any,
    content: str,
    *,
    content_type: str,
    filename: str,
) -> None:
    safe_ascii = filename.encode("ascii", "ignore").decode("ascii") or "download.txt"
    send_bytes(
        handler,
        200,
        content.encode("utf-8"),
        content_type=content_type,
        extra_headers={
            "Content-Disposition": (
                f"attachment; filename=\"{safe_ascii}\"; "
                f"filename*=UTF-8''{urllib.parse.quote(filename)}"
            )
        },
    )


def send_response(handler: Any, response: Response) -> None:
    if response.handled:
        return
    if response.body is not None:
        cache_control = response.headers.pop("Cache-Control", "no-store")
        send_bytes(
            handler,
            response.status,
            response.body,
            content_type=response.content_type,
            cache_control=cache_control,
            extra_headers=response.headers,
        )
        return
    send_json(handler, response.status, response.payload, extra_headers=response.headers)


def serve_static(handler: Any, request_path: str) -> None:
    relative = "index.html" if request_path in {"", "/"} else request_path.lstrip("/")
    if relative.startswith("assets/"):
        relative = relative.removeprefix("assets/")
    candidate = (WEB_ROOT / relative).resolve()
    if WEB_ROOT.resolve() not in candidate.parents and candidate != WEB_ROOT.resolve():
        raise LibraryError("无效的资源路径。", 404)
    if not candidate.is_file():
        raise LibraryError("页面或资源不存在。", 404)
    send_file(handler, candidate)
