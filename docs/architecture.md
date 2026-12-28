# Architecture and tradeoffs

## Request lifecycle

1. The ASGI layer bounds POST bodies, including bodies without Content-Length.
2. The API validates a bearer key, configured model, request schema, and output limit.
3. Process-local counters admit the request, let it wait in a bounded line, or reject it: running requests
   in all and per key, and requests and tokens per minute for each key.
4. The gateway forwards to a fixed backend origin. Clients cannot choose a backend URL.
5. JSON responses are bounded by a deadline; SSE is inspected while passing bytes downstream.
6. Completion, error, timeout, and cancellation close the upstream response and release capacity.

The body-size limit bounds bytes, not tokenizer context length. vLLM applies the configured
4096-token context limit after tokenization. A request the engine refuses (400, 413, 422) comes
back as a 400 that names the usual reason, a busy engine (429, 503) as a 503 with `Retry-After`, and
any other engine error as a 502: a 404 too, which means the engine does not serve `MODEL_ID`. The
engine's own message is never passed on, in a stream neither: an error event there ends what the
client gets, and the gateway's own error and `[DONE]` follow.

## Boundary between gateway and model runtime

The gateway does not implement inference kernels, KV cache allocation, model batching,
or GPU scheduling. Those remain engine responsibilities. It adds an operational boundary:
small accepted API, authentication, bounded admission, predictable failure responses, and
low-cardinality telemetry. There is one model and one gateway process.

Local inference runs natively on macOS. The Apple GPU uses Metal through MLX. Docker and Helm
are for the portable gateway, monitoring, and separately described Linux NVIDIA deployment.
Apple Metal results must not be presented as CUDA results.

## Streaming correctness

TCP/HTTP chunks do not correspond to SSE events or tokenizer tokens. `StreamMonitor` buffers
partial lines, detects first non-empty generated content, reads reported completion usage,
and recognizes the terminal marker. A missing `[DONE]` or upstream error is a failed stream.
Benchmarks exclude failed streams from successful latency percentiles and count failures separately.

One deadline, `REQUEST_TIMEOUT_SECONDS`, runs from a request's arrival to its last byte: the wait for a
slot, the engine's work, and the writes to the client. A client that stops reading therefore loses its
slot, and the engine its request, at the deadline and not before. The upload comes first and has its own
bound, `BODY_TIMEOUT_SECONDS`, which like the size limit holds before the key is checked.

## Telemetry and credentials

Prometheus labels hold only values from short fixed lists: outcome, mode, reason. The log has one JSON line
per admitted request with its id, the client's name from the keys file, outcome, times and token counts; a
rejected one is only counted. Neither holds prompts, answers, keys, or the `user` field of a request; a test
looks for them at every log level.

Health, readiness and metrics need no key, for probes and Prometheus; keep them within the internal network.
However often `/readyz` is asked, the engine hears it once in two seconds. The engine itself is loopback-only
on the Mac; in Kubernetes it is an internal service that a network policy opens to the gateway alone, and
that can ask for a key of its own.

## Extensions requiring new validation

- Shared admission/rate state for multiple gateway replicas.
- More than one model behind one gateway, with budgets for each.
- Quantization comparisons with identical prompts, context, and generation settings.
- NVIDIA GPU runtime validation, DCGM monitoring, and cloud-specific node provisioning.
- Production ingress, TLS, access control for metrics, and distributed tracing.

These are potential extensions, not completed capabilities or production guarantees.
