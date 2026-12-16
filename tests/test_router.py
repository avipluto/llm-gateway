from gateway.config import CircuitConfig
from gateway.router import CircuitBreaker


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_breaker_opens_after_threshold_and_recovers():
    clock = Clock()
    b = CircuitBreaker(CircuitConfig(failure_threshold=2, cooldown_s=10), clock=clock)
    b.failure()
    assert b.state == "closed" and b.allow()
    b.failure()
    assert b.state == "open" and not b.allow()
    clock.t = 10
    assert b.state == "half_open"
    assert b.allow()        # one trial call
    assert not b.allow()    # ...and only one
    b.success()
    assert b.state == "closed" and b.allow()


def test_failed_trial_reopens_immediately():
    clock = Clock()
    b = CircuitBreaker(CircuitConfig(failure_threshold=5, cooldown_s=10), clock=clock)
    for _ in range(5):
        b.failure()
    clock.t = 10
    assert b.allow()
    b.failure()
    assert b.state == "open"
