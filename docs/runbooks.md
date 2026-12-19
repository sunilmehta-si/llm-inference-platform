# Inference runbooks

## Model startup or download failure

1. Run `curl -f http://127.0.0.1:8001/v1/models`.
2. Inspect the engine terminal for download errors, unsupported architecture, or memory pressure.
3. Confirm `MODEL_ID` matches the engine's advertised model ID.
4. Start with a supported checkpoint and conservative context/concurrency limits.
5. Restart the gateway after editing `.env`; its configuration is loaded at startup.

`/healthz` only confirms the gateway is alive. `/readyz` checks that the backend advertises the
configured model. Readiness failure is `503`, so Kubernetes will remove the gateway from ready endpoints.

## GPU memory pressure

1. Stop load tests and inspect engine logs and macOS memory pressure.
2. Close unused memory-heavy applications.
3. Reduce `--max-num-seqs`, `--max-model-len`, and the gateway's output-token limit.
4. Use a smaller supported model or quantized checkpoint and rerun smoke/benchmarks.
5. Record the changed configuration. Do not compare its timings as if the configuration were identical.

The Mac has unified memory, not a separate CUDA VRAM pool. This project does not change system
wired-memory limits automatically.

## Requests return 429

- `Inference capacity reached`: active workload reached `MAX_INFLIGHT`.
- `You have N requests running`: this key is at its share, `MAX_INFLIGHT_PER_KEY`; others are not affected.
- `Rate limit reached`: this key used its `REQUESTS_PER_MINUTE`.
- `Token budget used up`: this key used its `TOKENS_PER_MINUTE`, prompt and output together. A request is
  charged when it ends, so a large one can leave a debt; `Retry-After` says when it is paid off. One that
  ends without the model server's count, because the client left or the stream broke, is charged its
  `max_tokens`.
- Honor `Retry-After`, reduce arrival rate, and inspect `llm_rejected_total`.
- Raise limits only after testing memory and latency at the proposed concurrency.

## Requests return 502/504 or a stream contains an error

1. Check `/readyz` and backend logs.
2. Read the reason in `llm_backend_errors_total{reason}`, or in the request's log line:

   | Reason | Meaning |
   |---|---|
   | `connect` | the engine is not listening: stopped, still loading, or `BACKEND_URL` is wrong |
   | `busy` | it answered 429 or 503; the client got a 503 with `Retry-After` |
   | `timeout` | no answer, or no end of it, within `REQUEST_TIMEOUT_SECONDS` |
   | `disconnected` | the connection broke while it was answering: look for a crash or an OOM kill |
   | `status_404` | it does not serve `MODEL_ID` under that name; compare with its `/v1/models` |
   | `status_500` and the like | its own error; its log has the cause |
   | `bad_response` | not a completion, or a stream that ended early |

3. Check model context limits, engine overload, and the configured deadline.
4. Retest with a short prompt and low output-token limit.

An SSE error after headers cannot change HTTP 200 to an error status. Clients must inspect SSE
error events and terminal completion. The included benchmark does so.

## Demonstrate a backend outage and recovery

1. With the gateway running, stop the engine using Ctrl-C in its terminal.
2. Confirm `/readyz` returns 503 and a generation request fails with a sanitized backend error.
3. Inspect gateway error metrics.
4. Restart `make engine`, wait for model readiness, and rerun `scripts/smoke.py`.

This is a reversible local failure exercise. Never perform it against a shared deployment.

## Monitoring cannot reach the native Mac processes

Docker Desktop containers use `host.docker.internal` rather than container-local `127.0.0.1`.
Check the target error in Prometheus. If your Docker Desktop setup cannot reach loopback-bound
host services, keep native inference local and run the monitoring processes natively, or use a
deliberately restricted host interface with suitable backend access controls. Do not expose an
unauthenticated engine publicly to solve a scrape connectivity issue.

## Stop the demo

- Ctrl-C in the gateway and engine terminals.
- `make stop-observability` removes the demo monitoring containers.
- Downloaded model weights remain cached for later runs.
