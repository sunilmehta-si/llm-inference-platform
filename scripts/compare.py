"""Compare two benchmark reports: python -m scripts.compare before.json after.json

Prints a Markdown table. Reports of another model, machine or workload are refused unless that is
what is being compared: --across backend,hardware
"""

import argparse
import json
import sys
from pathlib import Path

# Summary field, its name, how to show it, and whether more of it is better.
MEASURES = (
    ("aggregate_output_tokens_per_second", "Output tokens/s", 1, 2, True),
    ("ttft_p50_seconds", "TTFT p50 (ms)", 1000, 1, False),
    ("ttft_p95_seconds", "TTFT p95 (ms)", 1000, 1, False),
    ("seconds_per_output_token_p50", "Time per output token p50 (ms)", 1000, 1, False),
    ("latency_p95_seconds", "Completion p95 (s)", 1, 2, False),
)
SAME = ("model", "model_revision", "backend", "hardware", "configuration")


def settings(report) -> dict:
    """What was asked of a run. A setting that is null is left out: it was not in use, and a report
    from before it existed does not name it."""
    asked = report.get("configuration", {})
    return {name: value for name, value in asked.items() if value is not None}


def load(path: Path) -> dict:
    """A report of scripts.benchmark, or one line on why the file is not one."""
    try:
        report = json.loads(path.read_bytes())
    except OSError as error:
        sys.exit(f"{path}: {error.strerror or error}")
    except (ValueError, RecursionError):
        sys.exit(f"{path} is not JSON")
    try:
        report["summary"]["successful_requests"], report["configuration"]["requests"]
    except (KeyError, TypeError):
        sys.exit(f"{path} is not a report of scripts.benchmark")
    return report


def differences(before, after):
    ran = [{**report, "configuration": settings(report)} for report in (before, after)]
    return [field for field in SAME if ran[0].get(field) != ran[1].get(field)]


def named(report) -> bool:
    """Whether the report says which revision of the model ran; the benchmark's default does not."""
    return report.get("model_revision") not in (None, "", "unrecorded")


def compare(before, after) -> str:
    lines = ["| Measure | Before | After | Change |", "|---|---|---|---|"]
    ok = "successful_requests"
    done = [f"{r['summary'][ok]}/{r['configuration']['requests']}" for r in (before, after)]
    lines.append(f"| Successful requests | {done[0]} | {done[1]} | |")
    for field, name, scale, digits, more_is_better in MEASURES:
        old, new = before["summary"].get(field), after["summary"].get(field)
        if old is None or new is None:  # not measured by an older version, or no usage reported
            continue
        word = "better" if (new > old) == more_is_better else "worse"
        if old:
            change = (new - old) / old
            verdict = f"{change:+.1%} {word}" if abs(change) >= 0.0005 else "same"
        else:  # no share of nothing can be named
            verdict = word if new else "same"
        lines.append(
            f"| {name} | {old * scale:.{digits}f} | {new * scale:.{digits}f} | {verdict} |"
        )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--across", default="", help="fields that may differ: " + ",".join(SAME))
    args = parser.parse_args()
    across = {name.strip() for name in args.across.split(",")} - {""}
    if unknown := across - set(SAME):
        parser.error(f"--across {', '.join(sorted(unknown))}: the fields are {', '.join(SAME)}")
    before, after = load(args.before), load(args.after)
    unexpected = set(differences(before, after)) - across
    if unexpected:
        sys.exit(
            f"The reports differ in {', '.join(sorted(unexpected))}; "
            "name these in --across if that is the comparison"
        )
    print(compare(before, after))
    if not any(named(report) for report in (before, after)):
        print("\nNeither report names the model revision (--model-revision): it may have changed.")
    if min(report["configuration"]["requests"] for report in (before, after)) < 100:
        print("\nA few requests from one run: repeat both before trusting a small change.")


if __name__ == "__main__":
    main()
