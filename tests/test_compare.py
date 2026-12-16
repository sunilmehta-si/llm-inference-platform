"""scripts/compare.py on the two recorded reports."""

import copy
import json
import subprocess
import sys

from scripts.compare import compare
from scripts.report import ROOT, recorded

PATHS = [str(ROOT / f"mac-concurrency-{n}.json") for n in (1, 4)]


def command(*arguments):
    run = [sys.executable, "-m", "scripts.compare", *arguments]
    return subprocess.run(run, capture_output=True, text=True)


def test_two_levels_of_concurrency_are_compared_only_when_asked_for():
    refused = command(*PATHS)
    assert refused.returncode == 1 and "differ in configuration" in refused.stderr
    done = command(*PATHS, "--across", "configuration")
    assert "| Output tokens/s | 40.29 | 60.07 | +49.1% better |" in done.stdout
    assert "| TTFT p95 (ms) | 141.1 | 2933.2 |" in done.stdout and "worse" in done.stdout
    assert "Time per output token" not in done.stdout  # these reports are from before it


def test_lower_is_better_for_time(tmp_path):
    before = recorded()[0]
    after = copy.deepcopy(before)
    after["summary"]["ttft_p50_seconds"] /= 2
    table = compare(before, after)
    assert "-50.0% better" in table and table.count("same") == 3
    path = tmp_path / "after.json"
    path.write_text(json.dumps({**after, "hardware": {}}))
    assert "differ in hardware" in command(PATHS[0], str(path)).stderr
