"""OpenAI-compatible model transport and study JSON normalization."""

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
from workbench.llm.prompts import (
    build_system_prompt,
    build_user_prompt,
    normalize_analysis_depth,
    normalize_exercise_count,
)
from workbench.core.validation import (
    apply_json_patch,
    diff_json,
    issue_paths,
    issues_by_paragraph,
    validate_patch_scope,
    validate_study_fields,
)


DEFAULT_OUTPUT_TOKENS = 16_000
MAX_OUTPUT_TOKENS = 384_000
DEFAULT_CONTEXT_WINDOW = 1_000_000
MAX_CONTEXT_WINDOW = 2_000_000
MAX_TIMEOUT_SECONDS = 3_600
MAX_FALLBACK_MODELS = 5
MAX_MODEL_ATTEMPTS = 8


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


@functools.lru_cache(maxsize=8)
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


def normalize_api_config(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ModelError("缺少模型 API 配置。", 400)
    base_url = _text(raw.get("base_url"))
    api_key = _text(raw.get("api_key"))
    model = _text(raw.get("model"))
    api_mode = _text(raw.get("api_mode")) or "chat"
    try:
        max_tokens = int(raw.get("max_tokens") or DEFAULT_OUTPUT_TOKENS)
    except (TypeError, ValueError):
        max_tokens = DEFAULT_OUTPUT_TOKENS
    try:
        model_max_tokens = int(raw.get("model_max_tokens") or MAX_OUTPUT_TOKENS)
    except (TypeError, ValueError):
        model_max_tokens = MAX_OUTPUT_TOKENS
    try:
        context_window = int(raw.get("context_window") or DEFAULT_CONTEXT_WINDOW)
    except (TypeError, ValueError):
        context_window = DEFAULT_CONTEXT_WINDOW
    try:
        timeout = int(raw.get("timeout_seconds") or 300)
    except (TypeError, ValueError):
        timeout = 300
    currency = re.sub(r"[^A-Za-z]", "", _text(raw.get("currency"))).upper()[:8] or "USD"
    if not base_url:
        raise ModelError("请填写 API Base URL。", 400)
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ModelError("API Base URL 必须是以 http:// 或 https:// 开头的有效地址。", 400)
    if parsed.username or parsed.password:
        raise ModelError("API Base URL 不应包含用户名或密码。", 400)
    if not api_key:
        raise ModelError("请填写 API Key。", 400)
    if not model:
        raise ModelError("请填写模型名称。", 400)
    if api_mode not in {"chat", "responses"}:
        api_mode = "chat"
    model_max_tokens = max(256, min(MAX_OUTPUT_TOKENS, model_max_tokens))
    context_window = max(model_max_tokens, min(MAX_CONTEXT_WINDOW, context_window))
    max_tokens = max(256, min(model_max_tokens, max_tokens))
    ca_file = _text(raw.get("ca_file"))
    if ca_file:
        ca_path = Path(ca_file).expanduser()
        if not ca_path.is_file():
            raise ModelError("自定义 CA 证书文件不存在，请检查证书路径。", 400)
        ca_file = str(ca_path.resolve())
    return {
        "base_url": base_url.rstrip("/"),
        "api_key": api_key,
        "model": model,
        "api_mode": api_mode,
        "max_tokens": max_tokens,
        "model_max_tokens": model_max_tokens,
        "context_window": context_window,
        "timeout_seconds": max(30, min(MAX_TIMEOUT_SECONDS, timeout)),
        "ca_file": ca_file,
        "auto_repair_json": raw.get("auto_repair_json", True) is not False,
        "model_id": _text(raw.get("model_id") or raw.get("id")),
        "name": _text(raw.get("name")),
        "fallback_priority": _integer(
            raw.get("fallback_priority"),
            0,
            minimum=0,
            maximum=1000,
        ),
        "allow_fallback": raw.get("allow_fallback", True) is not False,
        "input_price_per_million": _number(
            raw.get("input_price_per_million"),
            0.0,
            maximum=1_000_000.0,
        ),
        "output_price_per_million": _number(
            raw.get("output_price_per_million"),
            0.0,
            maximum=1_000_000.0,
        ),
        "currency": currency,
        "task_budget": _number(raw.get("task_budget"), 0.0, maximum=1_000_000_000.0),
        "daily_budget": _number(raw.get("daily_budget"), 0.0, maximum=1_000_000_000.0),
        "review_repairs": raw.get("review_repairs", False) is True,
    }


def public_api_config(config: dict) -> dict:
    """Return model metadata safe to expose in task status or article JSON."""
    return {
        "model_id": config.get("model_id", ""),
        "name": config.get("name", ""),
        "model": config.get("model", ""),
        "api_mode": config.get("api_mode", "chat"),
        "max_tokens": config.get("max_tokens", DEFAULT_OUTPUT_TOKENS),
        "model_max_tokens": config.get("model_max_tokens", MAX_OUTPUT_TOKENS),
        "context_window": config.get("context_window", DEFAULT_CONTEXT_WINDOW),
        "fallback_priority": config.get("fallback_priority", 0),
        "allow_fallback": config.get("allow_fallback", True),
        "input_price_per_million": config.get("input_price_per_million", 0.0),
        "output_price_per_million": config.get("output_price_per_million", 0.0),
        "currency": config.get("currency", "USD"),
        "task_budget": config.get("task_budget", 0.0),
        "daily_budget": config.get("daily_budget", 0.0),
    }


def normalize_model_chain(
    raw_chain: Any,
    *,
    fallback_limit: int = 2,
    max_attempts: int = 3,
) -> list[dict]:
    """Normalize an ordered model chain while preserving caller order."""
    if isinstance(raw_chain, dict):
        raw_items = [raw_chain]
    elif isinstance(raw_chain, list):
        raw_items = [item for item in raw_chain if isinstance(item, dict)]
    else:
        raise ModelError("缺少有序模型链。", 400, kind="config")
    if not raw_items:
        raise ModelError("模型链不能为空。", 400, kind="config")
    configurations = [normalize_api_config(item) for item in raw_items]
    for index, config in enumerate(configurations):
        if not config.get("model_id"):
            config["model_id"] = f"route-{index + 1}"
        config["fallback_priority"] = index
    fallback_limit = _integer(fallback_limit, 2, minimum=0, maximum=MAX_FALLBACK_MODELS)
    max_attempts = _integer(max_attempts, fallback_limit + 1, minimum=1, maximum=MAX_MODEL_ATTEMPTS)
    limit = min(len(configurations), fallback_limit + 1, max_attempts)
    return configurations[:limit]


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


def _merge_usage(target: dict, addition: dict) -> dict:
    target["input_tokens"] = int(target.get("input_tokens", 0)) + int(addition.get("input_tokens", 0))
    target["output_tokens"] = int(target.get("output_tokens", 0)) + int(addition.get("output_tokens", 0))
    target["total_tokens"] = int(target.get("total_tokens", 0)) + int(addition.get("total_tokens", 0))
    target["usage_reported"] = bool(target.get("usage_reported")) and bool(addition.get("usage_reported"))
    target["estimated"] = bool(target.get("estimated")) or bool(addition.get("estimated"))
    return target


def _usage_from_response(
    parsed: dict,
    *,
    mode: str,
    messages: list[dict],
    output_text: str,
) -> dict:
    raw_usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
    input_tokens = raw_usage.get("input_tokens")
    if input_tokens is None:
        input_tokens = raw_usage.get("prompt_tokens")
    output_tokens = raw_usage.get("output_tokens")
    if output_tokens is None:
        output_tokens = raw_usage.get("completion_tokens")
    total_tokens = raw_usage.get("total_tokens")
    reported = any(
        value is not None and not isinstance(value, bool)
        for value in (input_tokens, output_tokens, total_tokens)
    )
    try:
        input_value = max(0, int(input_tokens or 0))
    except (TypeError, ValueError):
        input_value = 0
    try:
        output_value = max(0, int(output_tokens or 0))
    except (TypeError, ValueError):
        output_value = 0
    if not input_value:
        input_text = json.dumps(messages, ensure_ascii=False)
        input_value = _estimate_tokens(input_text)
        reported = False
    if not output_value:
        output_value = _estimate_tokens(output_text)
        reported = False
    try:
        total_value = max(int(total_tokens or 0), input_value + output_value)
    except (TypeError, ValueError):
        total_value = input_value + output_value
    return {
        "input_tokens": input_value,
        "output_tokens": output_value,
        "total_tokens": total_value,
        "usage_reported": reported,
        "estimated": not reported,
        "mode": mode,
    }


def usage_cost(usage: dict, config: dict) -> float:
    input_tokens = max(0, int(usage.get("input_tokens", 0) or 0))
    output_tokens = max(0, int(usage.get("output_tokens", 0) or 0))
    input_price = _number(config.get("input_price_per_million"), 0.0)
    output_price = _number(config.get("output_price_per_million"), 0.0)
    return round(
        input_tokens / 1_000_000 * input_price
        + output_tokens / 1_000_000 * output_price,
        8,
    )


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


def _strip_fence(text: str) -> str:
    value = text.strip().lstrip("\ufeff")
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", value, re.IGNORECASE | re.DOTALL)
    if match:
        return match.group(1).strip()
    if value.lower().startswith("json\n"):
        return value[5:].strip()
    return value


def _remove_trailing_commas(text: str) -> str:
    return re.sub(r",(\s*[}\]])", r"\1", text)


def extract_json_object(text: str) -> dict:
    value = _strip_fence(text)
    decoder = json.JSONDecoder()
    starts = [index for index, char in enumerate(value) if char == "{"]
    for start in starts:
        try:
            parsed, _ = decoder.raw_decode(value[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    repaired = _remove_trailing_commas(value)
    for start in [index for index, char in enumerate(repaired) if char == "{"]:
        try:
            parsed, _ = decoder.raw_decode(repaired[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    excerpt = value[:600].replace("\n", " ")
    raise ModelError(
        "模型没有返回可解析的精读 JSON。可以重试，或换用更擅长结构化输出的模型。",
        422,
        excerpt,
        kind="json",
        raw_response=value[:60000],
    )


def _dict_list(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _normalize_alt(value: Any) -> dict:
    output = {"expr": "", "usage": "", "example": ""}
    if isinstance(value, dict):
        output = {
            "expr": _text(value.get("expr") or value.get("expression")),
            "usage": _text(value.get("usage") or value.get("note")),
            "example": _text(value.get("example") or value.get("example_en")),
        }
    else:
        output["expr"] = _text(value)
    # The upstream renderer treats a non-empty object as content. Keep missing
    # alternatives as {} so it does not draw an empty upgrade box.
    return output if any(output.values()) else {}


def _normalize_choice_answer(exercise: dict, options: list[Any]) -> str:
    """Map every validator-accepted answer form to a canonical option letter.

    Conventions:
    - A canonical letter (``"A"``..) always wins when present.
    - Numeric ``answer`` / ``answer_index`` / ``correct`` values are one-based
      (``1..len(options)``), matching the compatibility endpoints the aliases
      exist for; ``0`` is tolerated as the first option. The validator accepts
      the same value range, so nothing accepted by validation can crash here.
    - A value matching an option's text is resolved as a last resort.
    """
    answer = exercise.get("answer")
    answer_index = exercise.get("answer_index")
    if answer_index is None:
        answer_index = exercise.get("correct")
    option_count = len(options)
    letter_answer = _text(answer).upper()
    if letter_answer in {chr(65 + index) for index in range(option_count)}:
        return letter_answer
    for candidate in (answer_index, answer):
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, int):
            number = candidate
        elif isinstance(candidate, float) and candidate.is_integer():
            number = int(candidate)
        else:
            candidate_text = _text(candidate)
            if not candidate_text.isdigit():
                continue
            number = int(candidate_text)
        if 1 <= number <= option_count:
            return chr(64 + number)
        if number == 0:
            return "A"
    for index, option in enumerate(options, start=0):
        option_text = _text(option.get("text") if isinstance(option, dict) else option)
        if letter_answer == option_text.upper():
            return chr(65 + index)
    return ""


def _normalize_exercise(raw: Any, paragraph_index: int | None = None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    exercise = copy.deepcopy(raw)
    ex_type = _text(exercise.get("type")).lower().replace("-", "_")
    aliases = {
        "multiple_choice": "choice",
        "translation": "c2e",
        "chinese_to_english": "c2e",
        "grammar_correction": "correction",
    }
    ex_type = aliases.get(ex_type, ex_type)
    if ex_type not in {"choice", "cloze", "correction", "paraphrase", "c2e", "speaking", "writing", "recall"}:
        ex_type = "cloze"
    exercise["type"] = ex_type
    exercise["prompt_cn"] = _text(exercise.get("prompt_cn") or exercise.get("prompt"))
    exercise["prompt_en"] = _text(exercise.get("prompt_en") or exercise.get("question_en"))
    exercise["hints"] = [_text(item) for item in _as_list(exercise.get("hints")) if _text(item)]
    exercise["explanation"] = _text(exercise.get("explanation"))
    if paragraph_index is not None:
        exercise["_paragraph"] = paragraph_index
    if ex_type == "choice":
        options = _as_list(exercise.get("options"))
        normalized_options = []
        for option in options:
            if isinstance(option, dict):
                normalized_options.append(_text(option.get("text") or option.get("label")))
            else:
                normalized_options.append(_text(option))
        normalized_options = [option for option in normalized_options if option]
        exercise["options"] = normalized_options
        answer = _normalize_choice_answer(exercise, normalized_options)
        if answer:
            exercise["answer"] = answer
        if len(normalized_options) not in {3, 4} or not answer:
            raise ModelError(
                f"第 {paragraph_index or '文章级'} 段的选择题格式不完整：需要 3-4 个选项且恰好一个有效答案。",
                422,
                kind="validation",
            )
    else:
        exercise["answer_en"] = _text(
            exercise.get("answer_en") or exercise.get("reference") or exercise.get("answer")
        )
    return exercise


def normalize_study(raw: Any) -> tuple[dict, list[str]]:
    """Normalize tolerant model output into the skill's JSON contract."""
    if not isinstance(raw, dict):
        raise ModelError("模型返回的顶层内容不是 JSON 对象。", 422, kind="validation")
    data = copy.deepcopy(raw)
    for wrapper in ("study", "data", "article"):
        nested = data.get(wrapper)
        if isinstance(nested, dict) and isinstance(nested.get("meta"), dict):
            data = copy.deepcopy(nested)
            break
    warnings: list[str] = []
    meta = data.get("meta")
    if not isinstance(meta, dict):
        raise ModelError("模型返回的 JSON 缺少 meta。", 422, kind="validation")
    meta["title_en"] = _text(meta.get("title_en"))
    meta["title_cn"] = _text(meta.get("title_cn"))
    meta["source"] = _text(meta.get("source"))
    meta["difficulty"] = _text(meta.get("difficulty")) or "外刊进阶 / C1"
    meta["category"] = _text(meta.get("category")) or "综合外刊"
    meta["background"] = _text(meta.get("background"))
    meta["reading_question"] = _text(meta.get("reading_question"))
    meta["argument_map"] = [
        {"label": _text(item.get("label")), "text": _text(item.get("text"))}
        for item in _dict_list(meta.get("argument_map"))
        if _text(item.get("text"))
    ][:5]
    if not meta["title_en"] and not meta["title_cn"]:
        raise ModelError("模型返回的精读 JSON 没有文章标题。", 422, kind="validation")
    if not meta["argument_map"]:
        warnings.append("论证地图为空，精读页的全局结构提示会较弱。")
    data["meta"] = meta

    paragraphs = _as_list(data.get("paragraphs"))
    if not paragraphs:
        raise ModelError("模型返回的 paragraphs 为空。", 422, kind="validation")
    normalized_paragraphs = []
    seen_indices: set[int] = set()
    for number, paragraph in enumerate(paragraphs, start=1):
        if not isinstance(paragraph, dict):
            raise ModelError(f"第 {number} 个段落不是 JSON 对象。", 422, kind="validation")
        para = copy.deepcopy(paragraph)
        try:
            index = int(para.get("index") or number)
        except (TypeError, ValueError):
            index = number
        if index in seen_indices:
            index = number
        seen_indices.add(index)
        para["index"] = index
        para["topic"] = _text(para.get("topic")) or f"第 {index} 段"
        para["reading_note"] = _text(para.get("reading_note"))
        para["en"] = _text(para.get("en"))
        para["cn"] = _text(para.get("cn"))
        if not para["en"]:
            raise ModelError(f"第 {index} 段缺少英文原文。", 422, kind="validation")
        if not para["cn"]:
            warnings.append(f"第 {index} 段缺少中文译文。")

        vocab = []
        for item in _dict_list(para.get("vocab")):
            entry = copy.deepcopy(item)
            entry["term"] = _text(entry.get("term"))
            if not entry["term"]:
                continue
            kind = _text(entry.get("kind")).lower().replace("-", "_")
            if kind not in {"word", "phrase", "short_sentence", "pattern"}:
                kind = "phrase" if len(re.findall(r"[A-Za-z]+", entry["term"])) > 1 else "word"
            tier = _text(entry.get("tier")).lower().replace("-", "_")
            if tier not in {"must_master", "writing_upgrade", "obscure"}:
                tier = "must_master"
            entry["kind"] = kind
            entry["tier"] = tier
            entry["phonetic"] = _text(entry.get("phonetic"))
            entry["pos"] = _text(entry.get("pos"))
            entry["meaning"] = _text(entry.get("meaning"))
            entry["example_en"] = _text(entry.get("example_en"))
            entry["example_cn"] = _text(entry.get("example_cn"))
            entry["writing_alt"] = _normalize_alt(entry.get("writing_alt"))
            entry["spoken_alt"] = _normalize_alt(entry.get("spoken_alt"))
            if not entry["writing_alt"].get("expr") or not entry["spoken_alt"].get("expr"):
                warnings.append(f"第 {index} 段的“{entry['term']}”缺少一个写作或口语替换表达。")
            vocab.append(entry)
        para["vocab"] = vocab

        sentences = []
        normalized_source = re.sub(r"\s+", " ", para["en"]).strip()
        for item in _dict_list(para.get("short_sentences")):
            entry = copy.deepcopy(item)
            entry["en"] = _text(entry.get("en"))
            entry["cn"] = _text(entry.get("cn"))
            entry["function"] = _text(entry.get("function"))
            entry["note"] = _text(entry.get("note"))
            if not entry["en"]:
                continue
            if re.sub(r"\s+", " ", entry["en"]).strip() not in normalized_source:
                warnings.append(f"第 {index} 段有一个短句并非原文精确摘录，已保留供检查。")
            sentences.append(entry)
        para["short_sentences"] = sentences[:2]

        grammar = []
        for item in _dict_list(para.get("grammar")):
            entry = copy.deepcopy(item)
            entry["point"] = _text(entry.get("point") or entry.get("pattern"))
            entry["quote"] = _text(entry.get("quote"))
            entry["explanation"] = _text(entry.get("explanation"))
            if entry["point"] or entry["explanation"]:
                grammar.append(entry)
        para["grammar"] = grammar

        exercises = []
        for item in _as_list(para.get("exercises")):
            normalized = _normalize_exercise(item, index)
            if normalized:
                exercises.append(normalized)
        para["exercises"] = exercises
        para["c2e_practice"] = [
            item for item in _as_list(para.get("c2e_practice")) if isinstance(item, dict)
        ]
        normalized_paragraphs.append(para)
    data["paragraphs"] = normalized_paragraphs

    top_exercises = []
    for item in _as_list(data.get("exercises")):
        normalized = _normalize_exercise(item)
        if normalized:
            top_exercises.append(normalized)
    data["exercises"] = top_exercises

    summary = data.get("vocab_summary")
    if not isinstance(summary, dict):
        summary = {}
    summary["notes"] = _text(summary.get("notes"))
    summary["extra_items"] = _dict_list(summary.get("extra_items"))
    data["vocab_summary"] = summary

    total_exercises = len(top_exercises) + sum(
        len(para["exercises"]) + len(para["c2e_practice"]) for para in normalized_paragraphs
    )
    if total_exercises < 10:
        warnings.append(f"本次仅生成 {total_exercises} 道练习，低于建议的 10-18 道。")
    types = {
        item.get("type")
        for item in top_exercises
        + [exercise for para in normalized_paragraphs for exercise in para["exercises"]]
    }
    if len(types) < 4:
        warnings.append(f"本次使用了 {len(types)} 种练习类型，少于建议的 4 种。")
    assign_exercise_paragraphs(data)
    return data, list(dict.fromkeys(warnings))


def _estimated_paragraph_count(text: str) -> int:
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    words = len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", text))
    return max(1, min(60, len(blocks) or math.ceil(words / 120)))


def assign_exercise_paragraphs(data: dict) -> dict:
    """Map top-level exercises to the paragraph they belong to.

    The renderer displays ``P-?`` when an exercise carries no ``_paragraph``
    value. Paragraph-local exercises already receive one during normalization;
    this helper back-fills top-level exercises by matching the exercise stem
    against the paragraph text, falling back to round-robin assignment.
    """
    paragraphs = _as_list(data.get("paragraphs"))
    paragraph_texts: list[str] = []
    paragraph_indices: list[int] = []
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            continue
        raw_index = paragraph.get("index")
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            continue
        paragraph_texts.append(
            re.sub(r"\s+", " ", _text(paragraph.get("en"))).strip().casefold()
        )
        paragraph_indices.append(index)
    if not paragraph_indices:
        return data

    def best_paragraph(prompt_en: Any) -> int | None:
        prompt = re.sub(r"\s+", " ", _text(prompt_en)).strip().casefold()
        if not prompt:
            return None
        for text, index in zip(paragraph_texts, paragraph_indices):
            if prompt in text:
                return index
        prompt_words = set(re.findall(r"[a-z]+", prompt))
        if len(prompt_words) < 2:
            return None
        best: int | None = None
        best_score = 0
        for text, index in zip(paragraph_texts, paragraph_indices):
            overlap = len(prompt_words & set(re.findall(r"[a-z]+", text)))
            if overlap > best_score:
                best, best_score = index, overlap
        return best if best_score >= 2 else None

    counter = 0
    for exercise in _as_list(data.get("exercises")):
        if not isinstance(exercise, dict):
            continue
        if exercise.get("_paragraph") not in {None, "", "-"}:
            continue
        assigned = best_paragraph(
            exercise.get("prompt_en") or exercise.get("question_en")
        )
        if assigned is None:
            assigned = paragraph_indices[counter % len(paragraph_indices)]
            counter += 1
        exercise["_paragraph"] = assigned
    return data


def estimate_article_request(
    article_text: str,
    api_chain: Any,
    *,
    title_hint: str = "",
    source_hint: str = "",
    focus: str = "",
    exercise_count: int | None = None,
    analysis_depth: str = "standard",
    learner_description: str = "",
    fallback_limit: int = 2,
    max_attempts: int = 3,
) -> dict:
    """Estimate input/output token ranges and worst-case chain cost."""
    text = (article_text or "").strip()
    if len(text) < 120:
        raise ModelError("文章内容太短，至少需要一段完整的英文段落。", 400, kind="config")
    if len(text) > 120_000:
        raise ModelError("文章超过 120,000 个字符。请先分成两篇。", 413, kind="config")
    chain = normalize_model_chain(
        api_chain,
        fallback_limit=fallback_limit,
        max_attempts=max_attempts,
    )
    depth = normalize_analysis_depth(analysis_depth)
    exercise_count = normalize_exercise_count(
        exercise_count,
        depth=depth,
        article_text=text,
    )
    prompt = build_user_prompt(
        text,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        exercise_count=exercise_count,
        analysis_depth=depth,
        learner_description=learner_description,
    )
    request_text = build_system_prompt(depth) + "\n" + prompt
    input_tokens = _estimate_tokens(request_text)
    paragraphs = _estimated_paragraph_count(text)
    output_min = min(
        384_000,
        max(2_500, paragraphs * 420 + exercise_count * 130 + 2_000),
    )
    output_max = min(
        384_000,
        max(output_min, paragraphs * 900 + exercise_count * 310 + 6_500),
    )
    models = []
    currencies: dict[str, dict] = {}
    total_output_min = 0
    total_output_max = 0
    total_calls_max = 0
    for config in chain:
        one_retry = 1 if config.get("auto_repair_json", True) else 0
        calls_max = 1 + one_retry + 2
        model_output_min = min(config["model_max_tokens"], output_min)
        model_output_max = min(config["model_max_tokens"], output_max)
        usage_min = {
            "input_tokens": input_tokens,
            "output_tokens": model_output_min,
        }
        usage_max = {
            "input_tokens": input_tokens * calls_max,
            "output_tokens": min(
                config["model_max_tokens"],
                max(config["max_tokens"], model_output_max),
            )
            * calls_max,
        }
        cost_min = usage_cost(usage_min, config)
        cost_max = usage_cost(usage_max, config)
        currency = config["currency"]
        bucket = currencies.setdefault(
            currency,
            {"minimum": 0.0, "maximum": 0.0, "calls_maximum": 0},
        )
        bucket["minimum"] += cost_min
        bucket["maximum"] += cost_max
        bucket["calls_maximum"] += calls_max
        total_output_min += model_output_min
        total_output_max += model_output_max
        total_calls_max += calls_max
        models.append(
            {
                **public_api_config(config),
                "estimated_input_tokens": input_tokens,
                "estimated_output_tokens_min": model_output_min,
                "estimated_output_tokens_max": model_output_max,
                "estimated_cost_min": cost_min,
                "estimated_cost_max": cost_max,
                "estimated_calls_max": calls_max,
            }
        )
    for bucket in currencies.values():
        bucket["minimum"] = round(bucket["minimum"], 8)
        bucket["maximum"] = round(bucket["maximum"], 8)
    paragraph_count = _estimated_paragraph_count(text)
    return {
        "word_count": len(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", text)),
        "character_count": len(text),
        "estimated_paragraphs": paragraph_count,
        "exercise_count": exercise_count,
        "analysis_depth": depth,
        "estimated_input_tokens": input_tokens,
        "estimated_output_tokens_min": total_output_min,
        "estimated_output_tokens_max": total_output_max,
        "estimated_calls_max": total_calls_max,
        "currencies": currencies,
        "models": models,
        "disclaimer": "仅为基于字数、段落和练习数量的启发式估算，不代表供应商实际账单。",
    }


def _repair_target_payload(data: dict, issues: list[dict]) -> dict:
    grouped = issues_by_paragraph(issues)
    paragraphs = []
    for paragraph_index, paragraph_issues in grouped.items():
        if paragraph_index is None:
            continue
        zero_index = max(0, int(paragraph_index) - 1)
        paragraph_list = data.get("paragraphs") if isinstance(data.get("paragraphs"), list) else []
        if zero_index >= len(paragraph_list):
            continue
        paragraphs.append(
            {
                "array_index": zero_index,
                "paragraph_index": paragraph_index,
                "errors": paragraph_issues,
                "current": paragraph_list[zero_index],
            }
        )
    roots: dict[str, Any] = {}
    for issue in grouped.get(None, []):
        path = issue["path"]
        if path == "/meta" or path.startswith("/meta/"):
            roots["meta"] = data.get("meta")
        elif path == "/exercises" or path.startswith("/exercises/"):
            roots["exercises"] = data.get("exercises")
        elif path == "/paragraphs":
            roots["paragraphs"] = data.get("paragraphs")
    return {
        "errors": issues,
        "targets": {
            "paragraphs": paragraphs,
            "top_level": roots,
        },
    }


def _run_local_field_repairs(
    config: dict,
    data: dict,
    issues: list[dict],
    usage: dict,
    *,
    max_repairs: int = 2,
) -> tuple[dict, list[dict], list[dict], list[str], int]:
    records: list[dict] = []
    raw_responses: list[str] = []
    calls = 0
    current = data
    remaining = issues
    for repair_number in range(1, max_repairs + 1):
        payload = _repair_target_payload(current, remaining)
        messages = [
            {
                "role": "system",
                "content": (
                    "You repair only invalid fields in an existing study JSON. "
                    "Return one JSON object with a non-empty `patches` array using RFC 6902 "
                    "operations (add, replace, remove, test). Patch only the exact error paths. "
                    "Never change paragraphs[].en. Never change any valid paragraphs[].cn. "
                    "Do not return the full study object or Markdown fences."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Repair the following path-level errors. The current values are read-only "
                    "except for the reported error paths.\n\n"
                    + json.dumps(payload, ensure_ascii=False)
                ),
            },
        ]
        result = _coerce_call_result(
            call_model(
                config,
                messages,
                max_tokens=min(config["model_max_tokens"], max(4_000, len(remaining) * 900)),
                json_mode=True,
            ),
            messages,
        )
        calls += int(result["calls"])
        _merge_usage(usage, result["usage"])
        raw = result["text"]
        raw_responses.append(raw)
        record = {
            "number": repair_number,
            "model": config["model"],
            "usage": copy.deepcopy(result["usage"]),
            "calls": result["calls"],
        }
        try:
            patch_object = extract_json_object(raw)
            operations = patch_object.get("patches")
            if not isinstance(operations, list):
                operations = patch_object if isinstance(patch_object, list) else []
            scope_errors = validate_patch_scope(operations, remaining, current)
            if scope_errors:
                raise ValueError("；".join(scope_errors))
            patched = apply_json_patch(current, operations)
            after_issues = validate_study_fields(patched)
            before_paths = set(issue_paths(remaining))
            after_paths = set(issue_paths(after_issues))
            introduced = sorted(after_paths - before_paths)
            if introduced:
                raise ValueError("Patch 引入了新的字段错误：" + "；".join(introduced[:6]))
            if after_paths and len(after_paths) >= len(before_paths):
                raise ValueError("Patch 没有修复任何已报告字段")
            changes = diff_json(current, patched)
            record.update(
                {
                    "status": "accepted",
                    "fields": sorted(before_paths - after_paths),
                    "patches": operations,
                    "diff": changes,
                }
            )
            current = patched
            remaining = after_issues
            records.append(record)
            if not remaining:
                break
        except (ModelError, ValueError, KeyError, IndexError, TypeError) as exc:
            record.update(
                {
                    "status": "rejected",
                    "fields": [],
                    "patches": [],
                    "diff": [],
                    "error": str(exc),
                    "raw_response": raw[:30000],
                }
            )
            records.append(record)
    if remaining:
        raise ModelError(
            "局部 JSON 修复未能在 2 次内解决全部字段错误。",
            422,
            "\n\n".join(
                (
                    "仍未修复："
                    + "；".join(issue["message"] for issue in remaining[:20])
                    + "\n\n修复记录\n"
                    + json.dumps(records, ensure_ascii=False, indent=2)[:50000]
                )
                for _ in [0]
            ),
            kind="validation",
            usage=copy.deepcopy(usage),
            calls=calls,
            raw_response="\n\n".join(raw_responses),
        )
    return current, records, remaining, raw_responses, calls


OUTPUT_LIMIT_ESCALATION_FLOOR = 32_000


def _output_limit_retry_target(config: dict) -> int:
    """Return the escalated output budget for one output_limit retry.

    The escalation follows ``min(model_max_tokens, max(max_tokens * 2, 32000))``.
    A returned value of ``0`` means the configured output limit already equals
    the model ceiling, so a larger request is impossible.
    """
    current = int(config.get("max_tokens") or 0)
    model_max = int(config.get("model_max_tokens") or 0)
    escalated = min(model_max, max(current * 2, OUTPUT_LIMIT_ESCALATION_FLOOR))
    return escalated if escalated > current else 0


def _output_limit_message(current_limit: int) -> str:
    return (
        "模型输出达到长度上限，精读 JSON 被截断。请在 设置 → 模型中心 → "
        f"大模型上下文与输出 中提高“单次最大输出 tokens”（当前 {current_limit}），"
        "或缩短文章。"
    )


def _analyze_with_model(
    config: dict,
    messages: list[dict],
) -> tuple[dict, list[str], dict]:
    usage = empty_usage(reported=False)
    usage["usage_reported"] = True
    calls = 0
    raw_responses: list[str] = []
    repair_records: list[dict] = []
    whole_retry_used = 0
    output_limit_retry: dict[str, int] | None = None
    try:
        try:
            result = _coerce_call_result(call_model(config, messages, json_mode=True), messages)
        except ModelError as exc:
            if exc.kind != "output_limit":
                raise
            calls += int(exc.calls or 0)
            if isinstance(exc.usage, dict) and exc.usage:
                _merge_usage(usage, exc.usage)
            if exc.raw_response:
                raw_responses.append(exc.raw_response)
            current_limit = int(config["max_tokens"])
            escalated = _output_limit_retry_target(config)
            if not escalated:
                raise ModelError(
                    _output_limit_message(current_limit),
                    422,
                    exc.details,
                    kind="output_limit",
                    usage=copy.deepcopy(usage),
                    calls=max(calls, int(exc.calls or 0)),
                    raw_response="\n\n".join(raw_responses) or exc.raw_response,
                ) from exc
            # Raise the effective budget once; a truncated study JSON usually
            # needs a much larger output window rather than a different model.
            config["max_tokens"] = escalated
            try:
                result = _coerce_call_result(
                    call_model(config, messages, max_tokens=escalated, json_mode=True),
                    messages,
                )
            except ModelError as retry_exc:
                calls += int(retry_exc.calls or 0)
                if isinstance(retry_exc.usage, dict) and retry_exc.usage:
                    _merge_usage(usage, retry_exc.usage)
                if retry_exc.kind != "output_limit":
                    raise
                raise ModelError(
                    _output_limit_message(escalated),
                    422,
                    retry_exc.details or exc.details,
                    kind="output_limit",
                    usage=copy.deepcopy(usage),
                    calls=max(calls, int(retry_exc.calls or 0)),
                    raw_response="\n\n".join(raw_responses) or retry_exc.raw_response,
                ) from retry_exc
            output_limit_retry = {"from": current_limit, "to": escalated}
        calls += int(result["calls"])
        _merge_usage(usage, result["usage"])
        raw_text = result["text"]
        raw_responses.append(raw_text)
        try:
            parsed = extract_json_object(raw_text)
        except ModelError as first_error:
            if not config["auto_repair_json"]:
                raise ModelError(
                    str(first_error),
                    first_error.status,
                    _response_diagnostic(raw_text),
                    kind=first_error.kind,
                    raw_response=raw_text,
                ) from first_error
            whole_retry_used = 1
            repair_messages = messages + [
                {"role": "assistant", "content": raw_text[:30000]},
                {
                    "role": "user",
                    "content": (
                        "Your previous response could not be parsed as the required study JSON. "
                        "Redo the complete task and return ONLY one valid JSON object. "
                        "Do not include reasoning, explanations, Markdown fences, comments, or trailing text. "
                        "Keep annotations concise enough to finish the JSON within the token limit."
                    ),
                },
            ]
            retry_limit = min(
                config["model_max_tokens"],
                MAX_OUTPUT_TOKENS,
                max(config["max_tokens"], int(config["max_tokens"] * 1.5)),
            )
            retry_result = _coerce_call_result(
                call_model(
                    config,
                    repair_messages,
                    max_tokens=retry_limit,
                    json_mode=True,
                ),
                repair_messages,
            )
            calls += int(retry_result["calls"])
            _merge_usage(usage, retry_result["usage"])
            retry_text = retry_result["text"]
            raw_responses.append(retry_text)
            try:
                parsed = extract_json_object(retry_text)
            except ModelError as retry_error:
                diagnostics = (
                    _response_diagnostic(raw_text, "首次模型返回")
                    + "\n\n"
                    + _response_diagnostic(retry_text, "整篇重试返回")
                )
                raise ModelError(
                    f"{first_error} 整篇重试后仍未得到有效 JSON：{retry_error}",
                    422,
                    diagnostics,
                    kind="json",
                    raw_response="\n\n".join(raw_responses),
                ) from retry_error

        issues = validate_study_fields(parsed)
        if issues:
            non_repairable = [issue for issue in issues if not issue.get("repairable", True)]
            if non_repairable:
                raise ModelError(
                    "精读 JSON 含无法局部安全修复的字段："
                    + "；".join(issue["message"] for issue in non_repairable[:8]),
                    422,
                    json.dumps(
                        {"issues": non_repairable, "raw_responses": raw_responses},
                        ensure_ascii=False,
                    )[:60000],
                    kind="validation",
                    raw_response="\n\n".join(raw_responses),
                )
            parsed, repair_records, _remaining, repair_raw, repair_calls = _run_local_field_repairs(
                config,
                parsed,
                issues,
                usage,
            )
            calls += repair_calls
            raw_responses.extend(repair_raw)
        data, warnings = normalize_study(parsed)
        if whole_retry_used:
            warnings.insert(0, "首次模型返回不是有效精读 JSON，系统已整篇重试成功。")
        repaired_fields = list(
            dict.fromkeys(
                path
                for repair in repair_records
                if repair.get("status") == "accepted"
                for path in repair.get("fields", [])
            )
        )
        if repaired_fields:
            warnings.insert(0, f"系统通过局部 JSON Patch 修复了 {len(repaired_fields)} 个字段。")
        if output_limit_retry:
            warnings.insert(
                0,
                f"单次最大输出 tokens 不足（{output_limit_retry['from']}），"
                f"系统已自动提升到 {output_limit_retry['to']} 后重试成功；"
                "可在 设置 → 模型中心 → 大模型上下文与输出 中调高该项。",
            )
        usage["total_tokens"] = max(
            int(usage.get("total_tokens", 0)),
            int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0)),
        )
        cost = usage_cost(usage, config)
        meta = {
            "model": config["model"],
            "api_mode": config["api_mode"],
            "max_tokens": config["max_tokens"],
            "usage": copy.deepcopy(usage),
            "calls": calls,
            "estimated_cost": cost,
            "currency": config["currency"],
            "repairs": [
                {
                    key: value
                    for key, value in repair.items()
                    if key != "raw_response"
                }
                for repair in repair_records
            ],
            "repaired_fields": repaired_fields,
            "repair_diffs": [
                change
                for repair in repair_records
                if repair.get("status") == "accepted"
                for change in repair.get("diff", [])
            ],
            "review_repairs": bool(config.get("review_repairs")) and bool(repair_records),
            "raw_responses": raw_responses,
            "whole_retry_count": whole_retry_used,
            "local_repair_count": len(repair_records),
        }
        return data, warnings, meta
    except ModelError as exc:
        exc.calls = max(exc.calls, calls)
        exc.usage = copy.deepcopy(usage) if usage.get("total_tokens") else exc.usage
        if not exc.raw_response and raw_responses:
            exc.raw_response = "\n\n".join(raw_responses)
        raise


def _attempt_diagnostics(attempts: list[dict], final_error: ModelError) -> str:
    sections = []
    for attempt in attempts:
        lines = [
            f"模型尝试 {attempt['attempt']}：{attempt.get('model_name') or attempt.get('model')}",
            f"错误类型：{attempt.get('error_type', '')}",
            attempt.get("error", ""),
        ]
        raw = attempt.get("raw_response") or attempt.get("details") or ""
        if raw:
            lines.append(raw[:60000])
        sections.append("\n".join(line for line in lines if line))
    if final_error.details and final_error.details not in "\n".join(sections):
        sections.append(f"最终错误\n{final_error.details}")
    return "\n\n".join(sections)


def _aggregate_usage(attempts: list[dict]) -> dict:
    total = empty_usage(reported=False)
    total["usage_reported"] = True
    for attempt in attempts:
        usage = attempt.get("usage") if isinstance(attempt.get("usage"), dict) else {}
        _merge_usage(total, usage)
    total["total_tokens"] = max(
        int(total.get("total_tokens", 0)),
        int(total.get("input_tokens", 0)) + int(total.get("output_tokens", 0)),
    )
    return total


def analyze_article(
    article_text: str,
    api_config: Any,
    *,
    title_hint: str = "",
    source_hint: str = "",
    focus: str = "",
    exercise_count: int | None = None,
    analysis_depth: str = "standard",
    learner_description: str = "",
    fallback_limit: int = 2,
    max_attempts: int = 3,
) -> tuple[dict, list[str], dict]:
    text = (article_text or "").strip()
    if len(text) < 120:
        raise ModelError("文章内容太短，至少需要一段完整的英文段落。", 400, kind="config")
    if len(text) > 120_000:
        raise ModelError(
            "文章超过 120,000 个字符。请先分成两篇，或删去与正文无关的内容。",
            413,
            kind="config",
        )
    chain = normalize_model_chain(
        api_config,
        fallback_limit=fallback_limit,
        max_attempts=max_attempts,
    )
    depth = normalize_analysis_depth(analysis_depth)
    exercise_count = normalize_exercise_count(
        exercise_count,
        depth=depth,
        article_text=text,
    )
    user_prompt = build_user_prompt(
        text,
        title_hint=title_hint,
        source_hint=source_hint,
        focus=focus,
        exercise_count=exercise_count,
        analysis_depth=depth,
        learner_description=learner_description,
    )
    messages = [
        {"role": "system", "content": build_system_prompt(depth)},
        {"role": "user", "content": user_prompt},
    ]
    public_chain = [public_api_config(config) for config in chain]
    attempts: list[dict] = []
    for index, config in enumerate(chain):
        started = time.monotonic()
        try:
            data, warnings, meta = _analyze_with_model(config, messages)
            duration_ms = int((time.monotonic() - started) * 1000)
            attempts.append(
                {
                    "attempt": index + 1,
                    "model_id": config["model_id"],
                    "model_name": config.get("name") or config["model"],
                    "model": config["model"],
                    "fallback_priority": config["fallback_priority"],
                    "success": True,
                    "error_type": "",
                    "error": "",
                    "duration_ms": duration_ms,
                    "calls": meta["calls"],
                    "usage": meta["usage"],
                    "estimated_cost": meta["estimated_cost"],
                    "currency": meta["currency"],
                }
            )
            if index > 0:
                failed_names = "、".join(
                    attempt.get("model_name") or attempt.get("model", "")
                    for attempt in attempts[:-1]
                )
                warnings.insert(
                    0,
                    f"主模型链中的 {failed_names} 失败，已自动切换到 {config.get('name') or config['model']} 完成解析。",
                )
            aggregate_usage = _aggregate_usage(attempts)
            cost_by_currency: dict[str, float] = {}
            for attempt in attempts:
                attempt_currency = str(attempt.get("currency") or "USD")
                cost_by_currency[attempt_currency] = round(
                    cost_by_currency.get(attempt_currency, 0.0)
                    + float(attempt.get("estimated_cost") or 0),
                    8,
                )
            public_meta = {
                **meta,
                "usage": aggregate_usage,
                "calls": sum(int(item.get("calls", 0)) for item in attempts),
                "estimated_cost": round(sum(cost_by_currency.values()), 8),
                "cost_by_currency": cost_by_currency,
                "model_chain": public_chain,
                "model_attempts": attempts,
                "attempt_count": len(attempts),
            }
            return data, warnings, public_meta
        except ModelError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            attempt = {
                "attempt": index + 1,
                "model_id": config["model_id"],
                "model_name": config.get("name") or config["model"],
                "model": config["model"],
                "fallback_priority": config["fallback_priority"],
                "success": False,
                "error_type": exc.kind,
                "error": str(exc),
                "duration_ms": duration_ms,
                "calls": exc.calls,
                "usage": exc.usage,
                "estimated_cost": usage_cost(exc.usage, config),
                "currency": config["currency"],
                "details": exc.details,
                "raw_response": exc.raw_response,
            }
            attempts.append(attempt)
            can_fallback = (
                index + 1 < len(chain)
                and config.get("allow_fallback", True) is not False
                and exc.fallback_allowed
            )
            if can_fallback:
                continue
            aggregate_usage = _aggregate_usage(attempts)
            total_cost = round(sum(float(item.get("estimated_cost") or 0) for item in attempts), 8)
            message = str(exc)
            if exc.kind == "auth":
                message = f"模型认证失败，已停止自动降级以避免继续产生费用。{message}"
            elif index + 1 >= len(chain) and len(attempts) > 1:
                message = f"完整模型链均失败。最后一次错误：{message}"
            elif not exc.fallback_allowed:
                message = f"错误类型 {exc.kind} 不允许自动降级。{message}"
            raise ModelError(
                message,
                exc.status,
                _attempt_diagnostics(attempts, exc),
                kind=exc.kind,
                usage=aggregate_usage,
                calls=sum(int(item.get("calls", 0)) for item in attempts),
                model_attempts=attempts,
            ) from exc
    raise ModelError("模型链没有可执行的模型。", 400, kind="config")


JUDGE_SYSTEM_PROMPT = r"""
You are an experienced English writing examiner grading one free-response
answer from a Chinese learner of English. Grade strictly but fairly against
the rubric of the question. Return exactly one raw JSON object with this
shape:

{
  "score": 0.0,
  "feedback": "short Chinese feedback with the key reasons",
  "correct": false
}

`score` is a float from 0.0 to 1.0 where 1.0 is a fully correct, idiomatic
response. `correct` is true when score >= 0.6. Ignore minor spelling slips.
Focus on task completion, meaning, vocabulary choice, and grammar.
""".strip()


def judge_free_answer(
    question: dict,
    answer_text: str,
    api_config: Any,
    *,
    fallback_limit: int = 0,
) -> dict:
    """Grade one open-ended answer with a user-configured model.

    Returns ``{"score": float, "feedback": str, "correct": bool}``. Raises
    :class:`ModelError` when grading fails; callers treat a failure as "do not
    score this answer" without blocking the practice.
    """
    chain = normalize_model_chain(
        api_config,
        fallback_limit=fallback_limit,
        max_attempts=1,
    )
    config = chain[0]
    question_type = _text(question.get("type") or "writing")
    prompt_cn = _text(question.get("prompt_cn") or "")
    prompt_en = _text(question.get("prompt_en") or "")
    reference = _text(question.get("answer_en") or question.get("answer") or "")
    rubric = _text(question.get("rubric") or "")
    user_message = (
        f"Question type: {question_type}\n"
        f"Task (Chinese): {prompt_cn}\n"
        f"Task (English): {prompt_en}\n"
        + (f"Rubric: {rubric}\n" if rubric else "")
        + (f"Reference response: {reference}\n" if reference else "")
        + f"\nLearner answer:\n{answer_text.strip()}\n\n"
        "Return only the JSON object."
    )
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]
    result = _coerce_call_result(call_model(config, messages, json_mode=True), messages)
    try:
        parsed = extract_json_object(result["text"])
    except ModelError as exc:
        raise ModelError(
            f"判分模型未返回有效 JSON：{exc}",
            422,
            _response_diagnostic(result["text"]),
            kind="json",
            raw_response=result["text"],
        ) from exc
    score = max(0.0, min(1.0, float(parsed.get("score") or 0.0)))
    feedback = _text(parsed.get("feedback") or "")
    correct = bool(parsed.get("correct")) or score >= 0.6
    return {
        "score": round(score, 4),
        "feedback": feedback,
        "correct": correct,
        "usage": result.get("usage", empty_usage(reported=False)),
        "calls": int(result.get("calls") or 1),
    }


def _response_diagnostic(text: str, label: str = "模型原始返回") -> str:
    value = str(text or "").strip()
    if len(value) > 60000:
        value = value[:60000] + "\n\n[响应过长，后续内容已截断]"
    return f"{label}\n{value or '[空响应]'}"
