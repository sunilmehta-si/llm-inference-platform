import json


def as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def as_list(value) -> list:
    return value if isinstance(value, list) else []


def reported(message: dict, field: str) -> int:
    """A token count from a response's `usage`, or 0 when the backend reported no usable one."""
    count = as_dict(message.get("usage")).get(field)
    return count if type(count) is int and count >= 0 else 0


class StreamMonitor:
    """Inspect SSE without equating chunks or words to model tokens."""

    def __init__(self):
        self.buffer = b""
        self.has_content = False
        self.done = False
        self.failed = False
        self.completion_tokens = 0

    def feed(self, chunk: bytes):
        self.buffer += chunk
        if len(self.buffer) > 1024 * 1024:
            raise ValueError("Upstream SSE line exceeded limit")
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                self.done = True
                continue
            if not data:
                continue
            message = json.loads(data)
            if not isinstance(message, dict):
                raise ValueError("Upstream SSE message is not an object")
            self.inspect(message)

    def inspect(self, message: dict):
        if message.get("error"):
            self.failed = True
        self.completion_tokens = reported(message, "completion_tokens") or self.completion_tokens
        for choice in as_list(message.get("choices")):
            delta = as_dict(as_dict(choice).get("delta"))
            if delta.get("content") or delta.get("reasoning_content"):
                self.has_content = True
