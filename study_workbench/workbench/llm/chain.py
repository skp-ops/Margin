"""Model-chain and API-config normalization."""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path
from typing import Any

from workbench.core.common import strict_text_value as _text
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
from workbench.llm.units import _integer, _number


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




