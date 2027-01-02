"""Every metric the gateway exports, and the record of one request that feeds them.

Labels hold only values from short fixed lists. Prompts, answers and keys are in neither.
"""

import json
import logging
import math
import time

import httpx
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from gateway import __version__
from gateway.protocol import StreamMonitor

logger = logging.getLogger("gateway")
OUTCOMES = ("success", "error", "refused", "cancelled")  # of a Call
REJECTIONS = (
    *("auth", "body_size", "body_timeout", "invalid", "model", "output_limit"),
    *("capacity", "client_capacity", "rate", "tokens", "left_queue"),
)


def log_to_stderr():
    """Show the gateway's own lines. Uvicorn sets up only its loggers, so these went nowhere."""
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def reaching(seconds: float, buckets: tuple) -> tuple:
    """The buckets, and more of them up to `seconds`, the longest time there can be: what is over
    the last bucket is shown as that bucket, however long it took."""
    while buckets[-1] < seconds:
        buckets += (min(2 * buckets[-1], seconds),)
    return buckets


class Telemetry:
    def __init__(self, deadline: float = 120, longest_wait: float = 0):
        self.registry = registry = CollectorRegistry()

        def counter(name, text, *labels):
            return Counter(name, text, labels, registry=registry)

        def histogram(name, text, buckets, *labels):
            return Histogram(name, text, labels, buckets=buckets, registry=registry)

        self.requests = counter("llm_requests_total", "Completed requests", "outcome")
        for outcome in OUTCOMES:
            # From zero: Prometheus cannot see a series go from absent to 1, so the first failure
            # after a start would be in no rate() or increase(), and the alert counts those.
            self.requests.labels(outcome)
        self.rejected = counter("llm_rejected_total", "Rejected requests", "reason")
        for reason in REJECTIONS:  # from zero too, for the alert on capacity
            self.rejected.labels(reason)
        self.completion_tokens = counter("llm_completion_tokens_total", "Backend-reported tokens")
        self.prompt_tokens = counter("llm_prompt_tokens_total", "Backend-reported prompt tokens")
        self.backend_errors = counter(
            "llm_backend_errors_total", "What was wrong when a request ended in error", "reason"
        )
        self.reloads = counter(
            "llm_api_keys_reloads_total", "Reads of a changed keys file", "outcome"
        )
        self.duration = histogram(
            "llm_request_duration_seconds",
            "Request duration",
            reaching(deadline, (0.1, 0.5, 1, 2, 5, 10, 30, 60, 120)),
            "mode",
        )
        self.ttft = histogram(
            "llm_ttft_seconds",
            "Time to first content in a stream",
            reaching(deadline, (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30)),
        )
        self.per_token = histogram(
            "llm_time_per_output_token_seconds",
            "Mean time between a stream's tokens after the first",
            (0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.2, 0.5, 1),
        )
        self.queue_seconds = histogram(
            "llm_queue_seconds",
            "Time a request waited for a slot, given one or not",
            reaching(longest_wait, (0.01, 0.1, 0.5, 1, 2, 5, 10, 30, 60)),
        )

        build = Gauge("llm_build_info", "Always 1", ["version"], registry=registry)
        build.labels(__version__).set(1)
        self.model_ready = Gauge(
            "llm_model_ready",
            "1 if the last /readyz found the model served, 0 if not, NaN before the first",
            registry=registry,
        )
        self.model_ready.set(math.nan)

    def watch(self, admission):
        """Export the admission state itself, so the gauges cannot drift from it."""
        for name, text, value in (
            ("llm_inflight", "Active upstream requests", lambda: admission.active),
            ("llm_queued", "Requests waiting for a slot", lambda: len(admission.queue)),
        ):
            Gauge(name, text, registry=self.registry).set_function(value)


class Call:
    """One admitted request, from its arrival to its outcome."""

    def __init__(self, telemetry: Telemetry, name: str, client: str, mode: str, clock=None):
        self.telemetry, self.name, self.client, self.mode = telemetry, name, client, mode
        self.clock = clock or time.monotonic
        self.arrived = self.clock()
        self.ttft = self.last_token = None
        self.outcome = "error"
        self.reason = "unknown"
        self.prompt_tokens = self.completion_tokens = 0

    @property
    def elapsed(self) -> float:
        return self.clock() - self.arrived

    def failed(self, error: Exception):
        """Name the fault for the metric and the log; the client is told only which status."""
        self.outcome = "error"
        if isinstance(error, httpx.HTTPStatusError):
            self.reason = f"status_{error.response.status_code}"
        elif isinstance(error, httpx.ConnectError | httpx.ConnectTimeout):
            self.reason = "connect"
        elif isinstance(error, TimeoutError | httpx.TimeoutException):
            self.reason = "timeout"
        elif isinstance(error, httpx.HTTPError):
            self.reason = "disconnected"
        else:
            self.reason = "bad_response"

    def saw(self, monitor: StreamMonitor):
        """After each chunk of a stream."""
        if monitor.has_content and self.ttft is None:
            self.ttft = self.elapsed
            self.telemetry.ttft.observe(self.ttft)

        if monitor.done and self.last_token is None:
            self.last_token = self.elapsed

    @property
    def per_token(self) -> float | None:
        """Decoding speed as the reader sees it: the pace after the first token."""
        if self.ttft is None or self.last_token is None or self.completion_tokens < 2:
            return None
        return (self.last_token - self.ttft) / (self.completion_tokens - 1)

    def end(self):
        t = self.telemetry
        t.requests.labels(self.outcome).inc()
        if self.outcome == "error":
            t.backend_errors.labels(self.reason).inc()
        t.duration.labels(self.mode).observe(self.elapsed)
        if self.outcome == "success" and self.per_token is not None:
            t.per_token.observe(self.per_token)
        t.prompt_tokens.inc(self.prompt_tokens)
        t.completion_tokens.inc(self.completion_tokens)
        line = {
            "request_id": self.name,
            "client": self.client,
            "mode": self.mode,
            "outcome": self.outcome,
            **({"reason": self.reason} if self.outcome == "error" else {}),
            "seconds": round(self.elapsed, 3),
            "ttft_seconds": None if self.ttft is None else round(self.ttft, 3),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }
        logger.info(json.dumps(line))
