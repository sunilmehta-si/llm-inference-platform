"""Admission: how many requests run at once, and how many may start in a minute.

Process-local and free of awaits, so each call is atomic on the event loop and a slot can be given
back from a `finally` that is itself being cancelled.
"""

import math
import time
from collections import Counter


class Rejected(Exception):
    def __init__(self, reason: str, message: str, retry_after: int):
        super().__init__(message)
        self.reason, self.message, self.retry_after = reason, message, retry_after


class Bucket:
    """A minute's allowance that refills steadily and never holds more than one minute's worth."""

    def __init__(self, per_minute: float, clock=time.monotonic):
        self.per_minute, self.clock = per_minute, clock
        self.level, self.updated = float(per_minute), clock()

    def refill(self) -> float:
        now = self.clock()
        gained = (now - self.updated) * self.per_minute / 60
        self.level, self.updated = min(self.per_minute, self.level + gained), now
        return self.level

    def seconds_until(self, amount: float) -> int:
        return max(1, math.ceil((amount - self.level) * 60 / self.per_minute))


class Admission:
    """One pool of slots for the model server; a rate, and a share of the pool, for each client."""

    def __init__(self, max_inflight, per_minute, per_client=0, tokens=0, clock=time.monotonic):
        self.max_inflight, self.per_minute, self.clock = max_inflight, per_minute, clock
        self.tokens_per_minute = tokens
        self.per_client = per_client or max_inflight
        self.requests: dict[str, Bucket] = {}
        self.tokens: dict[str, Bucket] = {}
        self.running: Counter[str] = Counter()

    @property
    def active(self) -> int:
        return self.running.total()

    def enter(self, client: str = "default"):
        """Take a slot for the client, or raise Rejected."""
        if self.active >= self.max_inflight:
            raise Rejected("capacity", "Inference capacity reached", 1)
        if self.running[client] >= self.per_client:
            raise Rejected("client_capacity", f"You have {self.per_client} requests running", 1)
        requests = self.requests.setdefault(client, Bucket(self.per_minute, self.clock))
        if requests.refill() < 1:
            raise Rejected("rate", "Rate limit reached", requests.seconds_until(1))
        if self.tokens_per_minute:
            tokens = self.tokens.setdefault(client, Bucket(self.tokens_per_minute, self.clock))
            if tokens.refill() <= 0:
                raise Rejected("tokens", "Token budget used up", tokens.seconds_until(1))
        requests.level -= 1
        self.running[client] += 1

    def leave(self, client: str = "default"):
        self.running[client] -= 1

    def spend(self, client: str, tokens: int):
        """Charge what a request turned out to cost. A big one leaves a debt to wait out."""
        if client in self.tokens:
            self.tokens[client].level -= tokens
