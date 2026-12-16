"""Who may start a request now, and when a refused one may come back."""

import pytest
from support import HEADERS, chat, serve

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
