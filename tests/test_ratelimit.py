import math

from gateway.ratelimit import MemoryLimiter


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


async def test_bucket_allows_burst_then_refuses():
    lim = MemoryLimiter(clock=Clock())
    results = [(await lim.take("k", 1, capacity=3, refill_per_s=1)).allowed for _ in range(4)]
    assert results == [True, True, True, False]


async def test_bucket_refills_over_time():
    clock = Clock()
    lim = MemoryLimiter(clock=clock)
    for _ in range(3):
        await lim.take("k", 1, 3, 1)
    denied = await lim.take("k", 1, 3, 1)
    assert not denied.allowed and math.isclose(denied.retry_after_s, 1.0)
    clock.t = 1.0
    assert (await lim.take("k", 1, 3, 1)).allowed


async def test_refund_is_capped_at_capacity():
    lim = MemoryLimiter(clock=Clock())
    await lim.take("k", -100, 3, 1)  # refunding into a full bucket must not overfill it
    results = [(await lim.take("k", 1, 3, 1)).allowed for _ in range(4)]
    assert results == [True, True, True, False]


async def test_cost_larger_than_capacity_never_fits():
    lim = MemoryLimiter(clock=Clock())
    d = await lim.take("k", 10, 3, 1)
    assert not d.allowed and math.isinf(d.retry_after_s)


async def test_buckets_are_independent():
    lim = MemoryLimiter(clock=Clock())
    await lim.take("a", 3, 3, 1)
    assert (await lim.take("b", 3, 3, 1)).allowed
