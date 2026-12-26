"""python -m gateway: the settings check, start-up errors, and a shutdown that loses nothing."""

import os
import signal
import socket
import subprocess
import sys
import threading

import httpx
import pytest
from support import HEADERS, KEY, MODEL, PAYLOAD, STREAM
from test_server import until

from scripts.stub_engine import Engine


def gateway(*arguments, **env):
    clean = {k: v for k, v in os.environ.items() if k in ("PATH", "PYTHONPATH", "HOME")}
    command = [sys.executable, "-m", "gateway", *arguments]
    pipes = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
    return subprocess.Popen(command, env={**clean, **env}, **pipes)


def test_check_prints_every_setting_and_no_secret():
    run = gateway("check", GATEWAY_API_KEY=KEY, BACKEND_API_KEY="engine-secret", MAX_INFLIGHT="9")
    out, err = run.communicate(timeout=20)
    assert run.returncode == 0, err
    assert "clients: default" in out and "MAX_INFLIGHT=9" in out and "GATEWAY_API_KEY=(set)" in out
    assert "GATEWAY_HOST=127.0.0.1" in out and "GATEWAY_PORT=8000" in out
    assert KEY not in out + err and "engine-secret" not in out + err


@pytest.mark.parametrize(
    "env, problem",
    [
        ({}, "gateway: Set GATEWAY_API_KEY or API_KEYS_FILE"),
        ({"GATEWAY_API_KEY": KEY, "MAX_INFLIGHT": "x"}, "gateway: MAX_INFLIGHT must be a whole"),
        ({"API_KEYS_FILE": "/no/such/file"}, "gateway: API_KEYS_FILE /no/such/file: No such file"),
        ({"API_KEYS_FILE": "/"}, "gateway: API_KEYS_FILE /: Is a directory"),
        ({"GATEWAY_API_KEY": KEY, "GATEWAY_PORT": "http"}, "gateway: GATEWAY_PORT must be a port"),
        ({"GATEWAY_API_KEY": KEY, "GATEWAY_PORT": "70000"}, "gateway: GATEWAY_PORT must be a port"),
        ({"GATEWAY_API_KEY": KEY, "GATEWAY_PORT": "0"}, "gateway: GATEWAY_PORT must be a port"),
        ({"GATEWAY_API_KEY": KEY, "GATEWAY_HOST": ""}, "gateway: GATEWAY_HOST is empty"),
        ({"GATEWAY_API_KEY": KEY, "GATEWAY_HOST": " "}, "gateway: GATEWAY_HOST is empty"),
        # a .env with Windows line endings: the check passed, and the start was a traceback
        ({"GATEWAY_API_KEY": KEY, "BACKEND_URL": "http://engine:8001\r"}, "gateway: BACKEND_URL"),
    ],
)
def test_a_bad_setting_is_one_line_not_a_traceback(env, problem):
    run = gateway(**env)
    _, err = run.communicate(timeout=20)
    assert run.returncode == 1 and problem in err and err.count("\n") == 1


def test_sigterm_lets_a_stream_finish():
    engine = Engine(("127.0.0.1", 0), MODEL, delay=0.05)
    threading.Thread(target=engine.serve_forever, daemon=True).start()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    run = gateway(
        GATEWAY_API_KEY=KEY,
        MODEL_ID=MODEL,
        BACKEND_URL=f"http://127.0.0.1:{engine.server_port}",
        GATEWAY_PORT=str(port),
    )

    def up():
        try:
            return httpx.get(f"http://127.0.0.1:{port}/healthz", trust_env=False).is_success
        except httpx.ConnectError:
            return False

    until(up, 20)
    url = f"http://127.0.0.1:{port}/v1/chat/completions"
    body = {**STREAM, "messages": [{"role": "user", "content": "word " * 20}]}
    with httpx.stream("POST", url, json=body, headers=HEADERS, trust_env=False) as response:
        chunks = response.iter_text()
        text = next(chunks)
        run.send_signal(signal.SIGTERM)
        text += "".join(chunks)
    assert text.endswith("data: [DONE]\n\n") and text.count("word") == 20
    _, err = run.communicate(timeout=10)
    assert '"outcome": "success"' in err
    with pytest.raises(httpx.ConnectError):
        httpx.post(url, json=PAYLOAD, headers=HEADERS, trust_env=False)
    engine.shutdown()
