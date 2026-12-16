"""/readyz: what it answers, and how much of it reaches the engine."""

import asyncio

import httpx
import pytest
from support import MODEL, aserve, metric, serve

from gateway.app import Fresh


def models(body, status=200):
    return lambda request: httpx.Response(status, json=body)


@pytest.mark.parametrize(
    "handler, status",
    [
        (models({"data": [{"id": MODEL}]}), "ready"),
        (models({"data": [{"id": "other"}]}), "model_unavailable"),
        (models({"data": None}), "model_unavailable"),
        (models(["odd"]), "model_unavailable"),
        (models({}, 500), "backend_unavailable"),
        (lambda request: httpx.Response(200, text="<html>"), "backend_unavailable"),
    ],
)
def test_ready_only_when_the_engine_serves_the_model(handler, status):
    with serve(handler) as c:
        response = c.get("/readyz")
        assert response.json()["status"] == status
        assert response.status_code == (200 if status == "ready" else 503)
        assert metric(c, "llm_model_ready") == (status == "ready")


async def test_a_flood_of_probes_is_one_question_to_the_engine():
    asked = []

    async def slow(request):
        asked.append(request.url.path)
        await asyncio.sleep(0.02)
        return httpx.Response(200, json={"data": [{"id": MODEL}]})

    async with aserve(slow) as c:
        answers = await asyncio.gather(*(c.get("/readyz") for _ in range(50)))
        assert {answer.status_code for answer in answers} == {200}
        assert asked == ["/v1/models"]


async def test_an_answer_is_asked_again_once_it_is_old():
    now, asked = [0.0], []

    async def ask():
        asked.append(now[0])
        return len(asked)

    fresh = Fresh(ask, seconds=2, clock=lambda: now[0])
    got = []
    for now[0] in (0.0, 1.9, 2.0, 3.0, 4.0):
        got.append(await fresh.get())
    assert got == [1, 1, 2, 2, 3]
