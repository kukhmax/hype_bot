from core.collector import collect_once, fillable
from exchanges.base import BaseExchange, FundingRate, OrderBook
from storage.db import Database


class Fake(BaseExchange):
    def __init__(self, name, rates, thin=()):
        self.name, self._rates, self._thin = name, rates, set(thin)

    async def fetch_funding(self):
        return self._rates

    async def fetch_orderbook(self, symbol, depth=20):
        sz = 0.001 if symbol in self._thin else 1000      # цена 100 => $0.1 против $100 000 глубины
        return OrderBook(self.name, symbol, [(99.0, sz)], [(101.0, sz)])


def test_fillable():
    assert fillable(OrderBook("a", "X", [(99, 100)], [(101, 100)]), 1000)
    assert not fillable(OrderBook("a", "X", [(99, 1)], [(101, 100)]), 1000)


async def test_thin_market_marked_and_skipped():
    db = Database(":memory:")
    mk = lambda ex, sym, apr: FundingRate(ex, sym, apr / 8760, 1, 100)
    # JUNK — гигантский спред, но тонкий стакан; GOOD — скромный спред, нормальный стакан
    a = Fake("a", [mk("a", "JUNK", 40.0), mk("a", "GOOD", 0.6)], thin={"JUNK"})
    b = Fake("b", [mk("b", "JUNK", -40.0), mk("b", "GOOD", 0.0)], thin={"JUNK"})
    r1 = await collect_once([a, b], db, top_n=1, notional=1000)
    assert r1["books"] == 2                                         # слот занял JUNK
    assert db.illiquid(0) == {("a", "JUNK"), ("b", "JUNK")}
    r2 = await collect_once([a, b], db, top_n=1, notional=1000)
    books = {(x[0], x[1]) for x in db.query("select exchange, symbol from orderbook_snapshots")}
    assert ("a", "GOOD") in books and ("b", "GOOD") in books       # на втором цикле слот достался GOOD
    assert r2["books"] == 2


async def test_illiquid_expires():
    db = Database(":memory:")
    db.mark_illiquid([("a", "X")], 100.0)
    assert db.illiquid(50.0) == {("a", "X")} and db.illiquid(200.0) == set()
