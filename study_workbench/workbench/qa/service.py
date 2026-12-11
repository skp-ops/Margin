"""Article-grounded question answering with citations, cost estimates, and cache."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from workbench.core.common import list_value as _as_list
from workbench.core.common import text_value as _text, utc_now as _now
from workbench.llm.client import (
    ModelError,
    call_model,
    extract_json_object,
    normalize_model_chain,
    public_api_config,
    usage_cost,
)
from workbench.core.persistence import atomic_write_json, recover_json_file
from workbench.qa.memory import (
    QA_RECENT_TURNS,
    QA_SUMMARY_MIN_TURNS,
    QA_SUMMARY_OUTPUT_TOKENS,
    QA_SUMMARY_MAX_CHARS,
    build_summary_messages,
    estimate_tokens,
    memory_for_thread,
    pending_turns_for_compression,
    select_recent,
    updated_memory,
)


QA_SYSTEM_PROMPT = """
You are an article-grounded reading tutor for a Chinese learner.
Answer only from the context paragraphs supplied in the user message.
Never present outside knowledge as if it appeared in the article.
When outside background is necessary, begin that part with [外部背景] and set
external_context_needed to true. Every article-based claim must cite one or more
paragraph numbers from the supplied context. If the evidence is insufficient,
say so clearly instead of guessing.
If "selected_passage" is present, answer specifically about that exact selected
English or Chinese passage. Use the surrounding paragraph and adjacent paragraphs
only to explain its function in context. Do not silently broaden the question to
the whole article.
If the user message contains "conversation_memory", its "summary" is a compressed
record of earlier turns of this conversation: treat it as established context and
do not ask the learner to repeat information that is already in it.

Return one raw JSON object with exactly this shape:
{
  "answer": "Chinese answer with [P2] citations where relevant",
  "evidence_paragraphs": [2, 3],
  "confidence": "low|medium|high",
  "external_context_needed": false
}
Do not return Markdown fences or any surrounding text.
""".strip()

ALLOWED_CONFIDENCE = {"low", "medium", "high"}
MAX_QUESTION_LENGTH = 4_000
MAX_ANSWER_LENGTH = 20_000
QA_OUTPUT_TOKENS = 1_200


class QAServiceError(RuntimeError):
    def __init__(
        self,
        message: str,
        status: int = 400,
        *,
        kind: str = "qa",
        details: Any = "",
    ):
        super().__init__(message)
        self.status = status
        self.kind = kind
        self.details = details


def _question(value: Any) -> str:
    text = " ".join(_text(value).split())
    if not text:
        raise QAServiceError("请输入要问这一段的问题。", 422)
    if len(text) > MAX_QUESTION_LENGTH:
        raise QAServiceError("问题过长，请控制在 4000 个字符以内。", 422)
    return text


def _canonical_hash(article: dict, article_hash: str = "") -> str:
    value = _text(article_hash)
    if value:
        return value
    encoded = json.dumps(
        article,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


from workbench.core.usage import merge_usage as _merge_usage


class QAService:
    def __init__(
        self,
        data_root: Path,
        *,
        usage_ledger: Any = None,
        model_caller: Callable[..., Any] = call_model,
        anchor_resolver=None,
    ):
        self.data_root = Path(data_root)
        self.path = self.data_root / "learning" / "qa_cache.json"
        self.usage_ledger = usage_ledger
        self.model_caller = model_caller
        self.anchor_resolver = anchor_resolver
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {
            "version": 1,
            "entries": {},
            "threads": {},
        }
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            {"version": 1, "entries": {}, "threads": {}},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("entries"), dict)
            and isinstance(value.get("threads"), dict),
        )
        self._data = {
            "version": 1,
            "entries": {
                str(key): value
                for key, value in (stored.get("entries") or {}).items()
                if isinstance(value, dict)
            },
            "threads": {
                str(key): value
                for key, value in (stored.get("threads") or {}).items()
                if isinstance(value, dict)
            },
        }

    def _persist(self) -> None:
        atomic_write_json(self.path, self._data)

    @staticmethod
    def _chain(chain: Any) -> list[dict]:
        try:
            return normalize_model_chain(
                chain,
                fallback_limit=max(0, len(chain) - 1 if isinstance(chain, list) else 2),
                max_attempts=max(1, len(chain) if isinstance(chain, list) else 3),
            )
        except ModelError as exc:
            raise QAServiceError(str(exc), exc.status, kind="config") from exc

    @staticmethod
    def _paragraphs(article: dict) -> list[dict]:
        return [
            row
            for row in _as_list(article.get("paragraphs"))
            if isinstance(row, dict)
        ]

    def _context(
        self,
        article: dict,
        paragraph_index: Any,
    ) -> tuple[int, list[dict], list[int]]:
        paragraphs = self._paragraphs(article)
        try:
            index = int(paragraph_index)
        except (TypeError, ValueError) as exc:
            raise QAServiceError("paragraph_index 必须是整数。", 422) from exc
        if index < 0 or index >= len(paragraphs):
            raise QAServiceError("文章中没有这个段落。", 404)
        positions = [value for value in (index - 1, index, index + 1) if 0 <= value < len(paragraphs)]
        context = []
        for position in positions:
            paragraph = paragraphs[position]
            number = int(paragraph.get("index") or position + 1)
            context.append(
                {
                    "paragraph_number": number,
                    "topic": _text(paragraph.get("topic")),
                    "en": _text(paragraph.get("en")),
                    "cn": _text(paragraph.get("cn")),
                    "is_current": position == index,
                }
            )
        return index, context, [row["paragraph_number"] for row in context]

    def _resolve_selection(
        self,
        article: dict,
        paragraph_index: int,
        selection: Any,
    ) -> dict | None:
        if not isinstance(selection, dict):
            return None
        quote = " ".join(_text(selection.get("quote")).split())
        if not quote:
            return None
        if len(quote) > 4_000:
            raise QAServiceError("选中的原文过长，请缩小选区。", 422)
        text_kind = _text(selection.get("text_kind")) or "en"
        if text_kind not in {"en", "cn"}:
            raise QAServiceError("选区文本类型无效。", 422)
        paragraph = self._paragraphs(article)[paragraph_index]
        text = _text(paragraph.get(text_kind))
        anchor_resolver = self.anchor_resolver
        if anchor_resolver is None:
            from workbench.notes.annotations import resolve_anchor as anchor_resolver
        resolved = anchor_resolver(
            text,
            quote,
            selection.get("start_offset"),
            selection.get("end_offset"),
        )
        if not resolved:
            raise QAServiceError(
                "选中的原文已发生变化，请重新选择后再提问。",
                409,
                kind="selection",
            )
        start, end, _status = resolved
        return {
            "quote": quote,
            "text_kind": text_kind,
            "start_offset": start,
            "end_offset": end,
            "paragraph_number": int(
                paragraph.get("index") or paragraph_index + 1
            ),
        }

    @staticmethod
    def _same_selection(left: Any, right: Any) -> bool:
        if not isinstance(left, dict) or not isinstance(right, dict):
            return left is right
        return all(
            left.get(field) == right.get(field)
            for field in (
                "quote",
                "text_kind",
                "start_offset",
                "end_offset",
                "paragraph_number",
            )
        )

    def _selection_for_request(
        self,
        article: dict,
        paragraph_index: int,
        selection: Any,
        thread: dict | None,
    ) -> tuple[dict | None, str]:
        provided = self._resolve_selection(
            article,
            paragraph_index,
            selection,
        )
        # Threads persist the resolved passage under "selected_passage" (the
        # public shape the drawer and conversation page read); accept the old
        # "selection" key as a fallback so stored threads keep working.
        stored = None
        if isinstance(thread, dict):
            candidate = thread.get("selected_passage")
            if not isinstance(candidate, dict):
                candidate = thread.get("selection")
            if isinstance(candidate, dict):
                stored = candidate
        if stored and provided and not self._same_selection(stored, provided):
            raise QAServiceError("追问必须继续围绕第一次选中的原文。", 409)
        chosen = provided or stored
        if thread and not self._same_selection(stored, chosen):
            raise QAServiceError("追问的选区与当前问答会话不一致。", 409)
        return chosen, "selected_passage" if chosen else "whole_paragraph"

    def _thread(self, thread_id: Any) -> dict | None:
        key = _text(thread_id)
        if not key:
            return None
        thread = self._data["threads"].get(key)
        return thread if isinstance(thread, dict) else None

    def _validate_thread(
        self,
        thread_id: Any,
        article_uid: str,
        article_hash: str,
        paragraph_index: int,
    ) -> dict | None:
        thread = self._thread(thread_id)
        if not thread:
            if _text(thread_id):
                raise QAServiceError("问答会话不存在或已经过期。", 404)
            return None
        if (
            _text(thread.get("article_uid")) != article_uid
            or int(thread.get("paragraph_index") or 0) != paragraph_index
        ):
            raise QAServiceError("追问必须来自同一篇文章的同一段落。", 409)
        if _text(thread.get("article_hash")) != article_hash:
            raise QAServiceError("文章内容已经变化，请重新开始问答。", 409)
        return thread

    @staticmethod
    def _previous_turn(thread: dict | None) -> dict:
        if not thread:
            return {}
        turn_ids = _as_list(thread.get("turns"))
        return {"turn_id": _text(turn_ids[-1])} if turn_ids else {}

    def _previous_entry(self, thread: dict | None) -> dict | None:
        if not thread:
            return None
        turn_ids = _as_list(thread.get("turns"))
        if not turn_ids:
            return None
        return self._entry_for_turn(turn_ids[-1])

    def _entry_for_turn(self, turn_id: Any) -> dict | None:
        turn_id = _text(turn_id)
        if not turn_id:
            return None
        direct = self._data["entries"].get(turn_id)
        if isinstance(direct, dict):
            return direct
        return next(
            (
                entry
                for entry in self._data["entries"].values()
                if isinstance(entry, dict)
                and _text(entry.get("turn_id")) == turn_id
            ),
            None,
        )

    @staticmethod
    def _cache_key(
        article_hash: str,
        model_id: str,
        question: str,
        parent_key: str = "",
        selection: dict | None = None,
        memory_version: int = 0,
    ) -> str:
        material = "\n".join(
            [
                article_hash,
                model_id,
                question.casefold(),
                parent_key,
                str(max(0, int(memory_version or 0))),
                json.dumps(
                    selection or {},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            ]
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def _messages(
        self,
        article: dict,
        paragraph_index: int,
        question: str,
        selection: dict | None = None,
        previous_turns: list[dict] | None = None,
        conversation_memory: str = "",
    ) -> tuple[list[dict], list[dict]]:
        _index, context, allowed_numbers = self._context(article, paragraph_index)
        meta = article.get("meta") if isinstance(article.get("meta"), dict) else {}
        payload = {
            "article": {
                "title_en": _text(meta.get("title_en")),
                "title_cn": _text(meta.get("title_cn")),
                "source": _text(meta.get("source")),
            },
            "question": question,
            "scope": "selected_passage" if selection else "whole_paragraph",
            "selected_passage": selection,
            "context_paragraphs": context,
            "allowed_paragraph_numbers": allowed_numbers,
            "previous_turns": [
                {
                    "question": _text(row.get("question")),
                    "answer": _text(row.get("answer")),
                    "scope": _text(row.get("scope")),
                    "selected_passage": row.get("selected_passage"),
                    "evidence_paragraphs": _as_list(
                        row.get("evidence_paragraphs")
                    ),
                }
                for row in _as_list(previous_turns)
                if isinstance(row, dict)
            ],
            "conversation_memory": (
                {"summary": conversation_memory} if conversation_memory else None
            ),
        }
        return (
            [
                {"role": "system", "content": QA_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(payload, ensure_ascii=False),
                },
            ],
            context,
        )

    @staticmethod
    def _estimate_tokens(messages: list[dict]) -> int:
        text = "\n".join(_text(message.get("content")) for message in messages)
        return estimate_tokens(text)

    def estimate(
        self,
        article_uid: str,
        article_hash: str,
        article: dict,
        paragraph_index: Any,
        question: Any,
        chain: Any,
        *,
        thread_id: str = "",
        selection: dict | None = None,
    ) -> dict:
        chain = self._chain(chain)
        article_uid = _text(article_uid)
        article_hash = _canonical_hash(article, article_hash)
        question = _question(question)
        index, _context, _allowed = self._context(article, paragraph_index)
        with self._lock:
            thread = self._validate_thread(
                thread_id,
                article_uid,
                article_hash,
                index,
            )
            selected, scope = self._selection_for_request(
                article,
                index,
                selection,
                thread,
            )
            parent = self._previous_entry(thread)
            model_id = _text(chain[0].get("model_id") or chain[0].get("model"))
            memory = memory_for_thread(thread)
            turns = self._resolve_turns(thread) if thread else []
            window, _window_warnings = select_recent(turns)
            pending = pending_turns_for_compression(turns, memory, window)
            compress_needed = len(pending) >= QA_SUMMARY_MIN_TURNS
            cache_key = self._cache_key(
                article_hash,
                model_id,
                question,
                _text(parent.get("cache_key")) if parent else "",
                selected,
                memory["version"],
            )
            cached = self._data["entries"].get(cache_key)
            messages, _ = self._messages(
                article,
                index,
                question,
                selected,
                window,
                memory["summary"],
            )
        input_tokens = self._estimate_tokens(messages)
        output_tokens = max(
            1,
            min(
                QA_OUTPUT_TOKENS,
                min(int(config.get("model_max_tokens") or 8_000) for config in chain),
            ),
        )
        summary_tokens = 0
        summary_cost = 0.0
        if compress_needed:
            summary_messages = build_summary_messages(memory["summary"], pending)
            summary_input_tokens = self._estimate_tokens(summary_messages)
            summary_tokens = summary_input_tokens + QA_SUMMARY_OUTPUT_TOKENS
            summary_usage = {
                "input_tokens": summary_input_tokens,
                "output_tokens": QA_SUMMARY_OUTPUT_TOKENS,
            }
            summary_cost = usage_cost(summary_usage, chain[0])
        currencies: dict[str, dict] = {}
        models = []
        for config in chain:
            usage = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
            cost = usage_cost(usage, config)
            extra_calls = 1 if compress_needed else 0
            currency = _text(config.get("currency") or "USD").upper()
            bucket = currencies.setdefault(
                currency,
                {
                    "minimum": 0.0,
                    "maximum": 0.0,
                    "calls_maximum": 0,
                },
            )
            bucket["minimum"] = round(bucket["minimum"] + cost, 8)
            bucket["maximum"] = round(bucket["maximum"] + cost, 8)
            bucket["calls_maximum"] += 1 + extra_calls
            if compress_needed:
                bucket["maximum"] = round(bucket["maximum"] + summary_cost, 8)
            models.append(
                {
                    **public_api_config(config),
                    "estimated_input_tokens": input_tokens,
                    "estimated_output_tokens": output_tokens,
                    "estimated_cost": cost,
                    "estimated_calls_max": 1 + extra_calls,
                }
            )
        currency = _text(chain[0].get("currency") or "USD").upper()
        cache_hit = isinstance(cached, dict)
        history_compression = {
            "needed": compress_needed,
            "turns_to_compress": len(pending) if compress_needed else 0,
            "estimated_input_tokens": (
                summary_tokens - QA_SUMMARY_OUTPUT_TOKENS
                if compress_needed
                else 0
            ),
            "estimated_output_tokens": (
                QA_SUMMARY_OUTPUT_TOKENS if compress_needed else 0
            ),
            "estimated_cost": round(summary_cost, 8),
        }
        return {
            "cache_hit": cache_hit,
            "scope": scope,
            "selected_passage": selected,
            "estimated_input_tokens": input_tokens,
            "estimated_output_tokens": output_tokens,
            "estimated_cost": 0 if cache_hit else currencies[currency]["maximum"],
            "currency": currency,
            "estimated_calls_max": 0 if cache_hit else len(chain) + (
                1 if compress_needed else 0
            ),
            "history_compression": history_compression,
            "currencies": {
                key: {
                    **values,
                    **(
                        {"minimum": 0, "maximum": 0, "calls_maximum": 0}
                        if cache_hit
                        else {}
                    ),
                }
                for key, values in currencies.items()
            },
            "models": models,
            "disclaimer": (
                "已命中同一文章、问题和模型的缓存，本次不会重复调用模型。"
                if cache_hit
                else "费用为基于当前模型链的一次调用估算，不代表供应商最终账单。"
            ),
        }

    @staticmethod
    def _normalize_answer(
        payload: dict,
        allowed_numbers: list[int],
    ) -> dict:
        answer = _text(payload.get("answer"))[:MAX_ANSWER_LENGTH]
        if not answer:
            raise QAServiceError("模型没有返回可用的问答内容。", 502, kind="schema")
        evidence = []
        for value in _as_list(payload.get("evidence_paragraphs")):
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number in allowed_numbers and number not in evidence:
                evidence.append(number)
        confidence = _text(payload.get("confidence")).lower()
        if confidence not in ALLOWED_CONFIDENCE:
            confidence = "low" if not evidence else "medium"
        external = payload.get("external_context_needed") is True
        reliable = bool(evidence)
        return {
            "answer": answer,
            "evidence_paragraphs": evidence,
            "confidence": confidence,
            "external_context_needed": external,
            "reliable": reliable,
            "warning": (
                ""
                if reliable
                else "这条回答未引用原文中的有效段落，结论不可靠，请回到原文核对。"
            ),
        }

    @staticmethod
    def _coerce_call_result(result: Any, messages: list[dict]) -> dict:
        if isinstance(result, dict) and isinstance(result.get("text"), str):
            value = copy.deepcopy(result)
        else:
            value = {"text": str(result or "")}
        text = _text(value.get("text"))
        usage = value.get("usage") if isinstance(value.get("usage"), dict) else {}
        if not usage.get("total_tokens"):
            estimated_input = QAService._estimate_tokens(messages)
            estimated_output = max(1, math.ceil(len(text) / 4))
            usage = {
                "input_tokens": estimated_input,
                "output_tokens": estimated_output,
                "total_tokens": estimated_input + estimated_output,
                "estimated": True,
            }
        return {
            "text": text,
            "usage": usage,
            "calls": max(1, int(value.get("calls") or 1)),
            "raw_responses": _as_list(value.get("raw_responses")) or [text],
        }

    def answer(
        self,
        article_uid: str,
        article_hash: str,
        article: dict,
        paragraph_index: Any,
        question: Any,
        chain: Any,
        *,
        thread_id: str = "",
        selection: dict | None = None,
    ) -> dict:
        chain = self._chain(chain)
        article_uid = _text(article_uid)
        if not article_uid:
            raise QAServiceError("缺少 article_uid。", 400)
        article_hash = _canonical_hash(article, article_hash)
        question = _question(question)
        index, _context, allowed_numbers = self._context(article, paragraph_index)
        with self._lock:
            thread = self._validate_thread(
                thread_id,
                article_uid,
                article_hash,
                index,
            )
            selected, scope = self._selection_for_request(
                article,
                index,
                selection,
                thread,
            )
            previous = self._previous_entry(thread)
            model_id = _text(chain[0].get("model_id") or chain[0].get("model"))
            memory = memory_for_thread(thread)
            turns = self._resolve_turns(thread) if thread else []
            window, _window_warnings = select_recent(turns)
            pending = pending_turns_for_compression(turns, memory, window)
            memory_warning = ""
            summary_usage: dict[str, Any] = {}
            summary_calls = 0
            summary_cost = 0.0
            cache_key = self._cache_key(
                article_hash,
                model_id,
                question,
                _text(previous.get("cache_key")) if previous else "",
                selected,
                memory["version"],
            )
            cached = self._data["entries"].get(cache_key)
            if cached:
                result = copy.deepcopy(cached)
                result["cache_hit"] = True
                result["estimated_cost"] = 0
                result["currency"] = _text(chain[0].get("currency") or "USD")
                return result
            if len(pending) >= QA_SUMMARY_MIN_TURNS:
                try:
                    summary_text, summary_usage, summary_calls = (
                        self._summarize_turns(
                            chain[0], memory["summary"], pending
                        )
                    )
                    memory = updated_memory(
                        memory,
                        summary_text,
                        [
                            _text(turn.get("turn_id"))
                            for turn in pending
                            if _text(turn.get("turn_id"))
                        ],
                        model=_text(
                            chain[0].get("model_id") or chain[0].get("model")
                        ),
                        usage=summary_usage,
                        updated_at=_now(),
                    )
                    summary_cost = usage_cost(summary_usage, chain[0])
                    if thread is not None:
                        thread["memory"] = memory
                        self._persist()
                except Exception:
                    memory_warning = (
                        "历史压缩失败，较早日期的对话未纳入本次回答。"
                    )
                # The memory version changed; the cache key must follow it.
                cache_key = self._cache_key(
                    article_hash,
                    model_id,
                    question,
                    _text(previous.get("cache_key")) if previous else "",
                    selected,
                    memory["version"],
                )
                cached = self._data["entries"].get(cache_key)
                if cached:
                    result = copy.deepcopy(cached)
                    result["cache_hit"] = True
                    result["estimated_cost"] = 0
                    result["currency"] = _text(chain[0].get("currency") or "USD")
                    return result
            messages, _ = self._messages(
                article,
                index,
                question,
                selected,
                window,
                memory["summary"],
            )
            usage = {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            }
            attempts = []
            parsed = None
            successful_config = None
            total_cost = 0.0
            total_calls = 0
            last_error: Exception | None = None
            for config in chain:
                try:
                    raw_result = self.model_caller(
                        config,
                        messages,
                        max_tokens=QA_OUTPUT_TOKENS,
                        json_mode=True,
                    )
                    call_result = self._coerce_call_result(raw_result, messages)
                    parsed_answer = extract_json_object(call_result["text"])
                    normalized = self._normalize_answer(
                        parsed_answer,
                        allowed_numbers,
                    )
                    _merge_usage(usage, call_result["usage"])
                    total_calls += int(call_result["calls"] or 1)
                    total_cost += usage_cost(call_result["usage"], config)
                    attempts.append(
                        {
                            "model_id": config.get("model_id"),
                            "model": config.get("model"),
                            "success": True,
                            "error_type": "",
                        }
                    )
                    parsed = normalized
                    successful_config = config
                    break
                except ModelError as exc:
                    last_error = exc
                    _merge_usage(usage, getattr(exc, "usage", {}))
                    total_calls += int(getattr(exc, "calls", 0) or 0)
                    attempts.append(
                        {
                            "model_id": config.get("model_id"),
                            "model": config.get("model"),
                            "success": False,
                            "error_type": getattr(exc, "kind", "model"),
                        }
                    )
                    if exc.status in {401, 403} or getattr(exc, "kind", "") in {
                        "auth",
                        "config",
                        "budget",
                    }:
                        break
                except (QAServiceError, ValueError, json.JSONDecodeError) as exc:
                    last_error = exc
                    attempts.append(
                        {
                            "model_id": config.get("model_id"),
                            "model": config.get("model"),
                            "success": False,
                            "error_type": "schema",
                        }
                    )
            if parsed is None or successful_config is None:
                if isinstance(last_error, ModelError):
                    raise QAServiceError(
                        str(last_error),
                        last_error.status,
                        kind=getattr(last_error, "kind", "model"),
                        details=last_error.details,
                    ) from last_error
                raise QAServiceError(
                    str(last_error or "模型没有返回符合要求的原文问答结果。"),
                    502,
                    kind="schema",
                ) from last_error

            created_at = _now()
            turn_id = f"qa_turn_{uuid.uuid4().hex[:20]}"
            if thread is None:
                thread_id = f"qa_{uuid.uuid4().hex[:24]}"
                thread = {
                    "thread_id": thread_id,
                    "article_uid": article_uid,
                    "article_hash": article_hash,
                    "paragraph_index": index,
                    "scope": scope,
                    "selected_passage": selected,
                    "created_at": created_at,
                    "turns": [],
                }
                self._data["threads"][thread_id] = thread
            turn_index = len(_as_list(thread.get("turns")))
            _merge_usage(usage, summary_usage)
            total_calls += summary_calls
            total_cost += summary_cost
            entry = {
                "turn_id": turn_id,
                "thread_id": thread_id,
                "turn_index": turn_index,
                "cache_key": cache_key,
                "article_uid": article_uid,
                "article_hash": article_hash,
                "paragraph_index": index,
                "question": question,
                "scope": scope,
                "selected_passage": selected,
                **parsed,
                "cache_hit": False,
                "model_id": _text(
                    successful_config.get("model_id")
                    or successful_config.get("model")
                ),
                "model": _text(successful_config.get("model")),
                "model_attempts": attempts,
                "usage": usage,
                "calls": total_calls,
                "estimated_cost": round(total_cost, 8),
                "currency": _text(
                    successful_config.get("currency") or "USD"
                ).upper(),
                "conversation_memory": (
                    {
                        "summary": memory["summary"],
                        "covered_turns": memory["covered_count"],
                    }
                    if memory["summary"]
                    else None
                ),
                "memory_warning": memory_warning,
                "created_at": created_at,
            }
            self._data["entries"][cache_key] = entry
            turns = _as_list(thread.get("turns"))
            turns.append(turn_id)
            thread["turns"] = turns
            self._prune_locked()
            self._persist()
        if self.usage_ledger:
            self.usage_ledger.record(
                {
                    "id": f"qa-{turn_id}",
                    "status": "completed",
                    "title_hint": f"原文问答 · {entry['question'][:60]}",
                    "model": entry["model"],
                    "model_id": entry["model_id"],
                    "attempt_count": len(entry["model_attempts"]),
                    "calls": entry["calls"],
                    "usage": entry["usage"],
                    "estimated_cost": entry["estimated_cost"],
                    "currency": entry["currency"],
                }
            )
        return copy.deepcopy(entry)

    def _summarize_turns(
        self,
        config: dict,
        existing_summary: str,
        turns: list[dict],
    ) -> tuple[str, dict, int]:
        """Compress pending turns into a short memory via one small call."""
        messages = build_summary_messages(existing_summary, turns)
        raw_result = self.model_caller(
            config,
            messages,
            max_tokens=QA_SUMMARY_OUTPUT_TOKENS,
            json_mode=False,
        )
        result = self._coerce_call_result(raw_result, messages)
        summary = _text(result.get("text")).strip()
        if not summary:
            raise QAServiceError(
                "历史压缩调用没有返回内容。", 502, kind="schema"
            )
        return (
            summary[:QA_SUMMARY_MAX_CHARS],
            result.get("usage") if isinstance(result.get("usage"), dict) else {},
            max(1, int(result.get("calls") or 1)),
        )

    def _prune_locked(self) -> None:
        if len(self._data["entries"]) <= 1_000:
            return
        sorted_entries = sorted(
            self._data["entries"].items(),
            key=lambda item: _text(item[1].get("created_at")),
            reverse=True,
        )
        keep = dict(sorted_entries[:800])
        keep_turns = {
            _text(value.get("turn_id"))
            for value in keep.values()
        }
        for thread in self._data["threads"].values():
            if not isinstance(thread, dict):
                continue
            thread["turns"] = [
                turn_id
                for turn_id in _as_list(thread.get("turns"))
                if _text(turn_id) in keep_turns
            ]
        self._data["entries"] = keep

    def _resolve_turns(self, thread: dict) -> list[dict]:
        turns = []
        for turn_id in _as_list(thread.get("turns")):
            entry = self._entry_for_turn(turn_id)
            if isinstance(entry, dict):
                turns.append(copy.deepcopy(entry))
        return turns

    def thread(self, thread_id: str) -> dict:
        with self._lock:
            thread = self._thread(thread_id)
            if not thread:
                raise QAServiceError("问答会话不存在。", 404)
            return {
                **copy.deepcopy(thread),
                "turns": self._resolve_turns(thread),
            }

    def history_page(
        self,
        article_uid: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        """Return one page of conversations, optionally scoped to one article."""
        key = _text(article_uid)
        with self._lock:
            rows = []
            for thread in self._data["threads"].values():
                if not isinstance(thread, dict):
                    continue
                if key and _text(thread.get("article_uid")) != key:
                    continue
                turns = self._resolve_turns(thread)
                if not turns:
                    continue
                rows.append({**copy.deepcopy(thread), "turns": turns})
        rows.sort(
            key=lambda row: _text(row.get("created_at")),
            reverse=True,
        )
        total = len(rows)
        safe_limit = max(1, min(200, int(limit)))
        safe_offset = max(0, int(offset))
        return {
            "conversations": rows[safe_offset : safe_offset + safe_limit],
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
        }

    def history(self, article_uid: str = "", limit: int = 100) -> list[dict]:
        """List conversations, optionally scoped to one article, newest first."""
        return self.history_page(article_uid, limit=limit)["conversations"]

    def delete_thread(self, thread_id: str) -> dict:
        key = _text(thread_id)
        with self._lock:
            thread = self._thread(key)
            if not thread:
                raise QAServiceError("问答会话不存在。", 404)
            turn_ids = {
                _text(turn_id)
                for turn_id in _as_list(thread.get("turns"))
                if _text(turn_id)
            }
            del self._data["threads"][key]
            removed_entries = 0
            for cache_key, entry in list(self._data["entries"].items()):
                if (
                    isinstance(entry, dict)
                    and _text(entry.get("turn_id")) in turn_ids
                ):
                    del self._data["entries"][cache_key]
                    removed_entries += 1
            self._persist()
            return {
                "deleted": True,
                "thread_id": key,
                "removed_turns": len(turn_ids),
                "removed_entries": removed_entries,
            }
