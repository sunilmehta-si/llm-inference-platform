"""make key: a private .env with a generated key, never shown, never overwritten."""

import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def make_key(folder):
    script = ROOT / "scripts/init_env.py"
    return subprocess.run([sys.executable, script], cwd=folder, capture_output=True, text=True)


def test_the_key_is_generated_private_and_not_printed(tmp_path):
    shutil.copy(ROOT / ".env.example", tmp_path)
    run = make_key(tmp_path)
    assert run.returncode == 0, run.stderr
    env = tmp_path / ".env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    (key,) = re.findall(r"^GATEWAY_API_KEY=(.+)$", env.read_text(), re.M)
    assert len(key) >= 24 and not key.startswith("replace-with-")
    assert key not in run.stdout + run.stderr


def test_an_existing_env_is_left_as_it_is(tmp_path):
    shutil.copy(ROOT / ".env.example", tmp_path)
    (tmp_path / ".env").write_text("GATEWAY_API_KEY=mine\n")
    run = make_key(tmp_path)
    assert run.returncode == 1 and "left unchanged" in run.stderr
    assert (tmp_path / ".env").read_text() == "GATEWAY_API_KEY=mine\n"


def test_an_example_without_the_placeholder_makes_no_env(tmp_path):
    (tmp_path / ".env.example").write_text("GATEWAY_API_KEY=\n")
    run = make_key(tmp_path)
    assert run.returncode == 1 and not (tmp_path / ".env").exists()
