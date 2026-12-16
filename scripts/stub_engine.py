"""A stand-in for the vLLM server, for end-to-end tests: no model, no GPU, standard library only.

  GET  /health               200, as vLLM
  GET  /v1/models            the one model it was started with
  POST /v1/chat/completions  "Answer to: <question>", one token per word, JSON or streamed
  GET  /stats                requests answered, streams running now, streams the client left early
  GET  /metrics              the two vLLM series the dashboard and alerts read

  python scripts/stub_engine.py [MODEL] [--port 8001] [--delay 0.0] [--api-key KEY]
                                 [--repeat 1]

--delay is the pause before each streamed token; --repeat says the answer that many times. A prompt
of more than 1,000 words is refused with a 400, as vLLM refuses one that does not fit the context.

It is started as `vllm serve` is: the model first, the key from VLLM_API_KEY too, and the options
that only a real engine has (--max-model-len) are ignored.
"""

import argparse
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONTEXT_WORDS = 1000


class Engine(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, model="stub", delay=0.0, api_key=None, repeat=1):
        super().__init__(address, Handler)
        self.model, self.delay, self.api_key, self.repeat = model, delay, api_key, repeat
        self.lock = threading.Lock()
        self.stats = {"requests": 0, "running": 0, "abandoned": 0}

    def count(self, name, change=1):
        with self.lock:
            self.stats[name] += change

    def handle_error(self, request, client_address):
        pass  # a client that left is counted, not printed


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, status, content, kind="application/json"):
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        key = self.server.api_key
        return key is None or self.headers.get("authorization") == f"Bearer {key}"

    def do_GET(self):
        server = self.server
        if self.path == "/health":
            return self.answer(200, {})
        if self.path == "/stats":
            return self.answer(200, server.stats)
        if self.path == "/metrics":
            series = f'{{model_name="{server.model}"}}'
            text = (
                f"vllm:num_requests_running{series} {server.stats['running']}\n"
                f"vllm:num_requests_waiting{series} 0\n"
            )
            return self.answer(200, text.encode(), "text/plain; version=0.0.4")
        if not self.authorized():
            return self.answer(401, {"error": "Unauthorized"})
        if self.path == "/v1/models":
            return self.answer(200, {"object": "list", "data": [{"id": server.model}]})
        self.answer(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if not self.authorized():
            return self.answer(401, {"error": "Unauthorized"})
        if self.path != "/v1/chat/completions":
            return self.answer(404, {"error": "not found"})
        question = body["messages"][-1]["content"]
        words = sum(len(message["content"].split()) for message in body["messages"])
        if words > CONTEXT_WORDS:
            return self.answer(400, {"error": {"message": f"context is {CONTEXT_WORDS} words"}})
        self.server.count("requests")
        text = " ".join([f"Answer to: {question}"] * self.server.repeat)
        tokens = re.findall(r"\S+\s*", text)[: body.get("max_tokens") or None]
        usage = {"prompt_tokens": words, "completion_tokens": len(tokens)}
        usage["total_tokens"] = sum(usage.values())
        head = {"id": "stub", "created": 0, "model": self.server.model}
        if not body.get("stream"):
            time.sleep(self.server.delay * len(tokens))
            message = {"role": "assistant", "content": "".join(tokens)}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            return self.answer(200, {**head, "choices": [choice], "usage": usage})
        self.server.count("running")
        try:
            self.stream(head, tokens, usage, body.get("stream_options") or {})
        except OSError:
            self.server.count("abandoned")
            self.close_connection = True
        finally:
            self.server.count("running", -1)

    def stream(self, head, tokens, usage, options):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        for delta in [{"role": "assistant"}, *({"content": token} for token in tokens)]:
            if "content" in delta:
                time.sleep(self.server.delay)
            self.event({**head, "choices": [{"index": 0, "delta": delta}]})
        self.event({**head, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        if options.get("include_usage"):
            self.event({**head, "choices": [], "usage": usage})
        self.chunk(b"data: [DONE]\n\n")
        self.chunk(b"")

    def event(self, message):
        self.chunk(b"data: " + json.dumps(message).encode() + b"\n\n")

    def chunk(self, data):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


def main():
    parser = argparse.ArgumentParser(description="A stand-in for the vLLM server")
    parser.add_argument("model", nargs="?", default="stub")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--api-key", default=os.environ.get("VLLM_API_KEY"))
    parser.add_argument("--repeat", type=int, default=1)
    args, _ = parser.parse_known_args()
    Engine(
        (args.host, args.port), args.model, args.delay, args.api_key, args.repeat
    ).serve_forever()


if __name__ == "__main__":
    main()
