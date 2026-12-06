from core.health import HealthMonitor

N = ["a", "b"]


def test_down_after_threshold_and_recovery():
    m = HealthMonitor(fail_threshold=3)
    assert m.update(N, ["a"]) == [] and m.update(N, ["a"]) == []
    msgs = m.update(N, ["a"])
    assert len(msgs) == 1 and "a" in msgs[0]
    assert m.update(N, ["a"]) == []                      # без повторов
    rec = m.update(N, [])
    assert len(rec) == 1 and "снова" in rec[0]
    assert m.update(N, []) == []


def test_flapping_below_threshold_is_silent():
    m = HealthMonitor(fail_threshold=3)
    for _ in range(5):
        assert m.update(N, ["a"]) == [] or False
        m.update(N, [])                                  # успех сбрасывает счётчик
    assert m.update(N, ["a"]) == []


def test_crash_cooldown():
    m = HealthMonitor(crash_cooldown_sec=100)
    assert "ValueError" in m.crash(0, ValueError("x"))
    assert m.crash(50, ValueError("y")) is None
    assert m.crash(150, ValueError("z")) is not None


async def test_failed_exchange_reported_by_collector():
    from core.collector import collect_once
    from exchanges.base import BaseExchange
    from storage.db import Database

    class Broken(BaseExchange):
        name = "x"
        def __init__(self): pass
        async def fetch_funding(self): raise RuntimeError("boom")
        async def fetch_orderbook(self, s, d=20): return None

    res = await collect_once([Broken()], Database(":memory:"))
    assert res["failed"] == ["x"]
