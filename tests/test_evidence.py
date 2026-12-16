"""The measured numbers in the documents are the ones in the raw reports."""

import json
from pathlib import Path

from scripts.report import ROOT as BENCHMARKS
from scripts.report import line_table, recorded, table

ROOT = Path(__file__).resolve().parents[1]


def test_the_published_table_is_generated_from_the_raw_reports():
    assert table(recorded()) in (ROOT / "benchmarks/README.md").read_text()


def test_the_readme_quotes_the_raw_reports():
    readme = " ".join((ROOT / "README.md").read_text().split())
    one, four = (report["summary"] for report in recorded())
    done = one["successful_requests"] + four["successful_requests"]
    assert f"**{done}/24 measured requests**" in readme
    for summary, level in ((one, 1), (four, 4)):
        rate = summary["aggregate_output_tokens_per_second"]
        assert f"**{rate:.2f} tokens/s at concurrency {level}**" in readme


def test_each_summary_follows_from_its_requests():
    for report in recorded():
        counts = [r["completion_tokens"] for r in report["requests"]]
        rate = sum(counts) / report["summary"]["wall_seconds"]
        assert abs(rate - report["summary"]["aggregate_output_tokens_per_second"]) < 1e-9


def test_what_is_said_of_the_waiting_line_is_in_its_reports():
    assert line_table() in (BENCHMARKS / "waiting-line.md").read_text()
    for seed in (1, 2):
        without, line = (
            json.loads((BENCHMARKS / f"waiting-line/queued-{q}-seed-{seed}.json").read_text())
            for q in (0, 8)
        )
        refused = [r for r in without["requests"] if r.get("http_status") == 429]
        assert len(refused) == without["summary"]["failed_requests"] == 3
        assert line["summary"]["successful_requests"] == 40
        rise = line["summary"]["ttft_p95_seconds"] - without["summary"]["ttft_p95_seconds"]
        assert 0.4 < rise < 0.6  # "about half a second"
        for field in ("configuration", "hardware", "backend", "model_revision"):
            assert without[field] == line[field]
