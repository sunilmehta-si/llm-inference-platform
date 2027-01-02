"""Who may start a request now, and when a refused one may come back."""

import asyncio
import time

import httpx
import pytest
from support import HEADERS, HELLO, PAYLOAD, STREAM, aserve, backend, chat, metric, serve, sse
from test_server import raw_request, running, until

from gateway.admission import Admission, Rejected


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def refusal(admission, *args):
    with pytest.raises(Rejected) as caught:
        admission.enter(*args)
    return caught.value.reason, caught.value.retry_after


def test_capacity_is_bounded_and_returned():
    admission = Admission(max_inflight=2, per_minute=600, clock=Clock())
    admission.enter()
    admission.enter()
    assert refusal(admission) == ("capacity", 1)
    admission.leave()
    admission.enter()
    assert admission.active == 2


def test_the_rate_refills_with_time_and_says_when():
    clock = Clock()
    admission = Admission(max_inflight=100, per_minute=6, clock=clock)
    for _ in range(6):
        admission.enter()
    assert refusal(admission) == ("rate", 10)
    clock.now += 4
    assert refusal(admission) == ("rate", 6)
    clock.now += 6
    admission.enter()
    assert refusal(admission)[0] == "rate"
    clock.now += 3600  # an idle hour saves up one minute's worth, no more
    for _ in range(6):
        admission.enter()
    assert refusal(admission)[0] == "rate"


def test_a_request_refused_for_capacity_costs_no_rate():
    admission = Admission(max_inflight=1, per_minute=2, clock=Clock())
    admission.enter()
    for _ in range(5):
        assert refusal(admission)[0] == "capacity"
    admission.leave()
    admission.enter()


def test_one_client_at_its_rate_does_not_slow_another():
    admission = Admission(max_inflight=100, per_minute=2, clock=Clock())
    admission.enter("shop")
    admission.enter("shop")
    assert refusal(admission, "shop")[0] == "rate"
    admission.enter("search")


def test_one_client_cannot_take_every_slot():
    admission = Admission(max_inflight=3, per_minute=600, per_client=2, clock=Clock())
    admission.enter("shop")
    admission.enter("shop")
    assert refusal(admission, "shop")[0] == "client_capacity"
    admission.enter("search")
    assert refusal(admission, "search")[0] == "capacity"
    admission.leave("shop")
    admission.enter("shop")
    assert admission.active == 3


def test_the_share_is_enforced_over_http(tmp_path):
    path = tmp_path / "keys"
    path.write_text("shop:" + "a" * 24)
    with serve(api_keys_file=str(path), requests_per_minute=1) as c:
        shop = {"Authorization": "Bearer " + "a" * 24}
        assert [chat(c, headers=h).status_code for h in (shop, shop, HEADERS)] == [200, 429, 200]


def test_a_token_budget_is_charged_afterwards_and_waited_out():
    clock = Clock()
    admission = Admission(max_inflight=100, per_minute=600, tokens=60, clock=clock)
    admission.enter("shop")
    admission.spend("shop", 90)  # 30 over: allowed, then owed
    assert refusal(admission, "shop") == ("tokens", 31)
    admission.enter("search")
    clock.now += 30
    assert refusal(admission, "shop") == ("tokens", 1)
    clock.now += 1
    admission.enter("shop")


def test_a_long_request_is_charged_to_a_budget_that_was_already_full():
    # The minute it ran for was credited after its cost was taken off, so the budget it had left
    # unused paid for it: 500 of 1,000 tokens spent, and still 1,000 to spend.
    clock = Clock()
    admission = Admission(max_inflight=100, per_minute=600, tokens=1000, clock=clock)
    admission.enter("shop")
    clock.now += 60
    admission.spend("shop", 500)
    admission.enter("shop")
    admission.spend("shop", 500)
    assert refusal(admission, "shop")[0] == "tokens"


def test_tokens_are_charged_for_both_kinds_of_answer():
    for body in (PAYLOAD, STREAM):
        with serve(tokens_per_minute=8) as c:  # the backend reports 7 + 2
            assert chat(c, body).status_code == 200
            refused = chat(c, body)
            assert (refused.status_code, refused.json()["error"]["code"]) == (429, "token_budget")
            assert metric(c, "llm_prompt_tokens_total") == 7
            assert metric(c, "llm_completion_tokens_total") == 2


def test_a_stream_that_ends_without_usage_is_charged_its_max_tokens():
    broken = sse(HELLO, error=httpx.ReadError("gone"))
    asked = {**STREAM, "max_tokens": 50}
    with serve(lambda r: broken, tokens_per_minute=40) as c:
        assert "Backend stream failed" in chat(c, asked).text
        refused = chat(c, asked)
        assert (refused.status_code, refused.json()["error"]["code"]) == (429, "token_budget")
        assert metric(c, "llm_completion_tokens_total") == 0  # the metric stays what was reported


def test_a_request_the_model_server_refused_costs_no_tokens():
    with serve(lambda r: httpx.Response(400), tokens_per_minute=40) as c:
        assert [chat(c, {**PAYLOAD, "max_tokens": 50}).status_code for _ in range(2)] == [400, 400]


async def test_an_answer_nobody_waited_for_is_charged_its_max_tokens():
    # An answer that is not streamed comes with its headers when it is complete. Whoever hung up,
    # or ran out of time, before that was charged nothing for what the engine had been doing.
    async def slow(request):
        await asyncio.sleep(5)

    body = {**PAYLOAD, "max_tokens": 50}
    async with aserve(slow, tokens_per_minute=40, request_timeout=0.05) as c:
        assert (await chat(c, body)).status_code == 504
        assert (await chat(c, body)).json()["error"]["code"] == "token_budget"
    with running(delay=0.05, tokens_per_minute=40) as (client, engine):
        long = {**body, "messages": [{"role": "user", "content": "word " * 60}]}
        connection = raw_request(client, long)
        until(lambda: engine.stats["requests"] == 1)
        connection.close()
        until(lambda: metric(client, 'llm_requests_total{outcome="cancelled"}') == 1)
        refused = chat(client, long)
        assert (refused.status_code, refused.json()["error"]["code"]) == (429, "token_budget")


def test_an_engine_that_was_never_reached_costs_no_tokens():
    def unreachable(request):
        raise httpx.ConnectTimeout("no answer")

    with serve(unreachable, tokens_per_minute=40) as c:
        assert [chat(c, {**PAYLOAD, "max_tokens": 50}).status_code for _ in range(2)] == [504, 504]


async def line_up(admission, *clients, seconds=5):
    waiting = [asyncio.create_task(admission.wait(client, seconds)) for client in clients]
    await asyncio.sleep(0)
    return waiting


async def test_a_freed_slot_goes_to_the_longest_waiting():
    admission = Admission(max_inflight=1, per_minute=600, queue=2)
    admission.enter("a")
    first, second = await line_up(admission, "b", "c")
    assert refusal(admission, "d")[0] == "capacity"
    with pytest.raises(Rejected):  # the line is full
        await admission.wait("d", 5)
    admission.leave("a")
    await first
    assert (admission.active, second.done()) == (1, False)
    admission.leave("b")
    await second
    assert (admission.active, admission.queue) == (1, [])


async def test_waiting_ends_after_the_given_time():
    admission = Admission(max_inflight=1, per_minute=600, queue=2)
    admission.enter("a")
    with pytest.raises(Rejected, match="capacity"):
        await admission.wait("b", 0.01)
    assert admission.queue == []
    admission.leave("a")
    assert admission.active == 0


async def test_a_client_at_its_share_does_not_hold_up_the_line():
    admission = Admission(max_inflight=2, per_minute=600, per_client=1, queue=5)
    admission.enter("shop")
    admission.enter("search")
    shop, other = await line_up(admission, "shop", "other")
    admission.leave("search")
    await other
    assert not shop.done()
    admission.leave("shop")
    await shop
    assert admission.active == 2


@pytest.mark.parametrize("slot_came_first", [False, True])
async def test_leaving_the_line_never_keeps_a_slot(slot_came_first):
    admission = Admission(max_inflight=1, per_minute=600, queue=2)
    admission.enter("a")
    (waiting,) = await line_up(admission, "b")
    if slot_came_first:
        admission.leave("a")
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    if not slot_came_first:
        admission.leave("a")
    assert (admission.active, admission.queue) == (0, [])


async def test_a_rate_refusal_is_told_at_once_not_waited_for():
    admission = Admission(max_inflight=1, per_minute=1, queue=2, clock=Clock())
    await admission.wait("a", 5)
    (waiting,) = await line_up(admission, "a")  # no slot, and no rate left either
    admission.leave("a")
    with pytest.raises(Rejected) as caught:
        await waiting
    assert caught.value.reason == "rate" and admission.active == 0


async def test_a_request_in_line_waits_until_the_one_before_it_is_charged():
    # The slot was handed on before its cost was taken off, so the next request in line from the
    # same key was let in on a budget that was already spent.
    async def slow(request):
        await asyncio.sleep(0.05)
        return backend(request)

    async with aserve(slow, max_inflight=1, max_queued=1, tokens_per_minute=8) as c:
        answers = await asyncio.gather(chat(c), chat(c))  # the backend reports 7 + 2
        assert sorted(answer.status_code for answer in answers) == [200, 429]
        refused = max(answers, key=lambda answer: answer.status_code)
        assert refused.json()["error"]["code"] == "token_budget"
        assert "llm_inflight 0.0" in (await c.get("/metrics")).text


async def test_a_slot_that_comes_just_as_the_wait_runs_out_is_not_lost():
    admission = Admission(1, 600, queue=1)
    admission.enter("a")
    waiter = asyncio.create_task(admission.wait("b", 0.01))
    await asyncio.sleep(0)
    time.sleep(0.03)  # noqa: ASYNC251, the loop is to be busy past the deadline
    await asyncio.sleep(0)
    admission.leave("a")  # in the same turn of the loop as the timeout, and before it
    await waiter
    assert admission.active == 1
    admission.leave("b")
    assert admission.active == 0


async def test_a_slot_that_comes_just_as_the_client_leaves_is_not_lost():
    admission = Admission(1, 600, queue=1)
    admission.enter("a")
    waiter = asyncio.create_task(admission.wait("b", 5))
    await asyncio.sleep(0)
    admission.leave("a")
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert admission.active == 0
