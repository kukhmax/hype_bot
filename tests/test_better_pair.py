from core.alerts import check_better_pair
from core.positions import Position
from core.scanner import ScanParams
from exchanges.base import FundingRate, OrderBook
from storage.db import Database

NOW = 1_000_000.0
P = ScanParams(min_persist_hours=1, poll_interval_sec=60, fees={"a": 0.0, "b": 0.0002, "c": 0.0002})


async def fill(db, aprs, sym="BTC", hours=2):
    t = NOW - hours * 3600
    while t <= NOW:
        await db.save_funding([FundingRate(ex, sym, apr / 8760, 1, 100, ts=t) for ex, apr in aprs.items()])
        t += 60
    for ex in aprs:
        await db.save_orderbooks([OrderBook(ex, sym, [(99.99, 1000)], [(100.01, 1000)], ts=NOW)])


def pos(db):
    return Position.from_row(db.get_position(db.open_position("BTC", "b", "a", 1000, 2, 0)))


async def test_better_pair_found():
    db = Database(":memory:")
    await fill(db, {"a": 0.35, "b": 0.05, "c": -0.60})   # текущая b/a = 30%; c/a даёт 95%
    al = check_better_pair(db, pos(db), P, NOW)
    assert [a.kind for a in al] == ["better_pair"] and "лонг c" in al[0].text


async def test_no_better_pair():
    db = Database(":memory:")
    await fill(db, {"a": 0.55, "b": 0.05, "c": 0.04})    # текущая b/a = 50% — уже лучшая
    assert check_better_pair(db, pos(db), P, NOW) == []


async def test_marginal_improvement_ignored():
    db = Database(":memory:")
    await fill(db, {"a": 0.50, "b": 0.05, "c": 0.04})    # c/a лучше на 1 п.п. — не окупит перекладку
    assert check_better_pair(db, pos(db), P, NOW) == []
