"""The benchmark against a gateway with the stub engine behind it, over real sockets."""

import json
import os
import subprocess
import sys
import threading

import pytest
from support import KEY, MODEL
from test_server import running

from scripts.benchmark import arrivals, hardware, per_token, percentile, summarize
from scripts.stub_engine import Engine


def benchmark(url, output, *arguments):
    command = [sys.executable, "-m", "scripts.benchmark", "--url", url, "--model", MODEL]
    command += ["--backend", "stub", "--output", str(output), *arguments]
    env = {**os.environ, "GATEWAY_API_KEY": KEY}
    run = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    return run, json.loads(output.read_text())


def test_percentile_interpolates_and_handles_empty_data():
    assert percentile([], 0.95) is None
    assert percentile([5], 0.95) == 5
    assert percentile([1, 3], 0.5) == 2


def test_arrivals_have_the_rate_asked_for_and_repeat_with_the_seed():
    times = arrivals(5000, 4, seed=1)
    assert times[0] == 0 and times == sorted(times)
    assert 4 == pytest.approx(len(times) / times[-1], rel=0.05)
    assert times == arrivals(5000, 4, seed=1) != arrivals(5000, 4, seed=2)


@pytest.mark.parametrize(
    "line, chip", [("model name\t: AMD EPYC 9334", "AMD EPYC 9334"), ("CPU part\t: 0xd4f", None)]
)
def test_a_linux_machine_is_recorded_with_its_chip_and_memory(tmp_path, monkeypatch, line, chip):
    # Only macOS was asked for them: two different Linux machines with one kernel had the same
    # hardware, so compare took their reports for runs on the same machine.
    info = tmp_path / "cpuinfo"
    info.write_text(f"processor\t: 0\n{line}\nflags\t: fpu\n\nprocessor\t: 1\n{line}\n")
    monkeypatch.setattr("scripts.benchmark.CPUINFO", info)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    pages = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": 2**24}
    monkeypatch.setattr("os.sysconf", pages.__getitem__)
    found = hardware()
    assert found.get("chip") == chip  # an arm64 kernel names none
    assert found["memory_bytes"] == str(2**36)


def test_the_pace_needs_two_tokens():
    assert per_token(1.0, 3.0, 11) == 0.2
    assert per_token(1.0, 3.0, 1) is None and per_token(1.0, 3.0, None) is None


def test_a_stream_that_arrived_at_once_counts_as_a_pace_of_zero():
    def record(pace, tokens=10):
        return {
            "success": True,
            "duration_seconds": 1.0,
            "ttft_seconds": 1.0,
            "completion_tokens": tokens,
            "seconds_per_output_token": pace,
            "end_to_end_tokens_per_second": tokens,
        }

    # Two of three were buffered on the way and arrived whole; the third streamed.
    summary = summarize([record(0.0), record(0.0), record(0.03)], elapsed=1.0)
    assert summary["seconds_per_output_token_p50"] == 0.0
    one_token = summarize([record(None, tokens=1), record(0.03)], elapsed=1.0)
    assert one_token["seconds_per_output_token_p50"] == 0.03


def test_a_closed_loop_run_measures_the_pace_of_the_engine(tmp_path):
    with running(delay=0.02) as (client, _):
        run, report = benchmark(
            str(client.base_url), tmp_path / "r.json", "--requests", "4", "--concurrency", "2"
        )
    assert run.returncode == 0, run.stderr
    assert report["summary"]["successful_requests"] == 4
    assert 0.018 < report["summary"]["seconds_per_output_token_p50"] < 0.06
    assert report["configuration"]["concurrency"] == 2


def test_an_open_loop_run_does_not_wait_and_so_finds_the_limit(tmp_path):
    with running(delay=0.05, max_inflight=1) as (client, _):
        run, report = benchmark(
            str(client.base_url), tmp_path / "r.json", "--requests", "8", "--rate", "50"
        )
    assert run.returncode == 1  # some were refused, which a closed loop of one would never see
    refused = [r for r in report["requests"] if r.get("http_status") == 429]
    assert refused and report["summary"]["failed_requests"] == len(refused)
    configuration = report["configuration"]
    assert configuration["concurrency"] is None and configuration["arrival_rate_per_second"] == 50


@pytest.mark.parametrize("option", ["--rate", "--timeout"])
@pytest.mark.parametrize("value", ["inf", "nan", "0"])
def test_a_number_no_run_can_have_is_refused_before_anything_is_sent(tmp_path, option, value):
    # vLLM's own benchmark takes a rate of inf; here it ended up in the report as Infinity, which
    # is not JSON.
    output = tmp_path / "r.json"
    command = [sys.executable, "-m", "scripts.benchmark", "--model", MODEL, "--backend", "stub"]
    command += ["--url", "http://127.0.0.1:9", "--warmup", "0", "--output", str(output)]
    env = {**os.environ, "GATEWAY_API_KEY": KEY}
    run = subprocess.run([*command, option, value], env=env, capture_output=True, text=True)
    assert run.returncode == 2 and option.strip("-") in run.stderr.splitlines()[-1]
    assert not output.exists()


class Crowded(Engine):
    """The stub engine, with room for a crowd to connect at once, and the most it had running."""

    request_queue_size = 256
    peak = 0

    def count(self, name, change=1):
        super().count(name, change)
        with self.lock:
            self.peak = max(self.peak, self.stats["running"])


@pytest.mark.parametrize("load", [("--concurrency", "130"), ("--rate", "2000")])
def test_more_than_a_hundred_requests_run_at_once_when_asked_for(tmp_path, load):
    # The HTTP client keeps to 100 connections unless told otherwise: the rest waited inside the
    # benchmark, and their wait was reported as the server's.
    engine = Crowded(("127.0.0.1", 0), MODEL, delay=0.1)
    threading.Thread(target=engine.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{engine.server_port}"
        options = ("--requests", "130", "--warmup", "0", *load)
        run, _ = benchmark(url, tmp_path / "r.json", *options)
    finally:
        engine.shutdown()
        engine.server_close()
    assert run.returncode == 0, run.stderr
    assert engine.peak > 100


def test_an_output_that_cannot_be_written_is_refused_before_the_run(tmp_path):
    # It was found out after the last answer, with a traceback in place of the report.
    (tmp_path / "file").write_text("")
    command = [sys.executable, "-m", "scripts.benchmark", "--model", MODEL, "--backend", "stub"]
    command += ["--requests", "1", "--warmup", "0"]
    env = {**os.environ, "GATEWAY_API_KEY": KEY}
    with running() as (client, engine):
        for output in (tmp_path, tmp_path / "file/r.json"):
            arguments = ["--url", str(client.base_url), "--output", str(output)]
            run = subprocess.run([*command, *arguments], env=env, capture_output=True, text=True)
            assert run.returncode == 2 and str(output) in run.stderr.splitlines()[-1], run.stderr
        assert engine.stats["requests"] == 0


def test_no_key_in_the_report(tmp_path):
    with running() as (client, _):
        run, _ = benchmark(str(client.base_url), tmp_path / "r.json", "--requests", "1")
    assert KEY not in run.stdout + run.stderr + (tmp_path / "r.json").read_text()
