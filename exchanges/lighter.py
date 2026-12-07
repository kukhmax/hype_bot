"""Lighter: публичный REST (zklighter). Фандинг почасовой."""
from __future__ import annotations

from core.normalizer import normalize_symbol
from exchanges.base import BaseExchange, FundingRate, MarketLimit, OrderBook


def parse_funding(data, interval_hours: float) -> list[FundingRate]:
    """/api/v1/funding-rates отдаёт ставки и с других бирж — берём только exchange=='lighter'."""
    out = []
    for r in data.get("funding_rates", []):
        if r.get("exchange") != "lighter":
            continue
        out.append(FundingRate("lighter", normalize_symbol(r["symbol"]),
                               float(r["rate"]), interval_hours))
    return out


def parse_limits(data) -> list[MarketLimit]:
    out = []
    for m in data.get("order_books", []):
        if m.get("market_type", "perp") != "perp" or m.get("min_base_amount") is None:
            continue
        out.append(MarketLimit("lighter", normalize_symbol(m["symbol"]), float(m["min_base_amount"]),
                               float(f"1e-{int(m.get('supported_size_decimals', 0))}"),
                               float(m.get("min_quote_amount") or 0)))
    return out


def parse_orderbook(data, symbol: str, depth: int) -> OrderBook | None:
    if not data:
        return None
    side = lambda lv: [(float(x["price"]), float(x["remaining_base_amount"])) for x in lv[:depth]]
    return OrderBook("lighter", symbol, side(data.get("bids", [])), side(data.get("asks", [])))


class Lighter(BaseExchange):
    name = "lighter"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._markets: dict[str, int] = {}

    async def _load_markets(self):
        data = await self._get("/api/v1/orderBooks")
        self._markets = {normalize_symbol(m["symbol"]): m["market_id"]
                         for m in data.get("order_books", [])
                         if m.get("market_type", "perp") == "perp"}

    async def fetch_funding(self) -> list[FundingRate]:
        rates = parse_funding(await self._get("/api/v1/funding-rates"), self.funding_interval_hours)
        # mark price: середина стакана берётся отдельно (в funding-rates его нет)
        return rates

    async def fetch_limits(self) -> list[MarketLimit]:
        return parse_limits(await self._get("/api/v1/orderBooks"))

    async def fetch_orderbook(self, symbol: str, depth: int = 20) -> OrderBook | None:
        if not self._markets:
            await self._load_markets()
        mid = self._markets.get(symbol)
        if mid is None:
            return None
        data = await self._get("/api/v1/orderBookOrders", market_id=mid, limit=depth)
        return parse_orderbook(data, symbol, depth)
