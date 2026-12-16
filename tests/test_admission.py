"""Who may start a request now, and when a refused one may come back."""

import pytest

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
