"""OpenAI-compatible HTTP transport: SSL, SSE, retries, and a single model call."""

from __future__ import annotations

import copy
import functools
import json
import math
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from workbench.core.common import empty_usage, list_value as _as_list, strict_text_value as _text
from workbench.llm.chain import normalize_api_config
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
from workbench.llm.units import _estimate_tokens, _integer, _number
from workbench.llm.usage import _merge_usage, _usage_from_response, usage_cost




def _ssl_context(custom_ca_file: str = "") -> ssl.SSLContext:
    """Build a CA-backed context without relying on an empty framework store."""
    candidates: list[Path] = []
    env_ca = os.environ.get("SSL_CERT_FILE", "").strip()
    if env_ca:
        candidates.append(Path(env_ca).expanduser())
    try:
        import certifi  # type: ignore

        candidates.append(Path(certifi.where()))
    except Exception:
        pass
    candidates.extend(
        [
            Path("/etc/ssl/cert.pem"),
            Path("/opt/homebrew/etc/ca-certificates/cert.pem"),
            Path("/usr/local/etc/openssl@3/cert.pem"),
            Path("/etc/ssl/certs/ca-certificates.crt"),
        ]
    )

    seen: set[Path] = set()
    for candidate in candidates:
        try:
            candidate = candidate.resolve()
        except OSError:
            continue
        if candidate in seen or not candidate.is_file():
            continue
        seen.add(candidate)
        try:
            context = ssl.create_default_context(cafile=str(candidate))
        except (OSError, ssl.SSLError):
            continue
        if context.cert_store_stats().get("x509_ca", 0) > 0:
            if custom_ca_file:
                try:
                    context.load_verify_locations(cafile=str(Path(custom_ca_file).expanduser()))
                except (OSError, ssl.SSLError) as exc:
                    raise ModelError(f"无法加载自定义 CA 证书：{exc}", 400) from exc
            return context

    context = ssl.create_default_context()
    if context.cert_store_stats().get("x509_ca", 0) > 0:
        if custom_ca_file:
            try:
                context.load_verify_locations(cafile=str(Path(custom_ca_file).expanduser()))
            except (OSError, ssl.SSLError) as exc:
                raise ModelError(f"无法加载自定义 CA 证书：{exc}", 400) from exc
        return context
    if custom_ca_file:
        try:
            context = ssl.create_default_context(cafile=str(Path(custom_ca_file).expanduser()))
            if context.cert_store_stats().get("x509_ca", 0) > 0:
                return context
        except (OSError, ssl.SSLError) as exc:
            raise ModelError(f"无法加载自定义 CA 证书：{exc}", 400) from exc
    raise ModelError(
        "Python 没有找到可用的 HTTPS CA 证书。请在 API 设置中指定 CA 证书文件（PEM），"
        "或把 SSL_CERT_FILE 指向系统证书包。",
        502,
    )


def _number(value: Any, default: float = 0.0, *, minimum: float = 0.0, maximum: float = 1_000_000.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(minimum, min(maximum, number))


def _integer(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _endpoint(base_url: str, mode: str) -> str:
    endpoint = "/responses" if mode == "responses" else "/chat/completions"
    if base_url.endswith(endpoint):
        return base_url
    return base_url + endpoint


def _friendly_http_error(status: int, body: str) -> str:
    detail = body.strip()
    try:
        parsed = json.loads(body)
        error = parsed.get("error")
        if isinstance(error, dict):
            detail = _text(error.get("message") or error.get("detail")) or detail
        elif error:
            detail = _text(error)
        elif parsed.get("message"):
            detail = _text(parsed.get("message"))
    except (json.JSONDecodeError, TypeError):
        pass
    detail = re.sub(r"\s+", " ", detail)[:600]
    if status == 401:
        return "API 认证失败，请检查 API Key。"
    if status == 403:
        return "模型接口拒绝访问，请检查账号权限、模型名称或区域限制。"
    if status == 404:
        return "没有找到模型接口或模型名称，请检查 Base URL 和模型名称。"
    if status == 429:
        return "模型接口限流或额度不足，请稍后重试或检查账户额度。"
    if status >= 500:
        return f"模型服务暂时不可用（HTTP {status}）。"
    return f"模型接口返回错误（HTTP {status}）" + (f"：{detail}" if detail else "。")


def _decode_sse_error(body: str) -> str:
    messages = []
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        error = event.get("error")
        if isinstance(error, dict) and error.get("message"):
            messages.append(str(error["message"]))
    return " ".join(messages)


def _post_json(url: str, api_key: str, body: dict, timeout: int, ca_file: str = "") -> dict:
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Periodical-Study-Workbench/1.0",
        },
    )
    try:
        context = _ssl_context(ca_file) if url.startswith("https://") else None
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        sse_detail = _decode_sse_error(raw)
        raise ModelError(
            _friendly_http_error(exc.code, raw),
            exc.code if exc.code in {400, 401, 403, 404, 429} else 502,
            sse_detail or raw[:1000],
            raw_response=raw,
        ) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLCertVerificationError):
            message = (
                "模型接口的 HTTPS 证书校验失败。若使用公司代理或自签名证书，"
                "请在 API 设置中填写对应的 CA 证书（PEM）。"
            )
        elif isinstance(reason, ssl.SSLError):
            message = "无法与模型接口建立安全连接，请检查 HTTPS 地址、代理或 CA 证书。"
        else:
            message = f"无法连接模型接口：{reason}"
        if isinstance(reason, (ssl.SSLCertVerificationError, ssl.SSLError)):
            raise ModelError(message, 502, kind="config", raw_response=str(reason)) from exc
        raise ModelError(message, 502, kind="network", raw_response=str(reason)) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ModelError(
            "模型请求超时。可以稍后重试，或在 API 设置中提高超时时间。",
            504,
            kind="timeout",
        ) from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelError(
            "模型接口返回的内容不是 JSON。",
            502,
            raw[:1000],
            kind="json",
            raw_response=raw,
        ) from exc
    if not isinstance(parsed, dict):
        raise ModelError(
            "模型接口返回了意外格式。",
            502,
            str(parsed)[:1000],
            kind="json",
            raw_response=raw,
        )
    return parsed


def _message_text(message: Any) -> str:
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                parts.append(_text(part.get("text") or part.get("content")))
        return "".join(parts)
    if isinstance(message.get("refusal"), str):
        return message["refusal"]
    return ""


def _chat_output(parsed: dict) -> str:
    choices = _as_list(parsed.get("choices"))
    if not choices or not isinstance(choices[0], dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            raise ModelError(
                _friendly_http_error(502, json.dumps(parsed, ensure_ascii=False)),
                502,
                kind="server",
                raw_response=json.dumps(parsed, ensure_ascii=False)[:60000],
            )
        raise ModelError(
            "模型接口没有返回 choices。",
            502,
            json.dumps(parsed, ensure_ascii=False)[:1000],
            kind="json",
            raw_response=json.dumps(parsed, ensure_ascii=False)[:60000],
        )
    choice = choices[0]
    if choice.get("finish_reason") == "length":
        raise ModelError(
            "模型输出达到长度上限，精读 JSON 被截断。请在 设置 → 模型中心 → "
            "大模型上下文与输出 中提高“单次最大输出 tokens”，或缩短文章。",
            422,
            kind="output_limit",
        )
    text = _message_text(choice.get("message") or choice.get("delta"))
    if not text and isinstance(choice.get("text"), str):
        text = choice["text"]
    if not text.strip():
        raise ModelError("模型返回了空内容。", 502, kind="json")
    return text.strip()


def _responses_output(parsed: dict) -> str:
    if isinstance(parsed.get("output_text"), str) and parsed["output_text"].strip():
        return parsed["output_text"].strip()
    parts: list[str] = []
    for item in _as_list(parsed.get("output")):
        if not isinstance(item, dict):
            continue
        for content in _as_list(item.get("content")):
            if not isinstance(content, dict):
                continue
            text = content.get("text")
            if isinstance(text, str):
                parts.append(text)
    text = "".join(parts).strip()
    if not text:
        error = parsed.get("error")
        detail = json.dumps(error, ensure_ascii=False) if error else json.dumps(parsed, ensure_ascii=False)
        raise ModelError(
            "Responses 接口没有返回可读取的文本。",
            502,
            detail[:1000],
            kind="json",
            raw_response=detail[:60000],
        )
    return text


def _provider_token_limit(details: str, requested: int) -> int | None:
    """Extract a smaller server-advertised output limit from an error message.

    Recognised shapes include the common provider phrasings::

        max_tokens is too large; maximum is 32768 tokens
        Invalid value: max_tokens: [1, 8192]
        max_tokens must be between 1 and 8192
        max_tokens must be less than or equal to 8192
        max_tokens up to 8192 / no more than 8192 tokens

    Only values in ``256 <= value < requested`` are trusted, so a request that
    is already inside the provider limit is never lowered accidentally.
    """
    text = re.sub(r"\s+", " ", str(details or "").lower())
    if not any(
        token in text
        for token in (
            "too large",
            "exceed",
            "maximum",
            "max",
            "limit",
            "less than",
            "at most",
            "up to",
            "more than",
            "between",
            "range",
            "<=",
            "≤",
            "[",
        )
    ):
        return None
    patterns = [
        # Range expressions: "[1, 8192]", "between 1 and 8192".
        r"\[\s*[0-9]{1,7}\s*,\s*([0-9]{3,7})\s*\]",
        r"between\s+[0-9]{1,7}\s+and\s+([0-9]{3,7})",
        r"(?:maximum|max|limit(?:ed)?(?: to)?|less than or equal to|at most|up to|"
        r"no more than|must be\s*(?:<=|≤))\D{0,28}([0-9]{3,7})\s*(?:tokens?)?",
        r"([0-9]{3,7})\s*tokens?\D{0,16}(?:maximum|max|limit|allowed)",
    ]
    candidates: list[int] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            try:
                value = int(match.group(1))
            except ValueError:
                continue
            if 256 <= value < requested:
                candidates.append(value)
    return min(candidates) if candidates else None


def _estimate_tokens(text: str) -> int:
    value = str(text or "")
    words = len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*|[\u4e00-\u9fff]", value))
    return max(1, int(math.ceil(max(len(value) / 4.0, words * 1.25))))


def call_model(
    config: dict,
    messages: list[dict],
    *,
    max_tokens: int | None = None,
    json_mode: bool = False,
) -> dict:
    """Call one model and return text plus normalized usage and call count."""
    cfg = normalize_api_config(config)
    url = _endpoint(cfg["base_url"], cfg["api_mode"])
    output_limit = max_tokens or cfg["max_tokens"]
    usage = empty_usage(reported=False)
    usage["usage_reported"] = True
    raw_responses: list[str] = []
    call_count = 0

    def send(body: dict) -> tuple[dict, str]:
        nonlocal call_count
        call_count += 1
        try:
            parsed = _post_json(url, cfg["api_key"], body, cfg["timeout_seconds"], cfg["ca_file"])
        except ModelError as exc:
            exc.calls = call_count
            exc.usage = copy.deepcopy(usage)
            if exc.raw_response:
                raw_responses.append(exc.raw_response)
            raise
        text = _responses_output(parsed) if cfg["api_mode"] == "responses" else _chat_output(parsed)
        raw_responses.append(text)
        _merge_usage(
            usage,
            _usage_from_response(
                parsed,
                mode=cfg["api_mode"],
                messages=messages,
                output_text=text,
            ),
        )
        return parsed, text

    try:
        if cfg["api_mode"] == "responses":
            body = {
                "model": cfg["model"],
                "input": messages,
                "max_output_tokens": output_limit,
            }
            try:
                _parsed, text = send(body)
            except ModelError as exc:
                lower_limit = _provider_token_limit(exc.details, output_limit)
                if not lower_limit:
                    raise
                body["max_output_tokens"] = lower_limit
                _parsed, text = send(body)
        else:
            body = {
                "model": cfg["model"],
                "messages": messages,
                "max_tokens": output_limit,
                "stream": False,
            }
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            try:
                _parsed, text = send(body)
            except ModelError as exc:
                details = exc.details.lower()
                retry_required = False
                if exc.status in {400, 422} and "max_tokens" in details and "max_completion_tokens" in details:
                    body["max_completion_tokens"] = body.pop("max_tokens", output_limit)
                    retry_required = True
                lower_limit = _provider_token_limit(exc.details, output_limit)
                if lower_limit is not None:
                    token_key = "max_completion_tokens" if "max_completion_tokens" in body else "max_tokens"
                    body[token_key] = lower_limit
                    retry_required = True
                unsupported_json_mode = (
                    json_mode
                    and exc.status in {400, 404, 422}
                    and any(token in details for token in ("response_format", "json mode"))
                )
                if unsupported_json_mode:
                    body.pop("response_format", None)
                    retry_required = True
                if not retry_required:
                    raise
                _parsed, text = send(body)
    except ModelError as exc:
        exc.calls = max(call_count, exc.calls)
        exc.usage = copy.deepcopy(usage)
        if raw_responses and not exc.raw_response:
            exc.raw_response = "\n\n".join(raw_responses)
        raise

    usage["total_tokens"] = max(
        int(usage.get("total_tokens", 0)),
        int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0)),
    )
    return {
        "text": text,
        "usage": usage,
        "calls": call_count,
        "raw_responses": raw_responses,
    }


def _coerce_call_result(result: Any, messages: list[dict]) -> dict:
    """Keep test doubles and third-party integrations of the old text API working."""
    if isinstance(result, dict) and isinstance(result.get("text"), str):
        normalized = copy.deepcopy(result)
        normalized.setdefault(
            "usage",
            _usage_from_response({}, mode="chat", messages=messages, output_text=result["text"]),
        )
        normalized.setdefault("calls", 1)
        normalized.setdefault("raw_responses", [result["text"]])
        return normalized
    text = str(result or "")
    return {
        "text": text,
        "usage": _usage_from_response({}, mode="chat", messages=messages, output_text=text),
        "calls": 1,
        "raw_responses": [text],
    }


def test_model(config: dict) -> dict:
    result = call_model(
        config,
        [
            {"role": "system", "content": "You are a connection test. Reply with exactly OK."},
            {"role": "user", "content": "Reply with exactly OK."},
        ],
        max_tokens=16,
        json_mode=False,
    )
    return {"ok": True, "message": result["text"][:80], "usage": result["usage"]}


