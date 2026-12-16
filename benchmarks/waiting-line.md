# What a waiting line does to a burst

Measured on 16 December 2026 on the same Mac, engine and checkpoint as the
[concurrency runs](README.md), now on macOS 27.2.1: gateway 0.3.0 before its release, `MAX_INFLIGHT=4`,
the engine with four sequences and `--gpu-memory-utilization 0.5`.
Forty requests arrive at random, 0.5 a second on average, whether or not earlier ones are answered.
The same arrival times are sent to a gateway without a line and to one with `MAX_QUEUED=8` and
`QUEUE_TIMEOUT_SECONDS=30`.

| Arrivals | `MAX_QUEUED` | Answered | TTFT p50 (ms) | TTFT p95 (ms) | Tokens/s |
|---|---|---|---|---|---|
| seed 1 | 0 | 37/40 | 119 | 219 | 62.5 |
| seed 1 | 8 | 40/40 | 110 | 682 | 65.9 |
| seed 2 | 0 | 37/40 | 104 | 470 | 41.7 |
| seed 2 | 8 | 40/40 | 120 | 986 | 44.8 |

**Interpretation:** the average load fits the engine, yet a burst now and then finds all four slots
taken. Without a line three of forty requests were refused with a 429, for both seeds; with one,
all were answered. The price is in the tail: p95 time to first token went up by about half a second,
as the waiting is now inside it. A line does not add capacity. If requests arrive faster than the
engine answers them, it only fills up, and then refuses as before.

Two seeds of forty requests on one machine: enough to see the mechanism, not to size a deployment.
Raw reports: [waiting-line/](waiting-line). One of them again, with the gateway running:

```bash
.venv/bin/python -m scripts.benchmark --backend 'vllm-metal 0.30.0 / vLLM 0.30.0' \
  --requests 40 --rate 0.5 --seed 1 --max-tokens 128 --output benchmarks/local.json
```
