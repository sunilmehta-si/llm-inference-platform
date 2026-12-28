"""The gateway as it runs: uvicorn, real sockets, and the stub engine behind it."""

import json
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn
from support import HEADERS, MODEL, PAYLOAD, STREAM, metric, settings

from gateway.app import create_app
from scripts.stub_engine import Engine


@contextmanager
def running(delay=0.0, repeat=1, engine_key=None, **changes):
    engine = Engine(("127.0.0.1", 0), MODEL, delay, engine_key, repeat)
    threading.Thread(target=engine.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{engine.server_port}"
    app = create_app(settings(backend_url=url, **changes))
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    until(lambda: server.started)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            yield client, engine
    finally:
        server.should_exit = True
        thread.join(5)
        engine.shutdown()


def until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "still not true after waiting"
        time.sleep(0.01)


def raw_request(client, *bodies):
    """Send chat requests on a bare socket and return it, to read or drop as the test likes."""
    connection = socket.create_connection((client.base_url.host, client.base_url.port))
    for body in bodies:
        data = json.dumps(body).encode()
        head = (
            "POST /v1/chat/completions HTTP/1.1\r\nHost: gateway\r\n"
            f"Authorization: {HEADERS['Authorization']}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n"
        )
        connection.sendall(head.encode() + data)
    return connection


def test_answers_over_http_plain_and_streamed():
    with running() as (client, engine):
        assert client.get("/readyz").status_code == 200
        plain = client.post("/v1/chat/completions", json=PAYLOAD, headers=HEADERS).json()
        assert plain["choices"][0]["message"]["content"] == "Answer to: hello"
        text = client.post("/v1/chat/completions", json=STREAM, headers=HEADERS).text
        assert text.endswith("data: [DONE]\n\n")
        assert engine.stats == {"requests": 2, "running": 0, "abandoned": 0}


@pytest.mark.parametrize("body", [STREAM, PAYLOAD])
def test_clients_that_leave_free_their_slots_and_stop_the_model(body):
    long = {**body, "messages": [{"role": "user", "content": "word " * 400}]}
    with running(delay=0.02, max_inflight=2) as (client, engine):
        for _ in range(3):
            pair = [raw_request(client, long) for _ in range(2)]
            until(lambda: metric(client, "llm_inflight") == 2)
            for connection in pair:
                connection.close()
            until(lambda: metric(client, "llm_inflight") == 0)
        until(lambda: engine.stats["running"] == 0)
        assert metric(client, 'llm_requests_total{outcome="cancelled"}') == 6


def test_a_burst_waits_in_line_and_a_client_that_leaves_gives_up_its_place():
    words = {**PAYLOAD, "messages": [{"role": "user", "content": "word " * 10}]}
    with running(delay=0.02, max_inflight=1, max_queued=3) as (client, engine):
        burst = [raw_request(client, words) for _ in range(4)]
        until(lambda: metric(client, "llm_queued") == 3)
        assert client.post("/v1/chat/completions", json=words, headers=HEADERS).status_code == 429
        burst.pop().close()
        until(lambda: metric(client, 'llm_rejected_total{reason="left_queue"}') == 1)
        assert all(c.recv(64).startswith(b"HTTP/1.1 200") for c in burst)
        until(lambda: metric(client, "llm_inflight") == 0)
        assert engine.stats["requests"] == 3 and metric(client, "llm_queued") == 0


def test_a_client_that_stops_reading_loses_its_slot_at_the_deadline():
    big = {**STREAM, "messages": [{"role": "user", "content": "x" * 30000}], "max_tokens": 2000}
    limits = {"max_output_tokens": 2000, "request_timeout": 1}
    with running(repeat=600, **limits) as (client, engine):  # about 18 MB, past any socket buffer
        connection = raw_request(client, big)
        until(lambda: metric(client, "llm_inflight") == 1)
        until(lambda: metric(client, "llm_inflight") == 0)
        until(lambda: engine.stats["running"] == 0)
        assert metric(client, 'llm_requests_total{outcome="cancelled"}') == 1
        connection.close()


def test_a_stream_whose_headers_cannot_be_sent_loses_its_slot_at_the_deadline_too():
    # A second request behind an answer the client never reads: the first one fills the buffers, so
    # the stream did not begin, and with it neither the deadline nor the code that frees the slot.
    big = {**PAYLOAD, "messages": [{"role": "user", "content": "x" * 30000}], "max_tokens": 2000}
    with running(repeat=600, max_output_tokens=2000, request_timeout=1) as (client, engine):
        connection = raw_request(client, big, STREAM)
        until(lambda: engine.stats["requests"] == 2)
        assert metric(client, "llm_inflight") == 1
        until(lambda: metric(client, "llm_inflight") == 0, seconds=3)
        assert metric(client, 'llm_requests_total{outcome="cancelled"}') == 1
        connection.close()


def test_a_body_that_never_finishes_is_cut_off_before_the_key_is_checked():
    with running(body_timeout=0.2) as (client, _):
        connection = socket.create_connection((client.base_url.host, client.base_url.port))
        connection.settimeout(5)
        head = b"POST /v1/chat/completions HTTP/1.1\r\nHost: g\r\nContent-Length: 1000\r\n\r\n"
        connection.sendall(head + b"{")
        answer = b""
        while data := connection.recv(4096):  # ends only if the gateway closes the connection
            answer += data
        assert answer.startswith(b"HTTP/1.1 408") and b"body_timeout" in answer
        assert metric(client, 'llm_rejected_total{reason="body_timeout"}') == 1


def test_the_engine_gets_its_own_key_and_never_the_clients():
    with running(engine_key="engine-secret", backend_api_key="engine-secret") as (client, _):
        assert client.get("/readyz").status_code == 200
        answer = client.post("/v1/chat/completions", json=PAYLOAD, headers=HEADERS)
        assert answer.status_code == 200
    with running(engine_key="engine-secret") as (client, _):
        assert client.get("/readyz").json() == {"status": "backend_unavailable"}
        answer = client.post("/v1/chat/completions", json=PAYLOAD, headers=HEADERS)
        assert answer.status_code == 502  # the gateway's mistake, not a 401 for the client
