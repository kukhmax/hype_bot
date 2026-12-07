"""Один цикл сбора: фандинг со всех бирж -> БД; стаканы по топ-N общих монет."""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections import defaultdict

from core.costs import slippage_pct
from exchanges.base import BaseExchange, FundingRate, OrderBook
from storage.db import Database

log = logging.getLogger(__name__)


def common_symbols(rates: list[FundingRate]) -> dict[str, list[FundingRate]]:
    by_sym = defaultdict(list)
    for r in rates:
        by_sym[r.symbol].append(r)
    return {s: rs for s, rs in by_sym.items() if len({r.exchange for r in rs}) >= 2}


def rank_by_spread(common: dict[str, list[FundingRate]]) -> list[str]:
    spread = {s: max(r.apr for r in rs) - min(r.apr for r in rs) for s, rs in common.items()}
    return sorted(spread, key=spread.get, reverse=True)


def fillable(book: OrderBook, notional: float) -> bool:
    """Стакан вмещает notional USD и на покупку, и на продажу."""
    return all(slippage_pct(book.bids, book.asks, side, notional) is not None for side in ("buy", "sell"))


async def collect_once(exchanges: list[BaseExchange], db: Database, depth: int = 20,
                       top_n: int = 30, notional: float = 0.0, illiquid_ttl: float = 3600) -> dict:
    results = await asyncio.gather(*(e.fetch_funding() for e in exchanges), return_exceptions=True)
    rates: list[FundingRate] = []
    failed: list[str] = []
    for ex, res in zip(exchanges, results):
        if isinstance(res, Exception):
            log.error("%s: ошибка фандинга: %r", ex.name, res)
            failed.append(ex.name)
        else:
            rates.extend(res)
    cycle_ts = time.time()   # единая метка цикла: нужна для истории спреда между биржами
    rates = [dataclasses.replace(r, ts=cycle_ts) for r in rates]
    await db.save_funding(rates)

    # неликвидные рынки не занимают слоты «топ-N по спреду» — иначе реальные связки не получат стакан
    bad = db.illiquid(cycle_ts - illiquid_ttl)
    common = common_symbols([r for r in rates if (r.exchange, r.symbol) not in bad])
    top = rank_by_spread(common)[:top_n]
    by_name = {e.name: e for e in exchanges}
    wanted = {(r.exchange, s) for s in top for r in common[s]}
    # стаканы открытых paper-позиций нужны каждый цикл — для оценки выхода, даже если монета вышла из топа
    for row in db.paper_positions(closed=False):
        wanted |= {(row[2], row[1]), (row[3], row[1])}
    tasks = [by_name[ex].fetch_orderbook(sym, depth) for ex, sym in wanted if ex in by_name]
    books = [b for b in await asyncio.gather(*tasks, return_exceptions=True)
             if b is not None and not isinstance(b, Exception)]
    await db.save_orderbooks(books)
    if notional > 0:
        thin = [(b.exchange, b.symbol) for b in books if not fillable(b, notional)]
        db.mark_illiquid(thin, cycle_ts)
    log.info("funding=%d общих монет=%d стаканов=%d", len(rates), len(common), len(books))
    return {"funding": len(rates), "common": len(common), "books": len(books), "failed": failed}


async def refresh_limits(exchanges: list[BaseExchange], db: Database) -> int:
    """Обновляет минимальные размеры ордеров (меняются редко — достаточно раз в час)."""
    results = await asyncio.gather(*(e.fetch_limits() for e in exchanges), return_exceptions=True)
    total = 0
    for ex, res in zip(exchanges, results):
        if isinstance(res, Exception):
            log.error("%s: ошибка загрузки лимитов: %r", ex.name, res)
            continue
        db.save_limits(res, time.time())
        total += len(res)
    log.info("лимиты ордеров обновлены: %d рынков", total)
    return total
