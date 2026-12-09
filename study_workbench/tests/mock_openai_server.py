#!/usr/bin/env python3
"""Small OpenAI-compatible stub used for local end-to-end smoke tests."""

from __future__ import annotations

import json
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_core import sample_study  # noqa: E402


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


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[mock-openai] " + (fmt % args) + "\n")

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
            content = json.dumps(mock_study(), ensure_ascii=False)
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
