"""scripts/compare.py on the two recorded reports."""

import copy
import json
import subprocess
import sys

from scripts.compare import compare, differences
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


def test_a_pace_of_zero_is_compared_not_left_out():
    # Every token at once, as behind a proxy that buffers the stream: a measurement, not a gap.
    name = "seconds_per_output_token_p50"
    before, after = recorded()[0], recorded()[0]

    def row(old, new):
        before["summary"][name], after["summary"][name] = old, new
        return [line for line in compare(before, after).splitlines() if "per output token" in line]

    title = "| Time per output token p50 (ms) "
    assert row(0.0, 0.03) == [title + "| 0.0 | 30.0 | worse |"]
    assert row(0.03, 0.0) == [title + "| 30.0 | 0.0 | -100.0% better |"]
    assert row(0.0, 0.0) == [title + "| 0.0 | 0.0 | same |"]
    assert row(None, 0.03) == row(0.03, None) == []


def test_a_report_from_before_a_setting_existed_is_of_the_same_workload():
    # The recorded reports are from before --rate: a closed-loop run made today has its two fields
    # too, as null, and was refused as another workload.
    before, after = recorded()[0], recorded()[0]
    after["configuration"] |= {"arrival_rate_per_second": None, "arrival_seed": None}
    assert differences(before, after) == differences(after, before) == []
    after["configuration"]["arrival_rate_per_second"] = 2
    assert differences(before, after) == ["configuration"]


def test_one_new_recording_is_reported_with_an_old_one(tmp_path, monkeypatch):
    one, four = recorded()
    four["configuration"] |= {"arrival_rate_per_second": None, "arrival_seed": None}
    for name, report in (("1", one), ("4", four)):
        (tmp_path / f"mac-concurrency-{name}.json").write_text(json.dumps(report))
    monkeypatch.setattr("scripts.report.ROOT", tmp_path)
    assert recorded() == [one, four]


def test_what_the_refusal_names_can_be_given_to_across_as_it_is_written(tmp_path):
    other = recorded()[1]
    path = tmp_path / "other.json"
    path.write_text(json.dumps({**other, "backend": "vllm 0.34.0"}))
    refused = command(PATHS[0], str(path)).stderr
    names = refused.split("differ in ")[1].split(";")[0]
    done = command(PATHS[0], str(path), "--across", names)
    assert done.returncode == 0 and "| Output tokens/s |" in done.stdout, done.stderr


def test_across_with_a_name_that_is_no_field_is_told_so():
    run = command(*PATHS, "--across", "configuration,harware")
    assert run.returncode == 2
    assert "harware" in run.stderr and "model_revision" in run.stderr.splitlines()[-1]


def test_a_file_that_is_no_report_is_named_in_one_line(tmp_path):
    unfinished = {**recorded()[0], "summary": {}}
    for content in (None, b"", b'{"model": ', b"\xff\xfe", b"[]", b"{}", json.dumps(unfinished)):
        path = tmp_path / "after.json"
        path.unlink(missing_ok=True)
        if content is not None:
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
        for order in ([PATHS[0], str(path)], [str(path), PATHS[0]]):
            run = command(*order, "--across", "model,model_revision,backend,hardware,configuration")
            assert run.returncode == 1 and run.stdout == ""
            assert run.stderr.count("\n") == 1 and str(path) in run.stderr, run.stderr


def test_the_small_sample_is_pointed_out_whichever_report_it_is(tmp_path):
    large = recorded()[0]
    large["configuration"]["requests"] = large["summary"]["successful_requests"] = 400
    path = tmp_path / "large.json"
    path.write_text(json.dumps(large))
    note = "A few requests from one run"
    across = ("--across", "configuration")
    assert note in command(PATHS[0], str(path), *across).stdout
    assert note in command(str(path), PATHS[0], *across).stdout
    assert note not in command(str(path), str(path)).stdout


def test_two_runs_of_a_model_with_no_revision_named_are_not_called_the_same(tmp_path):
    # "unrecorded" on both sides passed for one revision, and an empty MODEL_REVISION for a name.
    report, path = recorded()[0], tmp_path / "r.json"
    note = "Neither report names the model revision"
    for unknown in ("unrecorded", "", None):
        path.write_text(json.dumps(report | {"model_revision": unknown}))
        done = command(str(path), str(path))
        assert done.returncode == 0 and note in done.stdout, repr(unknown)
    assert note not in command(PATHS[0], PATHS[0]).stdout
    refused = command(PATHS[0], str(path))
    assert refused.returncode == 1 and "differ in model_revision" in refused.stderr
