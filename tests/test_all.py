import pytest

from core.collector import collect_once, common_symbols, rank_by_spread
from core.normalizer import normalize_symbol
from exchanges import extended, hyperliquid, lighter
from exchanges.base import BaseExchange, FundingRate, OrderBook
from storage.db import Database


@pytest.mark.parametrize("raw,exp", [
    ("BTC", "BTC"), ("BTC-USD", "BTC"), ("BTCUSDT", "BTC"), ("ETH-PERP", "ETH"),
    ("kPEPE", "PEPE"), ("1000PEPE", "PEPE"), ("sol-usd", "SOL"), ("ARB", "ARB"),
])
def test_normalize(raw, exp):
    assert normalize_symbol(raw) == exp


def test_apr():
    assert FundingRate("x", "BTC", 0.0000125, 1).apr == pytest.approx(0.1095)
    assert FundingRate("x", "BTC", 0.0001, 8).apr == pytest.approx(0.1095)


def test_hyperliquid_parse():
    data = [{"universe": [{"name": "BTC"}, {"name": "kPEPE"}, {"name": "OLD", "isDelisted": True}]},
            [{"funding": "0.0000125", "markPx": "60000"}, {"funding": "0.0001", "markPx": "0.01"},
             {"funding": "0", "markPx": "1"}]]
    r = hyperliquid.parse_meta_and_ctxs(data, 1)
    assert [x.symbol for x in r] == ["BTC", "PEPE"] and r[0].mark_price == 60000


def test_hyperliquid_l2():
    d = {"levels": [[{"px": "99", "sz": "1", "n": 1}], [{"px": "101", "sz": "2", "n": 1}]]}
    b = hyperliquid.parse_l2(d, "BTC", 20)
    assert b.bids == [(99.0, 1.0)] and b.asks == [(101.0, 2.0)]


def test_lighter_parse():
    d = {"funding_rates": [{"exchange": "lighter", "symbol": "BTC", "rate": 0.0001},
                           {"exchange": "binance", "symbol": "BTC", "rate": 0.5}]}
    r = lighter.parse_funding(d, 1)
    assert len(r) == 1 and r[0].rate == 0.0001


def test_extended_parse():
    d = {"data": [{"name": "BTC-USD", "status": "ACTIVE", "marketStats": {"fundingRate": "0.00001", "markPrice": "60000"}},
                  {"name": "X-USD", "status": "DISABLED", "marketStats": {"fundingRate": "1"}}]}
    r = extended.parse_markets(d, 1)
    assert len(r) == 1 and r[0].symbol == "BTC"
    ob = extended.parse_orderbook({"data": {"bid": [{"price": "1", "qty": "2"}], "ask": []}}, "BTC", 5)
    assert ob.bids == [(1.0, 2.0)]


class Fake(BaseExchange):
    def __init__(self, name, rates):
        self.name, self._rates = name, rates

    async def fetch_funding(self):
        return self._rates

    async def fetch_orderbook(self, symbol, depth=20):
        return OrderBook(self.name, symbol, [(1, 1)], [(2, 1)])


async def test_collect(tmp_path):
    a = Fake("a", [FundingRate("a", "BTC", 0.0001, 1), FundingRate("a", "ETH", 0.00001, 1)])
    b = Fake("b", [FundingRate("b", "BTC", -0.0001, 1), FundingRate("b", "SOL", 0.0, 1)])
    db = Database(str(tmp_path / "t.db"))
    res = await collect_once([a, b], db)
    assert res == {"funding": 4, "common": 1, "books": 2, "failed": []}
    assert db.query("select count(*) from funding_snapshots")[0][0] == 4
    assert db.query("select count(*) from orderbook_snapshots")[0][0] == 2
    assert rank_by_spread(common_symbols(a._rates + b._rates)) == ["BTC"]
