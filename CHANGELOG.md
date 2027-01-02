# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Upgrading
- The gateway profile of the chart needs `gateway.backendUrl`; it used to point at an engine Service that
  profile does not create.
- `gateway.env` refuses the variables the chart sets itself, such as `MAX_INFLIGHT`: use `gateway.maxInflight`.
- With `MAX_QUEUED`, `QUEUE_TIMEOUT_SECONDS` must be shorter than `REQUEST_TIMEOUT_SECONDS`.
- A 404 from the model server is now a 502 and counted as an error, not a 400 refusal.
- A start stops, naming the variable, on a `GATEWAY_API_KEY` or `MODEL_ID` with a space or line ending around it
  (a Secret made from an echo'd file, a `.env` with Windows line endings), an empty `GATEWAY_HOST`, a key in
  `API_KEYS_FILE` outside printable ASCII, and a `BACKEND_URL` whose port is no port.
- Chart: with its own engine, `gateway.model` must be `engine.model` unless `engine.extraArgs` gives a
  `--served-model-name`. `GATEWAY_HOST` and `GATEWAY_PORT` are set by the chart and refused in `gateway.env`.
  A Secret name must be a DNS-1123 name.
- `gateway.env` takes only the variables the gateway reads there (`MAX_QUEUED`, `QUEUE_TIMEOUT_SECONDS`,
  `TOKENS_PER_MINUTE`, `MAX_INFLIGHT_PER_KEY`, `MAX_OUTPUT_TOKENS`, `MAX_BODY_BYTES`, `BODY_TIMEOUT_SECONDS`). A
  misspelt name, `MAX_QUEUE` say, rendered and was read by nothing.
- A start stops on a `GATEWAY_API_KEY` that is also a named client's key in `API_KEYS_FILE` (that client was
  `default` in the log and in its limits), and on a `BACKEND_URL` with a space, tab or line ending in it or with a
  password and no user name.
- A plain (not streamed) request whose client hangs up, or that runs into the deadline, is charged its `max_tokens`
  against `TOKENS_PER_MINUTE`, as the runbook says; it was charged nothing.
- A start stops on a `BACKEND_URL` that the HTTP client cannot use (`http://10.0.0.300`) or that ends in `?` or `#`.
- `make report` refuses two reports whose settings differ in more than concurrency.

### Fixed
- `make engine` stopped at once on macOS's own bash 3.2 unless `MODEL_REVISION` was set.
- A client that hung up before a stream's usage was charged nothing against `TOKENS_PER_MINUTE`; a request that
  ends without a token count is now charged its `max_tokens`.
- A stream passed on the engine's own error message, and then ended with two errors and two `[DONE]`.
- `stream_options` without `stream` was told its prompt did not fit the model's context.
- A body that is not JSON was reported with a character offset as the field.
- A bad `GATEWAY_PORT` was a traceback; `python -m gateway check` now prints the address too.
- `/v1/models` lists `created` and `owned_by`.
- `make key` creates `.env` 0600 from the start, and refuses an example without the key placeholder.
- An empty `GATEWAY_HOST` listened on every interface, where the default keeps the gateway on loopback.
- `GATEWAY_API_KEY` with a trailing newline made every request a 401 without saying why.
- Chart: a number of a million or more in a values file reached the pod as `1e+06`, and the gateway stopped at
  start; a Secret named `0123`, `true` or `null` was not a name to the API server; `gateway.env.GATEWAY_PORT`
  moved the gateway off its probes' port; setting only `engine.model` gave a gateway that was never ready.
- An `API_KEYS_FILE` that was missing or not UTF-8 stopped the start with Python's words, not the variable's name.
- The benchmark left requests whose tokens all arrived at once out of its time-per-token percentiles.
- A caller without the key gets the 401 for a body that is not JSON too. It got the 422 of a known client and was
  counted as `invalid`, not `auth`.
- A body that is not UTF-8, or nested too deep to read, is `invalid_json` and counted. It was FastAPI's own 400,
  which no metric counted.
- A bad `stop` list is told what is wrong with it, with `param` `stop` or `stop.1`; it was told it is no string.
  JSON sent without `Content-Type: application/json` is told which header is missing.
- `llm_requests_total` has every outcome from the start, at 0. A series that first appears at 1 is in no `rate()`,
  so `InferenceRequestFailures` needed one failure more after a start.
- An `API_KEYS_FILE` that starts with a byte order mark, as Windows tools write it, is read.
- A long request was credited the time it ran for after it was charged, so it paid for itself out of a full token
  budget.
- A stream whose headers could not be sent, to a client that does not read, held its slot past the deadline.
- The first token of a reasoning model is seen under vLLM's new name for it, `reasoning`, by the gateway, the
  benchmark and the chat page.
- A body with a number of thousands of digits is `invalid_json`, or a 401 without a key. An engine's answer nested
  too deep to read is a 502; it was a plain-text 500.
- A keys file made readable with chmod, or overwritten by `cp -p`, is reloaded.
- The chat page works with a `MAX_OUTPUT_TOKENS` under 32, and Stop works while the key is being checked.
- `make report` takes the date, the machine and how many requests completed from the reports; they were typed in.
- `scripts.compare` shows a time per token of 0. `scripts.benchmark` refuses `--rate inf` and a `--timeout` that is
  no number.
- Docs: a request that was turned away has no line in the log; `llm_rejected_total` counts it.
- The benchmark held requests back past a hundred at once: the HTTP client's limit of 100 connections made the rest
  wait inside the benchmark, and their wait was reported as the server's time to first token. The recorded runs, at
  concurrency 1 and 4, are not touched by it.
- The API page at `/docs` sends the key: it has an Authorize button. Its `authorization` field was dropped by the
  page, so every request from it was a 401.
- The benchmark refuses an `--output` it cannot write before the run, not after the last answer.
- `scripts.compare` and `make report` take a report from before `--rate` for the same workload as a new one without
  it. A file that is no report is named in one line, `--across` takes the fields as the refusal writes them and
  refuses a name that is no field, and the small-sample note looks at both reports.
- `make report` says that concurrency 4 raises throughput only when the numbers show it, names the run that has no
  throughput, and the chart's title is the model and engine of its runs.
- `temperature` and `stream` may be null, as every other optional field may; they were a 422.
- Chart: the engine starts beside a Service named `vllm`, whose variables set `VLLM_PORT=tcp://...`. vLLM refuses to
  start on that.
- The benchmark records the chip and the memory of a Linux machine too. Two different ones passed for the same
  hardware in `scripts/compare.py`.
- `make report` describes a run on Linux as one, gives engine settings only of the runs they were noted for, and refuses
  a report whose concurrency is not the one its name says.
- `scripts/compare.py` says so when neither report names the model revision; both passed for the same one.
- **The latency histograms reach the deadline.** Time to the first token ended at 30 s and a request's duration at 120 s,
  whatever `REQUEST_TIMEOUT_SECONDS` was, so a p95 of 100 s to the first token was shown as 30 s. Buckets are added up to
  the deadline, and for the wait in line up to `QUEUE_TIMEOUT_SECONDS`; the ones there were stay.
- `llm_rejected_total` has every reason from the start, at zero. A burst refused just after a start was in no `rate()`, and
  `InferenceCapacityRejections` stayed silent.
- With `MAX_QUEUED`, the next request in line is let in after the one before it is charged. The next one of the same key
  passed on a token budget that was already spent.
- A token count in `usage` too large to be one is read as none. It was a 500, and the answer was lost.

## [0.3.0] - 2026-12-16

A key per client, limits for each, errors that say what went wrong, and a chart that is installed and used in CI
instead of only rendered. The chart now runs vLLM v0.34.0.

### Upgrading
- Errors have the OpenAI shape, `{"error": {"message", "type", "param", "code"}}`; they were `{"detail": ...}`.
- An unknown model is a 404 (`model_not_found`). A request the engine refuses is a 400 and a busy engine a 503 with
  `Retry-After`; both were a 502.
- A stream ends with the usage event only if the client asked for it with `stream_options.include_usage`.
- Chart: a network policy lets only the gateway reach the engine. If Prometheus or anything else reads the engine
  directly, add it to `engine.metricsFrom` or set `engine.networkPolicy: false`.
- Chart: a value it does not know stops the install, and `helm uninstall` keeps the volume with the weights.
- `InferenceRequestFailures` fires on a share of failures, over 5% and at least three in ten minutes.

### Security
- vLLM v0.34.0 by digest in the chart. v0.11.0 has 48 advisories on GitHub, two of them critical: remote code
  execution in video processing (GHSA-4r2x-xpjr-7cvv) and a bypass of the API key (GHSA-94f4-hr76-p5j6).
- The engine can ask for a key of its own (`engine.apiKeySecret`, `BACKEND_API_KEY`), drops all capabilities, and
  only the gateway's pods may connect to it.
- An upload must arrive within `BODY_TIMEOUT_SECONDS`. The body is read before the key is checked, so anyone who could
  connect could hold a connection for ever.
- `/readyz`, which needs no key, asks the engine at most once in two seconds.

### Added
- `API_KEYS_FILE`: a named key per client, read again when it changes, so keys rotate without a restart.
- For each key: its own request rate, `TOKENS_PER_MINUTE` and `MAX_INFLIGHT_PER_KEY`.
- `MAX_QUEUED` and `QUEUE_TIMEOUT_SECONDS`: a short first-come line for a slot. Measured on the Mac's GPU: of forty
  requests at random times, three were refused without it and none with it (`benchmarks/waiting-line.md`).
- `max_completion_tokens`, `top_p`, `stop`, `seed`, the two penalties and JSON mode.
- `X-Request-ID` on every response, in the log, and to the engine; one JSON log line per request.
- `python -m gateway` serves, and `python -m gateway check` prints the settings in force without secrets.
- Metrics: time per output token, backend errors by reason, prompt tokens, the line's length and wait, whether the
  model is served, key reloads, and the version. Four dashboard panels and two alerts, all tested.
- Chart: any gateway setting, engine limits, resources, storage class, model revision, a Hugging Face token, a
  liveness probe for the engine, and time for running answers to finish when the gateway is replaced.
- Benchmark: `--rate` for requests that do not wait for each other, time per output token, and
  `python -m scripts.compare`.
- A `v*` tag publishes the image for amd64 and arm64 with an attestation, and the packaged chart.

### Fixed
- A stream message that was not an object, or a JSON answer that was not a completion, was a 500.
- An error event could be glued to half an event and be unreadable; whole events are forwarded now.
- When a client hung up during a JSON request, the engine went on to the end and the slot stayed taken.
- A request without `max_tokens` was refused when `MAX_OUTPUT_TOKENS` was below 128.
- The wait for a slot counts towards `REQUEST_TIMEOUT_SECONDS`.
- The gateway's own log lines never appeared under uvicorn.
- Rejections for size, schema, model and output limit were missing from `llm_rejected_total`.

### Changed
- Prometheus 3.16.0 and Grafana 13.3.2 in the local stack, by digest (were 3.2.1 and 11.6.0).
- CI installs the chart on a kind cluster, starts the local monitoring stack, runs the alert tests and builds the
  arm64 image.

## [0.2.0] - 2026-12-03

Security fixes in the image, a pinned base image, and a CI check of the dependency versions against known
vulnerabilities.

### Security
- certifi 2026.10.23 (was 2026.7.22, which bundles emSign root CAs whose intermediate keys were compromised,
  GHSA-6q48-6c7w-9gw2, critical) and opentelemetry-api 1.45.2 (GHSA-mf5v-w3w3-f6cg, medium). `requirements-tested.txt`
  sets the versions the image installs, so both fixes ship in it.
- CI scans `requirements-tested.txt` with osv-scanner v2.7.1, downloaded by checksum, and fails the build on a known
  vulnerability; it finds none today.

### Changed
- The image starts from `python:3.13-slim` pinned by digest, where every build took whatever the tag pointed at that
  day; `tests/test_dockerfile.py` holds the pin, the non-root user and the install from `requirements-tested.txt`.
- The Helm chart is 0.2.0 and runs image 0.2.0; the chart's templates are unchanged.
- CI checks the chart with Helm v3.22.1 (was v3.17.2, from March 2025).
- Dependency updates, each release at least 14 days old: fastapi, pydantic with pydantic-core, starlette, pytest,
  pytest-asyncio, ruff, pluggy, typing-inspection and iniconfig, and the actions.
- Dependabot waits 14 days after a release before proposing it, security updates excepted, moves pydantic-core only
  with pydantic, and no longer proposes a Python 3.15 base image, which `pyproject.toml` does not support.

### Added
- A CI badge, a security policy and links to related projects.

## [0.1.0] - 2026-10-10

First tagged release.
