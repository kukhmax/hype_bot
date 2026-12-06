from exchanges.base import FundingRate, OrderBook
from storage.db import Database

DAY = 86400
NOW = 100 * DAY


async def fill(db):
    for age in (40, 20, 1):                       # возраст в днях
        t = NOW - age * DAY
        await db.save_funding([FundingRate("a", "BTC", 0.0001, 1, 100, ts=t)])
        await db.save_orderbooks([OrderBook("a", "BTC", [(1, 1)], [(2, 1)], ts=t)])


async def test_purge_old():
    db = Database(":memory:")
    await fill(db)
    assert db.purge(NOW, 30, 3) == {"funding": 1, "orderbooks": 2}
    assert db.query("select count(*) from funding_snapshots")[0][0] == 2
    assert db.query("select count(*) from orderbook_snapshots")[0][0] == 1


async def test_purge_keeps_history_of_open_position():
    db = Database(":memory:")
    await fill(db)
    db.open_position("BTC", "a", "b", 500, 2, NOW - 45 * DAY)   # открыта 45 дней назад
    assert db.purge(NOW, 30, 3)["funding"] == 0
    assert db.query("select count(*) from funding_snapshots")[0][0] == 3


async def test_closed_position_does_not_block_purge():
    db = Database(":memory:")
    await fill(db)
    pid = db.open_position("BTC", "a", "b", 500, 2, NOW - 45 * DAY)
    db.close_position(pid, NOW - 30 * DAY)
    assert db.purge(NOW, 30, 3)["funding"] == 1


def test_purge_empty_db():
    assert Database(":memory:").purge(NOW, 30, 3) == {"funding": 0, "orderbooks": 0}
