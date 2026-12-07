"""Extended (x10): публичный REST. Фандинг почасовой."""
from __future__ import annotations

from core.normalizer import normalize_symbol
from exchanges.base import BaseExchange, FundingRate, MarketLimit, OrderBook


def parse_markets(data, interval_hours: float) -> list[FundingRate]:
    out = []
    for m in data.get("data", []):
        stats = m.get("marketStats") or {}
        if m.get("status") != "ACTIVE" or stats.get("fundingRate") is None:
            continue
        mark = stats.get("markPrice")
        out.append(FundingRate("extended", normalize_symbol(m["name"]),
                               float(stats["fundingRate"]), interval_hours,
                               float(mark) if mark else None))
    return out


def parse_limits(data) -> list[MarketLimit]:
    out = []
    for m in data.get("data", []):
        cfg = m.get("tradingConfig") or {}
        if m.get("status") != "ACTIVE" or cfg.get("minOrderSize") is None:
            continue
        min_base = float(cfg["minOrderSize"])
        out.append(MarketLimit("extended", normalize_symbol(m["name"]), min_base,
                               float(cfg.get("minOrderSizeChange") or min_base)))
    return out


def parse_orderbook(data, symbol: str, depth: int) -> OrderBook | None:
    d = (data or {}).get("data")
    if not d:
        return None
    side = lambda lv: [(float(x["price"]), float(x["qty"])) for x in lv[:depth]]
    return OrderBook("extended", symbol, side(d.get("bid", [])), side(d.get("ask", [])))


class Extended(BaseExchange):
    name = "extended"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._names: dict[str, str] = {}

    async def fetch_funding(self) -> list[FundingRate]:
        data = await self._get("/api/v1/info/markets")
        self._names = {normalize_symbol(m["name"]): m["name"] for m in data.get("data", [])}
        return parse_markets(data, self.funding_interval_hours)

    async def fetch_limits(self) -> list[MarketLimit]:
        return parse_limits(await self._get("/api/v1/info/markets"))

    async def fetch_orderbook(self, symbol: str, depth: int = 20) -> OrderBook | None:
        name = self._names.get(symbol)
        if not name:
            return None
        data = await self._get(f"/api/v1/info/markets/{name}/orderbook")
        return parse_orderbook(data, symbol, depth)
