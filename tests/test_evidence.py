"""The measured numbers in the documents are the ones in the raw reports."""

import json
from pathlib import Path

import pytest

from scripts.report import ROOT as BENCHMARKS
from scripts.report import document, line_table, recorded, title

ROOT = Path(__file__).resolve().parents[1]


def test_the_published_page_is_generated_from_the_raw_reports():
    assert document(recorded()) == (ROOT / "benchmarks/README.md").read_text()


def test_a_new_recording_is_not_described_as_the_first_one():
    # make report wrote the date, the machine and "All 24 measured requests completed" of the run
    # of October over the numbers of whatever run it was given.
    one, four = recorded()
    four["timestamp_utc"] = "2027-01-02T03:04:05+00:00"
    four["summary"]["successful_requests"] = 9
    for report in (one, four):
        report["hardware"] |= {"os": "macOS-28.1-arm64", "chip": "Apple M7", "memory_bytes": 2**36}
        report["configuration"]["max_tokens"] = 256
    text = document([one, four])
    assert text.startswith("# Measured GPU inference on Apple M7\n")
    assert (
        "on 6 October 2026 and 2 January 2027 with **64 GiB unified memory** and macOS 28.1."
        in text
    )
    assert "limit of 256 tokens. 21 of 24 measured requests completed." in text


def test_a_conclusion_the_new_numbers_do_not_bear_out_is_not_drawn():
    # "Four concurrent requests increase aggregate throughput" was written under any two runs.
    reports = recorded()
    claim = "four concurrent requests increase aggregate throughput"
    assert claim in document(reports)
    for field in (
        "aggregate_output_tokens_per_second",
        "latency_p50_seconds",
        "latency_p95_seconds",
        "ttft_p95_seconds",
    ):
        one, four = recorded()
        four["summary"][field] = one["summary"][field]
        text = document([one, four])
        assert claim not in text and "tradeoff" not in text, field
        assert "do not\nestablish production capacity" in text


def test_a_run_without_token_counts_is_refused_by_name(tmp_path, monkeypatch):
    # An engine that reports no usage gives a null throughput, and a run with no answer no times.
    one, four = recorded()
    monkeypatch.setattr("scripts.report.ROOT", tmp_path)
    for field in ("aggregate_output_tokens_per_second", "ttft_p95_seconds"):
        four["summary"][field] = None
        for name, report in (("1", one), ("4", four)):
            (tmp_path / f"mac-concurrency-{name}.json").write_text(json.dumps(report))
        with pytest.raises(SystemExit, match=f"mac-concurrency-4.json has no {field}"):
            recorded()
        four["summary"][field] = 1.0


def test_the_chart_names_the_model_and_the_engine_that_ran():
    # Its title said Qwen2.5 7B on vLLM-Metal, whatever the two reports were of.
    assert (
        title(recorded())
        == "Apple M5 Pro / Qwen2.5-7B-Instruct-4bit / vllm-metal 0.30.0 / vLLM 0.30.0"
    )
    reports = recorded()
    for report in reports:
        report |= {"model": "meta-llama/Llama-3.1-8B-Instruct", "backend": "vLLM 0.34.0"}
    assert title(reports) == "Apple M5 Pro / Llama-3.1-8B-Instruct / vLLM 0.34.0"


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


def linux(report, **hardware):
    system = "Linux-6.8.0-45-generic-x86_64-with-glibc2.39"
    return report | {"hardware": {"os": system, "architecture": "x86_64", **hardware}}


def test_a_run_on_linux_is_not_described_as_one_on_a_mac():
    # "macOS 6.8.0" and "unified memory", or a KeyError when the report names no chip or memory.
    named = {"chip": "AMD EPYC 9334", "memory_bytes": "134217728000"}
    text = document([linux(report, **named) for report in recorded()])
    assert text.startswith("# Measured GPU inference on AMD EPYC 9334\n")
    assert "with **125 GiB memory** and Linux 6.8.0.\n" in text
    assert "macOS" not in text and "unified" not in text
    bare = [linux(report) for report in recorded()]
    assert document(bare).startswith("# Measured GPU inference on x86_64\n")
    assert "on 6 October 2026 with Linux 6.8.0.\n" in document(bare)
    assert title(bare).startswith("x86_64 / Qwen2.5-7B-Instruct-4bit / ")


def test_what_was_noted_of_the_engine_of_one_recording_is_not_said_of_another():
    # Its settings and the GPU kernels it named at its start are in no report; the page gave those
    # of the run of October for whatever engine and settings the runs had used.
    noted = ("Engine settings: context 4096", "`Device(gpu, 0)`", "NAX prefill")
    assert all(part in document(recorded()) for part in noted)
    for changed in (0, 1):
        reports = recorded()
        reports[changed]["timestamp_utc"] = "2027-01-02T03:04:05+00:00"
        text = document(reports)
        assert not any(part in text for part in noted)
        assert "The engine's settings are not in the reports" in text
        assert "**Interpretation:** " in text and "\n\n\n" not in text


def test_a_report_of_another_load_than_its_name_says_is_refused(tmp_path, monkeypatch):
    # Recorded without --concurrency 4 it is a second run of one at a time: the chart called it
    # "Concurrency 4", and the page could draw its conclusion on four concurrent requests from it.
    monkeypatch.setattr("scripts.report.ROOT", tmp_path)
    reports = {1: recorded_as(1), 4: recorded_as(4)}
    for load in (1, None):  # None is what a run with --rate has
        reports[4]["configuration"]["concurrency"] = load
        for name, report in reports.items():
            (tmp_path / f"mac-concurrency-{name}.json").write_text(json.dumps(report))
        with pytest.raises(SystemExit, match="mac-concurrency-4.json is not of a run with"):
            recorded()


def recorded_as(name):
    return json.loads((ROOT / f"benchmarks/mac-concurrency-{name}.json").read_text())
