import json

# What a model writes comes in one of these; vLLM renamed reasoning_content to reasoning.
TEXT = ("content", "reasoning", "reasoning_content")


def decoded(data: bytes):
    """The model server's JSON. Whatever is wrong with it is a ValueError, also nesting too deep."""
    try:
        return json.loads(data)
    except RecursionError:
        raise ValueError("JSON nested too deep") from None


MOST_TOKENS = 2**53  # a count over this is no count, and a far larger one is no float either


def as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def as_list(value) -> list:
    return value if isinstance(value, list) else []


def reported(message: dict, field: str) -> int:
    """A token count from a response's `usage`, or 0 when the backend reported no usable one."""
    count = as_dict(message.get("usage")).get(field)
    return count if type(count) is int and 0 <= count <= MOST_TOKENS else 0


class StreamMonitor:
    """Inspect SSE without equating chunks or words to model tokens.

    Bytes go in as they arrive and come out as whole events. An event cut off by a failure is never
    passed on, so whatever the gateway writes next starts on a line of its own.
    """

    LIMIT = 1024 * 1024

    def __init__(self, keep_usage=True):
        self.keep_usage = keep_usage
        self.drop = False
        self.buffer = b""
        self.event = []
        self.held = 0
        self.has_content = False
        self.done = False
        self.passed_done = False  # the [DONE] event was in what feed or finish returned
        self.failed = False
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def feed(self, chunk: bytes) -> bytes:
        """Take the next bytes of the stream; return the events they complete, unchanged."""
        out, ends = [], False
        *lines, self.buffer = (self.buffer + chunk).split(b"\n")
        for line in lines:
            self.event.append(line + b"\n")
            self.held += len(line) + 1
            if line.startswith(b"data:"):
                self.read(line[5:].strip())
            elif not line.strip():
                # From an error event on, nothing is passed on: the engine's message stays here,
                # and the gateway ends the stream with its own error and [DONE].
                if not self.drop and not self.failed:
                    out += self.event
                    ends = ends or any(part[5:].strip() == b"[DONE]" for part in self.event)
                self.event, self.held, self.drop = [], 0, False
        if self.held + len(self.buffer) > self.LIMIT:
            raise ValueError("Upstream SSE event exceeded limit")
        self.passed_done = self.passed_done or ends
        return b"".join(out)

    def finish(self) -> bytes:
        """The stream has ended: the last event, if the backend left out the blank line after it."""
        return self.feed(b"\n\n") if self.buffer or self.event else b""

    def read(self, data: bytes):
        if data == b"[DONE]":
            self.done = True
        elif data:
            message = decoded(data)
            if not isinstance(message, dict):
                raise ValueError("Upstream SSE message is not an object")
            self.inspect(message)

    def inspect(self, message: dict):
        if message.get("error"):
            self.failed = True
        if not self.keep_usage and message.get("usage") and not message.get("choices"):
            self.drop = True
        self.prompt_tokens = reported(message, "prompt_tokens") or self.prompt_tokens
        self.completion_tokens = reported(message, "completion_tokens") or self.completion_tokens
        for choice in as_list(message.get("choices")):
            delta = as_dict(as_dict(choice).get("delta"))
            if any(delta.get(field) for field in TEXT):
                self.has_content = True
