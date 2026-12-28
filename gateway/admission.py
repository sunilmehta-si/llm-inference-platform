"""Admission: how many requests run at once, and how many may start in a minute.

Process-local. Only `wait` awaits; the rest is atomic on the event loop, so a slot can be given back
from a `finally` that is itself being cancelled.
"""

import asyncio
import math
import time
from collections import Counter

SLOTS = {"capacity", "client_capacity"}  # refusals that end when a request does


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

    def __init__(
        self, max_inflight, per_minute, per_client=0, tokens=0, queue=0, clock=time.monotonic
    ):
        self.max_inflight, self.per_minute, self.clock = max_inflight, per_minute, clock
        self.tokens_per_minute, self.max_queued = tokens, queue
        self.queue: list[tuple[str, asyncio.Future]] = []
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

    async def wait(self, client: str, seconds: float):
        """Take a slot; when none is free, stand in line for one, if the line has room."""
        try:
            return self.enter(client)
        except Rejected as refused:
            if refused.reason not in SLOTS or len(self.queue) >= self.max_queued:
                raise
            why = refused
        place = (client, asyncio.get_running_loop().create_future())
        self.queue.append(place)
        try:
            async with asyncio.timeout(seconds):
                await place[1]
        except TimeoutError:
            if place[1].cancelled():
                raise why from None
            place[1].result()  # the slot came in the same moment: it is ours, so use it
        except asyncio.CancelledError:
            if place[1].done() and not place[1].cancelled() and not place[1].exception():
                self.leave(client)  # the slot came just as the client left
            raise
        finally:
            if place in self.queue:
                self.queue.remove(place)

    def leave(self, client: str = "default"):
        """Give the slot back, and hand it to whoever has waited longest and may have it."""
        self.running[client] -= 1
        for place in list(self.queue):
            waiting, turn = place
            if turn.done():
                continue
            try:
                self.enter(waiting)
            except Rejected as refused:
                if refused.reason == "capacity":
                    break
                if refused.reason == "client_capacity":
                    continue  # at its own share; the slot goes to the next in line
                turn.set_exception(refused)
            else:
                turn.set_result(None)
            self.queue.remove(place)

    def spend(self, client: str, tokens: int):
        """Charge what a request turned out to cost. A big one leaves a debt to wait out."""
        if client in self.tokens:
            # What it gained while the request ran comes first: the rest of a full budget is lost,
            # not kept to pay for this.
            self.tokens[client].refill()
            self.tokens[client].level -= tokens
