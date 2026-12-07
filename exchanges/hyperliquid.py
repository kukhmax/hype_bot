"""Hyperliquid: POST /info. Фандинг — ставка за 1 час."""
from __future__ import annotations

from core.normalizer import normalize_symbol
from exchanges.base import BaseExchange, FundingRate, MarketLimit, OrderBook


def parse_meta_and_ctxs(data, interval_hours: float, ts: float | None = None) -> list[FundingRate]:
    meta, ctxs = data
    out = []
    for asset, ctx in zip(meta["universe"], ctxs):
        if asset.get("isDelisted") or ctx.get("funding") is None:
            continue
        mark = ctx.get("markPx")
        kw = {"ts": ts} if ts else {}
        out.append(FundingRate("hyperliquid", normalize_symbol(asset["name"]),
                               float(ctx["funding"]), interval_hours,
                               float(mark) if mark else None, **kw))
    return out


HL_MIN_ORDER_USD = 10.0     # по документации; из API не отдаётся


def parse_limits(meta: dict) -> list[MarketLimit]:
    """/info {type: meta}: шаг размера = 10^-szDecimals; минимальная стоимость ордера $10."""
    out = []
    for a in meta["universe"]:
        if a.get("isDelisted"):
            continue
        step = float(f"1e-{int(a['szDecimals'])}")
        out.append(MarketLimit("hyperliquid", normalize_symbol(a["name"]), step, step, HL_MIN_ORDER_USD))
    return out


def parse_l2(data, symbol: str, depth: int) -> OrderBook | None:
    levels = data.get("levels") if data else None
    if not levels or len(levels) != 2:
        return None
    side = lambda lv: [(float(x["px"]), float(x["sz"])) for x in lv[:depth]]
    return OrderBook("hyperliquid", symbol, side(levels[0]), side(levels[1]))


class Hyperliquid(BaseExchange):
    name = "hyperliquid"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._coins: dict[str, str] = {}   # норм. тикер -> имя на бирже

    async def fetch_funding(self) -> list[FundingRate]:
        data = await self._post("/info", {"type": "metaAndAssetCtxs"})
        self._coins = {normalize_symbol(a["name"]): a["name"] for a in data[0]["universe"]}
        return parse_meta_and_ctxs(data, self.funding_interval_hours)

    async def fetch_limits(self) -> list[MarketLimit]:
        return parse_limits(await self._post("/info", {"type": "meta"}))

    async def fetch_orderbook(self, symbol: str, depth: int = 20) -> OrderBook | None:
        coin = self._coins.get(symbol)
        if not coin:
            return None
        return parse_l2(await self._post("/info", {"type": "l2Book", "coin": coin}), symbol, depth)
