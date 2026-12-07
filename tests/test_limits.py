from core.collector import refresh_limits
from exchanges import extended, hyperliquid, lighter
from exchanges.base import BaseExchange, MarketLimit
from storage.db import Database


def test_hyperliquid_limits():
    r = hyperliquid.parse_limits({"universe": [{"name": "STABLE", "szDecimals": 0}, {"name": "BTC", "szDecimals": 5},
                                               {"name": "OLD", "szDecimals": 1, "isDelisted": True}]})
    assert [(m.symbol, m.min_base, m.step_base, m.min_quote) for m in r] == [("STABLE", 1.0, 1.0, 10.0), ("BTC", 1e-05, 1e-05, 10.0)]


def test_lighter_limits():
    d = {"order_books": [{"symbol": "STABLE", "market_type": "perp", "min_base_amount": "250", "min_quote_amount": "10.000000",
                          "supported_size_decimals": 0},
                         {"symbol": "ETH/USDC", "market_type": "spot", "min_base_amount": "0.1"}]}
    r = lighter.parse_limits(d)
    assert len(r) == 1 and (r[0].min_base, r[0].step_base, r[0].min_quote) == (250.0, 1.0, 10.0)


def test_extended_limits():
    d = {"data": [{"name": "STABLE-USD", "status": "ACTIVE",
                   "tradingConfig": {"minOrderSize": "1000", "minOrderSizeChange": "100"}},
                  {"name": "X-USD", "status": "DISABLED", "tradingConfig": {"minOrderSize": "1"}}]}
    r = extended.parse_limits(d)
    assert len(r) == 1 and (r[0].symbol, r[0].min_base, r[0].step_base) == ("STABLE", 1000.0, 100.0)


class Fake(BaseExchange):
    def __init__(self, name, limits=None, fail=False):
        self.name, self._l, self._fail = name, limits or [], fail

    async def fetch_funding(self): return []
    async def fetch_orderbook(self, s, d=20): return None

    async def fetch_limits(self):
        if self._fail:
            raise RuntimeError("x")
        return self._l


async def test_refresh_and_storage():
    db = Database(":memory:")
    ok = Fake("a", [MarketLimit("a", "BTC", 0.001, 0.001, 10)])
    n = await refresh_limits([ok, Fake("b", fail=True)], db)
    assert n == 1
    assert db.market_limits(0)[("a", "BTC")].min_base == 0.001
    assert db.market_limits(1e18) == {}
