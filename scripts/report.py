"""Generate the benchmark comparison from raw JSON, without invented observations."""

import json
from datetime import datetime
from pathlib import Path

from scripts.compare import settings

ROOT = Path(__file__).resolve().parents[1] / "benchmarks"
HEADER = """\
| Concurrency | Successful requests | Aggregate tokens/s | TTFT p50 (ms) | TTFT p95 (ms) \
| Completion p95 (s) |
|---|---|---|---|---|---|
"""

MEASURED = (
    "aggregate_output_tokens_per_second",
    "ttft_p50_seconds",
    "ttft_p95_seconds",
    "latency_p50_seconds",
    "latency_p95_seconds",
)

# Written under two runs only when their numbers show it.
TRADEOFF = """\
four concurrent requests increase aggregate throughput, while individual
requests take longer and first-token tail latency rises. This is a throughput/latency tradeoff,
not an across-the-board performance improvement. """

# Seen at the engine's start and written down by hand: no report holds it, so it is said only of the
# two runs it was noted for.
NOTED_FOR = ["2026-10-06T05:58:33.079283+00:00", "2026-10-06T06:00:15.553790+00:00"]
SETTINGS = """\
Engine settings: context 4096, maximum four sequences, chunked prefill 2048, prefix caching
enabled, and the observed default GPU memory utilization setting of 0.92.
"""
GPU = """\
GPU execution was confirmed by engine startup: MLX `Device(gpu, 0)`, PyTorch `mps`, native
paged-attention Metal kernels, and M5 NAX prefill attention kernels. A `+cpu` package suffix or
CPU-named bookkeeping field in vLLM does not identify this plugin's actual compute backend.

"""
UNKNOWN = "The engine's settings are not in the reports.\n"


def recorded():
    levels = (1, 4)
    names = [f"mac-concurrency-{level}.json" for level in levels]
    reports = [json.loads((ROOT / name).read_text()) for name in names]
    for level, name, report in zip(levels, names, reports, strict=True):
        if report["configuration"]["concurrency"] != level:
            raise SystemExit(f"{name} is not of a run with --concurrency {level}")
        for field in MEASURED:
            if report["summary"][field] is None:
                raise SystemExit(f"{name} has no {field}: no usage reported, or no answer at all")
    for field in ("model", "model_revision", "backend", "hardware"):
        if reports[0][field] != reports[1][field]:
            raise SystemExit(f"Cannot compare runs with different {field}")
    first, second = ({**settings(report), "concurrency": None} for report in reports)
    if first != second:
        raise SystemExit("Cannot compare runs whose configuration differs in more than concurrency")
    return reports


def table(reports) -> str:
    rows = []
    for report in reports:
        summary = report["summary"]
        rows.append(
            f"| {report['configuration']['concurrency']} "
            f"| {summary['successful_requests']}/{report['configuration']['requests']} "
            f"| {summary['aggregate_output_tokens_per_second']:.2f} "
            f"| {summary['ttft_p50_seconds'] * 1000:.1f} "
            f"| {summary['ttft_p95_seconds'] * 1000:.1f} "
            f"| {summary['latency_p95_seconds']:.2f} |"
        )
    return HEADER + "\n".join(rows)


def line_table() -> str:
    """The same 40 arrivals with and without a waiting line, for two seeds."""
    lines = [
        "| Arrivals | `MAX_QUEUED` | Answered | TTFT p50 (ms) | TTFT p95 (ms) | Tokens/s |",
        "|---|---|---|---|---|---|",
    ]
    for seed in (1, 2):
        for queued in (0, 8):
            path = ROOT / f"waiting-line/queued-{queued}-seed-{seed}.json"
            report = json.loads(path.read_text())
            summary = report["summary"]
            lines.append(
                f"| seed {seed} | {queued} "
                f"| {summary['successful_requests']}/{report['configuration']['requests']} "
                f"| {summary['ttft_p50_seconds'] * 1000:.0f} "
                f"| {summary['ttft_p95_seconds'] * 1000:.0f} "
                f"| {summary['aggregate_output_tokens_per_second']:.1f} |"
            )
    return "\n".join(lines)


def chip(hardware) -> str:
    """What ran it; a report from Linux may name only the architecture."""
    return hardware.get("chip") or hardware["architecture"]


def machine(hardware) -> str:
    """The memory, if the report has it, and the system."""
    name, version = hardware["os"].split("-")[:2]
    if "memory_bytes" not in hardware:
        return f"{name} {version}"
    kind = "unified memory" if name == "macOS" else "memory"
    return f"**{round(int(hardware['memory_bytes']) / 2**30)} GiB {kind}** and {name} {version}"


def document(reports) -> str:
    """benchmarks/README.md: what the reports say of themselves is read from them, never typed."""
    hardware, setup = reports[0]["hardware"], reports[0]["configuration"]
    times = [datetime.fromisoformat(report["timestamp_utc"]) for report in reports]
    days = dict.fromkeys(f"{time.day} {time:%B %Y}" for time in times)
    done = sum(report["summary"]["successful_requests"] for report in reports)
    total = sum(report["configuration"]["requests"] for report in reports)
    asked, warmup, limit = (setup[k] for k in ("requests", "warmup_requests", "max_tokens"))
    completed = f"All {total}" if done == total else f"{done} of {total}"
    one, four = (report["summary"] for report in reports)
    more = "aggregate_output_tokens_per_second"
    slower = ("latency_p50_seconds", "latency_p95_seconds", "ttft_p95_seconds")
    tradeoff = four[more] > one[more] and all(four[field] > one[field] for field in slower)
    noted = [report["timestamp_utc"] for report in reports] == NOTED_FOR
    header = f"""# Measured GPU inference on {chip(hardware)}

Recorded on {" and ".join(days)} with {machine(hardware)}.
Engine: `{reports[0]["backend"]}`. Model: `{reports[0]["model"]}`.
Checkpoint revision: `{reports[0]["model_revision"]}`.

![Measured throughput and first-token latency](comparison.png)

"""
    return (
        header
        + table(reports)
        + f"""

Both runs use {asked} measured requests, {warmup} warmup requests, the same four short prompts,
temperature zero, and an output limit of {limit} tokens. {completed} measured requests completed.
"""
        + (SETTINGS if noted else UNKNOWN)
        + "\n**Interpretation:** "
        + (TRADEOFF if tradeoff else "")
        + """The small sample and repeated prompts do not
establish production capacity, an SLA, or cold-start behavior.

"""
        + (GPU if noted else "")
        + """\
Raw observations: [concurrency 1](mac-concurrency-1.json), [concurrency 4](mac-concurrency-4.json).
See [measurement methodology](../docs/benchmarking.md) for metric definitions and limitations.

Recreate the chart after installing the optional reporting dependency:

```bash
.venv/bin/python -m pip install -e '.[report]'
make report
```
"""
    )


def title(reports) -> str:
    """Of the chart: the machine, the model and the engine of the runs."""
    run = reports[0]
    return f"{chip(run['hardware'])} / {run['model'].split('/')[-1]} / {run['backend']}"


def main():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    reports = recorded()
    throughput = [r["summary"]["aggregate_output_tokens_per_second"] for r in reports]
    ttft = [r["summary"]["ttft_p95_seconds"] * 1000 for r in reports]
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.4), layout="constrained")
    fig.patch.set_facecolor("#f5f7fb")
    colors = ["#087f8c", "#7357c6"]
    for ax, values, name, unit in zip(
        axes,
        (throughput, ttft),
        ("Aggregate output throughput", "First-token latency / p95"),
        ("tokens / second", "milliseconds"),
        strict=True,
    ):
        bars = ax.bar(["Concurrency 1", "Concurrency 4"], values, color=colors, width=0.56)
        ax.set_title(name, fontsize=12, loc="left", pad=14)
        ax.set_ylabel(unit)
        ax.set_ylim(0, max(values) * 1.24)
        ax.set_axisbelow(True)
        ax.grid(axis="y", alpha=0.15)
        ax.spines[["top", "right"]].set_visible(False)
        ax.bar_label(bars, labels=[f"{v:.1f}" for v in values], padding=6, fontsize=11)
    fig.suptitle(title(reports), fontsize=15)
    fig.savefig(ROOT / "comparison.png", dpi=180)
    fig.savefig(ROOT / "comparison.svg")
    plt.close(fig)
    (ROOT / "README.md").write_text(document(reports))
    print("Generated benchmark table, PNG, and SVG from the two raw reports")


if __name__ == "__main__":
    main()
