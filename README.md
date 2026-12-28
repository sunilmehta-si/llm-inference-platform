# LLM Inference Platform

[![ci](https://github.com/sunilmehta-si/llm-inference-platform/actions/workflows/ci.yaml/badge.svg)](https://github.com/sunilmehta-si/llm-inference-platform/actions/workflows/ci.yaml)

**GPU-backed LLM serving on Apple Silicon, with an observable API gateway and reproducible benchmarks.**

Built by [Sunil Mehta](https://github.com/sunilmehta-si), Lead DevOps, MLOps & Platform Engineer.

**[Full local walkthrough](docs/local-walkthrough.md)** · **[Measured GPU results](benchmarks/README.md)**

This project explores the operational side of LLM inference: streaming, admission control,
timeouts, model readiness, performance measurement, and deployment. Model computation runs
natively on the Mac GPU through vLLM-Metal. A separate Python gateway provides a portable
API boundary; Prometheus and Grafana expose what happens under load.

## Architecture

```mermaid
flowchart LR
    C[Client / benchmark] --> G[FastAPI gateway :8000]
    G --> V[vLLM-Metal :8001]
    V --> M[Apple GPU / MLX / Metal]
    P[Prometheus :9090] --> G
    P --> V
    F[Grafana :3000] --> P
```

| Component | Responsibility |
|---|---|
| Gateway | A key per client, model allowlist, body/output limits, request and token rates, bounded concurrency with an optional line, streaming proxy, deadlines |
| Browser chat | Streaming conversation, model readiness, token/temperature controls, stop generation, per-request timing |
| Engine | Model loading, tokenization, inference, batching, KV cache; engine-owned scheduling |
| Benchmark | First-content latency, completion latency, reported token throughput, errors, hardware/config metadata |
| Monitoring | Request outcomes and why they failed, inflight and waiting requests, latency histograms, reported tokens, tested alerts |
| Helm | Portable gateway and an optional NVIDIA Linux deployment blueprint |

## Quick start on Apple Silicon

Requirements: Apple Silicon Mac, macOS 15+, Python 3.13, Homebrew, and enough disk space for
the engine and model. The default 7B 4-bit checkpoint is several GB. Unified memory is shared
with macOS; context length and concurrency increase inference memory requirements.

```bash
git clone https://github.com/sunilmehta-si/llm-inference-platform.git
cd llm-inference-platform
make setup
make key

# Homebrew needs the explicit tap URL; automatic tap discovery uses a different repo name.
brew tap vllm-project/vllm-metal https://github.com/vllm-project/vllm-metal
brew install vllm-project/vllm-metal/vllm-metal
make engine
```

In a second terminal:

```bash
cd llm-inference-platform
make gateway
```

In a third terminal, load the locally generated configuration:

```bash
cd llm-inference-platform
set -a
source .env
set +a
.venv/bin/python scripts/smoke.py
```

The engine binds to `127.0.0.1:8001`; the gateway binds to `127.0.0.1:8000`.
Swagger documentation is at <http://127.0.0.1:8000/docs>.
The **chat frontend** is at <http://127.0.0.1:8000/>. Paste your private `.env` API key into the
left panel, type a question in the bottom message box, and click **Send message**. The key stays
in page memory and is not saved to browser storage. Answers render as text, not executable HTML.
`make key` generates a private `.env`, refuses to overwrite an existing file, and never prints
its credential. Model weights are downloaded from Hugging Face into the engine's local cache.

## Try streaming

With `.env` loaded in your terminal:

```bash
curl -N http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"mlx-community/Qwen2.5-7B-Instruct-4bit","messages":[{"role":"user","content":"Explain KV caching in three sentences."}],"max_tokens":128,"stream":true}'
```

The supported API surface is intentionally small: text messages, `max_tokens` (or
`max_completion_tokens`), `temperature`, `top_p`, `stop`, `seed`, the two penalties,
`response_format` of `text` or `json_object`, and JSON or streaming responses. It does not claim
full OpenAI API compatibility; tools, images, `n` above 1, JSON schemas and arbitrary model
switching are rejected, not ignored. `user` is accepted and not passed on. The engine API remains reachable only on loopback.

## Configuration

The gateway reads environment variables. `python -m gateway check` prints what is in force, without secrets,
and a wrong value stops the start with one line that names the variable. In the Helm chart, set them
under `gateway.env`, except those the chart has its own values for, such as `gateway.maxInflight`.

| Variable | Default | Meaning |
|---|---|---|
| `GATEWAY_API_KEY` | | One key for every client. This or the next is required |
| `API_KEYS_FILE` | | `name:key` lines, one per client; read again when the file changes |
| `BACKEND_URL` | `http://127.0.0.1:8001` | The engine |
| `BACKEND_API_KEY` | | The engine's own key, if it asks for one |
| `MODEL_ID` | `mlx-community/Qwen2.5-7B-Instruct-4bit` | The one model clients may name |
| `MAX_INFLIGHT` | `4` | Requests running at once |
| `MAX_INFLIGHT_PER_KEY` | `0` | The same for one key; 0 is no limit of its own |
| `MAX_QUEUED` | `0` | Requests that may wait for a slot; 0 refuses at once |
| `QUEUE_TIMEOUT_SECONDS` | `5` | How long they may wait; shorter than the deadline, which counts the wait |
| `REQUESTS_PER_MINUTE` | `60` | Per key |
| `TOKENS_PER_MINUTE` | `0` | Per key, prompt and output together; 0 is no budget |
| `REQUEST_TIMEOUT_SECONDS` | `120` | From a request's arrival to its last byte |
| `BODY_TIMEOUT_SECONDS` | `10` | For the upload of the request |
| `MAX_BODY_BYTES` | `65536` | Larger requests get a 413 |
| `MAX_OUTPUT_TOKENS` | `512` | The most `max_tokens` may ask for |

`GATEWAY_HOST` (`127.0.0.1`, and `0.0.0.0` in the image) and `GATEWAY_PORT` (`8000`) set where it listens;
the chart sets both, to match its probes and Service.

Every response carries an `X-Request-ID`, the client's own if it sent one. The gateway logs one JSON line per
admitted request with that id, the client's name, outcome, time and tokens, and never a prompt, an answer or
a key. One it turned away, with a 401 or a 429 for example, has no line; `llm_rejected_total` counts it by reason.

## Measure inference

```bash
# Record the checkpoint revision from the local Hugging Face cache.
export MODEL_REVISION="$(cat "$HOME/.cache/huggingface/hub/models--mlx-community--Qwen2.5-7B-Instruct-4bit/refs/main")"
# Use the actual engine version reported by your installation.
.venv/bin/python -m scripts.benchmark \
  --backend 'vllm-metal 0.30.0' \
  --requests 12 --concurrency 1 --max-tokens 128 \
  --output benchmarks/mac-concurrency-1.json

.venv/bin/python -m scripts.benchmark \
  --backend 'vllm-metal 0.30.0' \
  --requests 12 --concurrency 4 --max-tokens 128 \
  --output benchmarks/mac-concurrency-4.json
```

Warmup requests are excluded. Token counts come from backend usage fields; missing usage is
recorded as unavailable, never estimated from chunks or words. TTFT means the first non-empty
content/reasoning delta observed by the client. End-to-end throughput includes prompt processing
and queueing; time per output token is the pace after the first token. `--rate 2` sends two requests a
second on average without waiting for answers, which shows overload where `--concurrency` cannot, and
`python -m scripts.compare` sets two reports side by side. Any failed measured request makes the command
exit unsuccessfully while preserving the report.

See [benchmark evidence](benchmarks/README.md) and [measurement methodology](docs/benchmarking.md).
To reproduce a recorded checkpoint, set `MODEL_REVISION` before `make engine`; the startup script
passes it to the engine. An omitted revision follows the model repository's current default branch.

## Monitoring

With Docker Desktop running:

```bash
make observability
```

- Prometheus: <http://127.0.0.1:9090>
- Grafana: <http://127.0.0.1:3000>, provisioned read-only dashboard
- Raw gateway metrics: <http://127.0.0.1:8000/metrics>

[Five alerts](deploy/prometheus/alerts.yaml) cover the gateway down, the model not served, the engine down, over
5% of requests failing, and sustained rejections; `make alerts-check` runs their tests with promtool.

The local stack contains no NVIDIA DCGM metrics. Gateway latency and token throughput are
application measurements, not GPU utilization. Host memory metadata is not a measured GPU
memory trace. See [runbooks](docs/runbooks.md) for connectivity and failure diagnosis.

## Validation

```bash
make check       # Python lint/format/tests and both Helm profiles
docker build -t llm-inference-platform:local .
```

Tests exercise authentication, malformed upstream responses, fragmented SSE, streaming failure,
timeout/cancellation cleanup, concurrent admission, rate limits, request limits, and model
readiness using a deterministic backend. They require no model or GPU. GPU validation is a
separate smoke/benchmark run, recorded in `benchmarks/`.

`requirements-tested.txt` pins the validated gateway/test dependency versions. The native model
runtime is installed separately by Homebrew; its version belongs in every benchmark report.

GitHub Actions runs these checks, starts the local monitoring stack, and installs the Helm chart on a kind
cluster with a [stub engine](scripts/stub_engine.py) in place of the GPU one ([`e2e/kind.sh`](e2e/kind.sh)):
the network policy, a key rotated in place, and an answer that survives a rollout are checked there.

A `v*` tag publishes the gateway image for amd64 and arm64 to `ghcr.io/sunilmehta-si/llm-inference-platform`,
with a provenance attestation, and a release with the packaged chart.

## Kubernetes and NVIDIA deployment

See [deployment instructions](docs/deployment.md). The NVIDIA profile requests one GPU and
uses a model cache PVC and shared-memory volume. This profile needs a Linux GPU cluster with
drivers/device-plugin support and sufficient VRAM; it does not turn local Docker/Kubernetes
into an Apple GPU inference runtime.

The chart's default image is the one its release publishes; for a commit of your own, build it and set
`gateway.image`. NVIDIA execution must be validated on actual NVIDIA hardware before claiming
CUDA performance or production readiness.

## Engineering decisions

- Keep model execution native on macOS; supporting services can run in containers.
- Bound active inference requests and reject excess load with `429` instead of creating an
  unbounded gateway queue. The engine handles scheduling within the admitted workload.
- `MAX_QUEUED` adds a short line, bounded in length and time, for bursts a retry would only move. A
  freed slot goes to the request that waited longest, and a client that hangs up leaves the line.
- Use a single gateway worker/replica for this demo. Admission/rate state is process-local;
  multi-replica operation needs shared enforcement or deliberately partitioned limits.
- Never log prompts, generated content, or API keys in gateway logs or benchmark reports.
- After streaming headers are sent, backend failures are represented by an SSE error and
  `[DONE]`; the original HTTP status cannot then change. Monitor stream outcomes, not only HTTP 200.
- Treat benchmark results as measurements of a documented workload, not production SLAs.

## Observed on the Mac

The initial Qwen2.5 7B 4-bit run on an M5 Pro / 48 GiB Mac completed **24/24 measured requests**.
Aggregate output throughput was **40.29 tokens/s at concurrency 1** and **60.07 tokens/s at
concurrency 4**. Higher concurrency also increased first-token and completion latency; see the
[raw reports and comparison](benchmarks/README.md) before interpreting the throughput improvement.

With forty requests arriving at random, 0.5 a second on average, a gateway without a waiting line refused
three; with `MAX_QUEUED=8` it answered all forty, and the p95 time to first token rose by about half a
second. It did so for [both sets of arrival times](benchmarks/waiting-line.md).

Further discussion: [architecture and tradeoffs](docs/architecture.md).

## Project layout

```text
gateway/                 API, configuration, SSE inspection
scripts/                 startup, smoke test, streaming benchmark
tests/                   deterministic operational regression tests
e2e/                     the chart on a kind cluster, with a stub engine
deploy/compose.yaml      local monitoring
deploy/helm/inference/   Kubernetes deployment profiles
docs/                    architecture, runbooks, deployment, measurement
benchmarks/              reproducible measured evidence
.github/workflows/       validation, and the release of the image and chart
```

## References

- [vLLM-Metal](https://github.com/vllm-project/vllm-metal)
- [Supported Metal model families](https://github.com/vllm-project/vllm-metal/blob/main/docs/supported_models.md)
- [MLX-LM](https://github.com/ml-explore/mlx-lm)
- [vLLM production metrics](https://docs.vllm.ai/en/latest/usage/metrics/)

Code is MIT licensed. Model weights and third-party components retain their own licenses.

## Related projects

Other open-source infrastructure work by [Sunil Mehta](https://github.com/sunilmehta-si):

- [agentic-code-review-tool](https://github.com/sunilmehta-si/agentic-code-review-tool): Scanner-grounded AI code review for the whole pull request: app, infrastructure and AI/agent code.
- [k8s-gpu-scheduler-benchmark](https://github.com/sunilmehta-si/k8s-gpu-scheduler-benchmark): Benchmarks Kubernetes GPU schedulers (default, Kueue, Volcano, KAI) in simulation and on real clusters.
- [ai-devsecops-cicd](https://github.com/sunilmehta-si/ai-devsecops-cicd): Reference DevSecOps pipeline for LLM and AI-agent services: AI security tests, SBOM/AI-BOM, signing, admission policy.
- [jev-inference-router](https://github.com/sunilmehta-si/jev-inference-router): Observable decision routing for local GPU inference, evaluated against rule-based and classifier baselines.
