"""Admission: how many requests run at once, and how many may start in a minute.

Process-local and free of awaits, so each call is atomic on the event loop and a slot can be given
back from a `finally` that is itself being cancelled.
"""

import math
import time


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
    def __init__(self, max_inflight: int, per_minute: float, clock=time.monotonic):
        self.max_inflight = max_inflight
        self.requests = Bucket(per_minute, clock)
        self.active = 0

    def enter(self):
        """Take a slot, or raise Rejected."""
        if self.active >= self.max_inflight:
            raise Rejected("capacity", "Inference capacity reached", 1)
        if self.requests.refill() < 1:
            raise Rejected("rate", "Rate limit reached", self.requests.seconds_until(1))
        self.requests.level -= 1
        self.active += 1

    def leave(self):
        self.active -= 1
