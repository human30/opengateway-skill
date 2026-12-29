"""A stand-in for OpenGateway on localhost. It counts what would have been billed."""

from __future__ import annotations

import base64
import json
import struct
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "test-key-that-must-never-leak-0123456789"


def png(width=2, height=2, color=(200, 30, 30)):
    row = b"\x00" + bytes(color) * width

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 400
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 40
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 5000

ECO, LUNA, HAIKU = (
    "deepseek/deepseek-v4.1-flash-eco",
    "openai/gpt-6-luna",
    "anthropic/claude-haiku-5-5",
)
MODELS = [
    {
        "id": ECO,
        "status": "active",
        "endpoints": ["chat_completions", "messages", "responses"],
        "modalities": {"input": ["text", "image"], "output": ["text"]},
        "context_window": 1000000,
        "pricing": {
            "prompt": "0.00000003",
            "completion": "0.00000012",
            "discount_percent": "90",
            "input_cache_read": "0.000000001",
        },
    },
    {
        "id": HAIKU,
        "status": "active",
        "endpoints": ["chat_completions", "messages", "responses"],
        "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
    },
    {
        "id": LUNA,
        "status": "active",
        "endpoints": ["chat_completions", "responses", "decisions"],
        "modalities": {"input": ["text", "image"], "output": ["text"]},
        "context_window": 1050000,
        "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
    },
    {
        "id": "openai/gpt-6-sol",
        "status": "active",
        "endpoints": ["responses"],
        "pricing": {"prompt": "0.000002", "completion": "0.00001"},
    },
    {
        "id": "minimax/MiniMax-H3",
        "status": "active",
        "endpoints": ["videos"],
        "pricing": {
            "prompt": "0",
            "completion": "0",
            "video_per_second": {"2K": "0.13", "480P": "0.038", "768P": "0.08"},
        },
    },
    {
        "id": "sionic-ai/flux-3-image-klein",
        "status": "active",
        "endpoints": ["images_generations", "images_edits"],
        "pricing": {"prompt": "0", "completion": "0"},
    },
    {"id": "old/retired", "status": "retired", "endpoints": ["chat_completions"], "pricing": {}},
]


class Gateway:
    def __init__(self):
        self.requests = []  # (method, path, headers, body)
        self.rules = {}  # path -> list of callables(handler, body) used up one by one
        self.blocked = {}  # model -> (status, code) of its provider's refusal
        self.cached = 0  # Input tokens that are said to come from the cache.
        self.video_polls_left = 1
        self.lock = threading.Lock()
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.serve(b"")

            def do_POST(self):
                self.serve(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

            def serve(self, body):
                path = self.path.split("?")[0].replace("/v1", "", 1)
                with gateway.lock:
                    gateway.requests.append((self.command, self.path, dict(self.headers), body))
                    queue = gateway.rules.get(path) or []
                    rule = queue.pop(0) if queue else None
                if rule:
                    rule(self, body)
                    return
                if path != "/models" and self.headers.get("Authorization") != f"Bearer {KEY}":
                    if not path.startswith("/files/"):
                        self.fail(401, "invalid_api_key", "Invalid or missing API key.")
                        return
                gateway.answer(self, path, body)

            def send(self, status, data, kind="application/json", headers=()):
                if not isinstance(data, bytes):
                    data = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def fail(self, status, code, message, headers=()):
                error = {"message": message, "type": "test", "code": code}
                self.send(status, {"error": error}, headers=headers)

            def stream(self, events, done=True):
                lines = [f"data: {json.dumps(event)}\n\n" for event in events]
                if done:
                    lines.append("data: [DONE]\n\n")
                self.send(200, "".join(lines).encode(), "text/event-stream")

            def hang_up(self):
                self.close_connection = True
                self.connection.shutdown(2)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.http.handle_error = lambda *_: None  # Some tests hang up on purpose.
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def next(self, path, *rules):
        self.rules.setdefault(path, []).extend(rules)

    def posts(self, path):
        return [r for r in self.requests if r[0] == "POST" and r[1] == "/v1" + path]

    def gets(self, path):
        return [r for r in self.requests if r[0] == "GET" and r[1].startswith("/v1" + path)]

    def route(self, http, endpoint, body):
        """The model that answers, picked the way opengateway.ai/docs/gateway/fallbacks says."""
        body = json.loads(body)
        known = {m["id"]: m["endpoints"] for m in MODELS if m["status"] == "active"}
        rejected = failed = None
        for model in [body["model"], *(body.get("extra") or {}).get("fallbacks", [])]:
            if model not in known:
                rejected = rejected or (400, "model_not_found")
                break
            if endpoint not in known[model]:
                rejected = rejected or (400, "unsupported_endpoint")
            elif model in self.blocked:
                failed = self.blocked[model]
            else:
                return model
        http.fail(*(failed or rejected), "The model did not answer.")
        return None

    def answer(self, http, path, body):
        if path == "/models":
            http.send(200, {"data": MODELS})
        elif path == "/credits":
            http.send(200, {"object": "credits", "balance": 12.34, "model_credits": []})
        elif path == "/generation":
            http.send(200, {"data": {"id": "chatcmpl-1", "total_cost": 0.000123}})
        elif path == "/chat/completions":
            model = self.route(http, "chat_completions", body)
            if not model:
                return
            asked = json.loads(body)["messages"][-1]["content"]
            http.stream(
                [
                    {
                        "id": "chatcmpl-1",
                        "model": model,
                        "choices": [{"delta": {"content": "You "}}],
                    },
                    {"id": "chatcmpl-1", "choices": [{"delta": {"content": f"said: {asked}"}}]},
                    {"id": "chatcmpl-1", "choices": [{"delta": {}, "finish_reason": "stop"}]},
                    {
                        "id": "chatcmpl-1",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 3,
                            "prompt_tokens_details": {"cached_tokens": self.cached},
                            "completion_tokens": 5,
                            "cost": 0.0001,
                        },
                    },
                ]
            )
        elif path == "/responses":
            model = self.route(http, "responses", body)
            if not model:
                return
            link = {"type": "url_citation", "url": "https://example.com/news"}
            part = {"type": "output_text", "text": "Hello from responses", "annotations": [link]}
            output = [{"type": "web_search_call"}, {"type": "message", "content": [part]}]
            http.stream(
                [
                    {"type": "response.created", "response": {"id": "resp_1", "model": model}},
                    {"type": "response.output_text.delta", "delta": "Hello from responses"},
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_1",
                            "status": "completed",
                            "output": output if json.loads(body).get("tools") else [],
                            "usage": {
                                "input_tokens": 2,
                                "input_tokens_details": {"cached_tokens": self.cached},
                                "output_tokens": 4,
                            },
                        },
                    },
                ],
                done=False,
            )
        elif path == "/audio/speech":
            wav = json.loads(body)["response_format"] == "wav"
            http.send(200, WAV if wav else MP3, "audio/wav" if wav else "audio/mpeg")
        elif path == "/audio/transcriptions":
            http.send(200, {"text": "안녕하세요"})
        elif path in ("/images/generations", "/images/edits"):
            count = json.loads(body).get("n", 1) if path.endswith("generations") else 1
            data = [{"b64_json": base64.b64encode(png()).decode()} for _ in range(count)]
            http.send(200, {"data": data, "size": "1024x1024"})
        elif path == "/videos":
            http.send(200, {"id": "video_1", "status": "queued"})
        elif path == "/videos/video_1":
            with self.lock:
                self.video_polls_left -= 1
                done = self.video_polls_left < 0
            http.send(200, {"id": "video_1", "status": "completed" if done else "in_progress"})
        elif path == "/videos/video_1/content":
            http.send(302, b"", headers=[("Location", "/v1/files/video_1.mp4")])
        elif path == "/files/video_1.mp4":
            http.send(200, MP4, "video/mp4")
        elif path == "/decisions":
            answers = {}
            for name, question in json.loads(body)["questions"].items():
                answers[name] = {"type": question["type"], "noul": 0.9}
            http.send(200, {"model": "decider", "answers": answers, "usage": {"input_tokens": 9}})
        elif path == "/embeddings":
            texts = json.loads(body)["input"]
            data = [{"index": i, "embedding": [float(len(t)), 1.0]} for i, t in enumerate(texts)]
            http.send(200, {"data": data, "usage": {"prompt_tokens": len(texts)}})
        else:
            http.fail(404, "not_found", f"No such path: {path}")


def slow(seconds, then):
    def rule(http, body):
        time.sleep(seconds)
        then(http, body)

    return rule


def error(status, code, message="no", headers=()):
    return lambda http, body: http.fail(status, code, message, headers)


def hang_up(http, body):
    http.hang_up()
