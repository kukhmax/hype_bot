"""Единый интерфейс коннектора биржи."""
from __future__ import annotations

import abc
import time
from dataclasses import dataclass, field

import aiohttp

HOURS_PER_YEAR = 24 * 365


@dataclass(frozen=True)
class FundingRate:
    exchange: str
    symbol: str                 # нормализованный тикер (BTC)
    rate: float                 # ставка за один интервал начисления (доля, 0.0001 = 0.01%)
    interval_hours: float
    mark_price: float | None = None
    ts: float = field(default_factory=time.time)

    @property
    def apr(self) -> float:
        """Годовая ставка в долях (0.30 = 30%), простая (без капитализации)."""
        return self.rate * HOURS_PER_YEAR / self.interval_hours


@dataclass(frozen=True)
class OrderBook:
    exchange: str
    symbol: str
    bids: list[tuple[float, float]]   # (цена, объём в базовой монете), от лучшей
    asks: list[tuple[float, float]]
    ts: float = field(default_factory=time.time)


@dataclass(frozen=True)
class MarketLimit:
    """Ограничения рынка на размер ордера (в базовой монете и в USD)."""
    exchange: str
    symbol: str
    min_base: float          # минимальный размер ордера, монет
    step_base: float         # шаг размера, монет
    min_quote: float = 0.0   # минимальная стоимость ордера, USD


class BaseExchange(abc.ABC):
    name: str

    def __init__(self, base_url: str, funding_interval_hours: float,
                 session: aiohttp.ClientSession | None = None):
        self.base_url = base_url.rstrip("/")
        self.funding_interval_hours = funding_interval_hours
        self._session = session
        self._own_session = session is None

    async def __aenter__(self):
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=20),
                headers={"User-Agent": "funding-arb-bot/0.1"},
            )
        return self

    async def __aexit__(self, *exc):
        if self._own_session and self._session:
            await self._session.close()
            self._session = None

    async def _get(self, path: str, **params):
        async with self._session.get(self.base_url + path, params=params or None) as r:
            r.raise_for_status()
            return await r.json()

    async def _post(self, path: str, payload: dict):
        async with self._session.post(self.base_url + path, json=payload) as r:
            r.raise_for_status()
            return await r.json()

    @abc.abstractmethod
    async def fetch_funding(self) -> list[FundingRate]:
        """Текущий фандинг + mark price по всем перпам."""

    async def fetch_limits(self) -> list[MarketLimit]:
        """Минимальные размеры ордеров по рынкам; по умолчанию неизвестны."""
        return []

    @abc.abstractmethod
    async def fetch_orderbook(self, symbol: str, depth: int = 20) -> OrderBook | None:
        """Стакан по нормализованному тикеру; None если рынка нет."""
