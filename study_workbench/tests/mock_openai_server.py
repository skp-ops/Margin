#!/usr/bin/env python3
"""Small OpenAI-compatible stub used for local end-to-end smoke tests.

Supports scripted multi-call scenarios (segmented analysis): set the
environment variable ``MOCK_SEQUENCE_FILE`` to a JSON file containing a list
of response bodies; the N-th request returns ``sequence[min(N-1, last)]``.
Without a sequence file, requests whose user message contains ``<SEGMENT>``
and ``[B1]`` blocks receive a valid per-segment study JSON built from the
source blocks, and meta-synthesis prompts receive a small meta payload, so
segmented jobs complete against this stub out of the box.
"""

from __future__ import annotations

import json
import os
import re
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import sample_study  # noqa: E402


SEQUENCE_PATH = os.environ.get("MOCK_SEQUENCE_FILE", "")


def mock_study() -> dict:
    data = sample_study()
    data["meta"]["title_en"] = "A mock close reading"
    data["meta"]["title_cn"] = "模拟精读"
    data["meta"]["source"] = "Mock Journal / 2026-12-07"
    data["paragraphs"][0]["en"] = (
        "A careful reader notices how an argument changes direction. "
        "The move matters because it reveals the writer's stance rather than merely restating a fact. "
        "Good reading therefore tracks both the claim and the pressure placed on that claim."
    )
    data["paragraphs"][0]["cn"] = "细心的读者会注意到论证如何改变方向。这个变化之所以重要，是因为它揭示的是作者立场，而不只是复述事实。因此，好的阅读会同时追踪主张以及施加在这一主张上的压力。"
    data["paragraphs"][0]["grammar"] = [
        {
            "point": "not merely X but Y",
            "quote": "rather than merely restating a fact",
            "explanation": "用对比结构区分修饰性信息和真正的论证目的。",
        }
    ]
    exercise_types = ["choice", "cloze", "paraphrase", "c2e", "correction", "recall"] * 2
    data["exercises"] = []
    for number, exercise_type in enumerate(exercise_types, start=1):
        exercise = {
            "type": exercise_type,
            "prompt_cn": f"模拟练习 {number}",
            "prompt_en": "Track the stance in this sentence.",
            "hints": ["stance", "claim"],
            "explanation": "参考回答展示了如何同时关注主张与分析动作。",
        }
        if exercise_type == "choice":
            exercise.update(
                {
                    "options": ["tracks stance", "lists dates", "quotes a price"],
                    "answer": "A",
                }
            )
        else:
            exercise["answer_en"] = "The writer reveals a stance while developing the argument."
        data["exercises"].append(exercise)
    return data


def _segment_response(system: str, user: str) -> str | None:
    """Build a valid segment study JSON from the [Bn] blocks in the request."""
    if "<SEGMENT>" not in user or "[B1]" not in user:
        return None
    blocks = re.findall(r"\[B\d+\]\s*(.*?)(?=\n\n\[B\d+\]|\n*</SEGMENT>)", user, re.DOTALL)
    blocks = [block.strip() for block in blocks if block.strip()]
    if not blocks:
        return None
    total_match = re.search(r"Segment \d+ of (\d+)", user)
    total = int(total_match.group(1)) if total_match else 1
    index_match = re.search(r"Segment (\d+) of", user)
    index = int(index_match.group(1)) if index_match else 1
    paragraphs = [
        {
            "index": number,
            "topic": f"主题 {number}",
            "reading_note": "注意论证走向。",
            "en": block,
            "cn": f"中文译文 {number}",
            "vocab": [],
            "short_sentences": [],
            "grammar": [],
            "exercises": [],
            "c2e_practice": [],
        }
        for number, block in enumerate(blocks, start=1)
    ]
    payload = {
        "segment": {"index": index, "total": total, "word_count": 100},
        "segment_summary": "本段说明论证如何推进。",
        "key_terms": ["argument"],
        "paragraphs": paragraphs,
        "exercises": [],
    }
    return json.dumps(payload, ensure_ascii=False)


def _meta_response(system: str) -> str | None:
    if "overview of a long text" not in system:
        return None
    payload = {
        "meta": {
            "title_en": "A segmented book",
            "title_cn": "一本分段书",
            "source": "Mock Press",
            "difficulty": "外刊进阶 / C1",
            "category": "综合外刊",
            "background": "背景说明。",
            "reading_question": "读完全文后，概括整体论证结构。",
            "argument_map": [{"label": "起", "text": "提出观点。"}],
        },
        "vocab_summary": {"notes": "整体词汇说明。"},
    }
    return json.dumps(payload, ensure_ascii=False)


def _qa_response(system: str) -> str | None:
    """A graded answer for the article Q&A prompt (drawer + conversation page)."""
    if "article-grounded reading tutor" not in system:
        return None
    payload = {
        "answer": "这句话先点出场景，再引出人物的冲突，为后文的转折做铺垫。[P1]",
        "evidence_paragraphs": [1],
        "confidence": "high",
        "external_context_needed": False,
    }
    return json.dumps(payload, ensure_ascii=False)


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    _sequence_lock = threading.Lock()
    _call_counter = 0

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[mock-openai] " + (fmt % args) + "\n")

    def scripted_content(self) -> str | None:
        if not SEQUENCE_PATH:
            return None
        with MockHandler._sequence_lock:
            index = MockHandler._call_counter
            MockHandler._call_counter += 1
        try:
            with open(SEQUENCE_PATH, encoding="utf-8") as handle:
                sequence = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(sequence, list) or not sequence:
            return None
        body = sequence[min(index, len(sequence) - 1)]
        if isinstance(body, str):
            return body
        return json.dumps(body, ensure_ascii=False)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if body.get("model") == "mock-rate-limited":
            encoded = json.dumps(
                {"error": {"message": "Mock rate limit for fallback testing"}},
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(429)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            return
        if body.get("model") == "mock-unauthorized":
            encoded = json.dumps(
                {"error": {"message": "Mock authentication failure"}},
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(401)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            return
        if body.get("max_tokens") == 16 or body.get("max_output_tokens") == 16:
            content = "OK"
        elif body.get("model") == "mock-invalid-first":
            messages = body.get("messages") or []
            is_retry = any(
                "could not be parsed" in str(message.get("content", ""))
                for message in messages
                if isinstance(message, dict)
            )
            content = (
                json.dumps(mock_study(), ensure_ascii=False)
                if is_retry
                else "We need to produce JSON only, but this response deliberately omits it."
            )
        elif body.get("model") == "mock-invalid-always":
            content = "We need to produce JSON only, but this mock model never returns JSON."
        else:
            scripted = self.scripted_content()
            if scripted is not None:
                content = scripted
            else:
                messages = body.get("messages") or []
                system = str((messages or [{}])[0].get("content") or "")
                user = str((messages or [{}, {}])[-1].get("content") or "")
                content = (
                    _qa_response(system)
                    or _segment_response(system, user)
                    or _meta_response(system)
                    or json.dumps(mock_study(), ensure_ascii=False)
                )
        if self.path.endswith("/responses"):
            payload = {
                "id": "resp_mock",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": content}],
                    }
                ],
                "usage": {"input_tokens": 100, "output_tokens": 200, "total_tokens": 300},
            }
        else:
            payload = {
                "id": "chat_mock",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 200, "total_tokens": 300},
            }
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class MockServer(HTTPServer):
    allow_reuse_address = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    print(f"Mock OpenAI-compatible API: http://127.0.0.1:{port}/v1", flush=True)
    try:
        MockServer(("127.0.0.1", port), MockHandler).serve_forever()
    except KeyboardInterrupt:
        pass
