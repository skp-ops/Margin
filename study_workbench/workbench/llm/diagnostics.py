"""Model-call diagnostics and output-limit negotiation."""

from __future__ import annotations

from typing import Any

from workbench.llm.errors import ModelError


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



def _response_diagnostic(text: str, label: str = "模型原始返回") -> str:
    value = str(text or "").strip()
    if len(value) > 60000:
        value = value[:60000] + "\n\n[响应过长，后续内容已截断]"
    return f"{label}\n{value or '[空响应]'}"

