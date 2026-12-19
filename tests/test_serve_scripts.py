"""make engine: what serve-metal.sh starts, seen through a vllm that prints its arguments."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The bash a Mac runs it with: 3.2 there, newer on Linux.
BASH = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")


def engine_command(tmp_path, **env):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "vllm").write_text('#!/bin/sh\necho "$@"\n')
    (fake / "vllm").chmod(0o755)
    script = ROOT / "scripts/serve-metal.sh"
    run = subprocess.run(
        [BASH, str(script)],
        cwd=tmp_path,  # no .env here
        env={"PATH": f"{fake}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    return run.stdout.split()


@pytest.mark.parametrize("revision", [None, "abc123"])
def test_the_engine_listens_on_loopback_only(tmp_path, revision):
    args = engine_command(tmp_path, **({"MODEL_REVISION": revision} if revision else {}))
    assert args[:2] == ["serve", "mlx-community/Qwen2.5-7B-Instruct-4bit"]
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "8001"
    assert ("--revision" in args) is bool(revision)
    if revision:
        assert args[args.index("--revision") + 1] == revision


def test_the_model_comes_from_model_id(tmp_path):
    assert engine_command(tmp_path, MODEL_ID="org/other")[1] == "org/other"
