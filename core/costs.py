"""Комиссии и проскальзывание по стакану."""
from __future__ import annotations

Levels = list[tuple[float, float]]   # [(цена, объём в монете)], от лучшей


def walk_book(levels: Levels, notional: float) -> tuple[float, float] | None:
    """Исполнение на notional USD по стакану -> (средняя цена, исполненная сумма) или None, если не хватает глубины."""
    left, spent, qty = notional, 0.0, 0.0
    for px, sz in levels:
        take = min(left, px * sz)
        spent += take
        qty += take / px
        left -= take
        if left <= 1e-9:
            return spent / qty, spent
    return None


def slippage_pct(bids: Levels, asks: Levels, side: str, notional: float) -> float | None:
    """Проскальзывание относительно mid, доля (0.001 = 0.1%). side: 'buy' идёт по asks, 'sell' по bids."""
    if not bids or not asks:
        return None
    mid = (bids[0][0] + asks[0][0]) / 2
    w = walk_book(asks if side == "buy" else bids, notional)
    if w is None:
        return None
    avg = w[0]
    return max((avg - mid) / mid if side == "buy" else (mid - avg) / mid, 0.0)


def round_trip_cost_pct(fee_long: float, fee_short: float,
                        slip_long: float, slip_short: float) -> float:
    """Полные издержки цикла вход+выход, доля от номинала одной ноги.
    4 комиссии (2 на каждой бирже) + проскальзывание входа и выхода на обеих ногах.
    slip_* — суммарное проскальзывание ноги за вход+выход (buy + sell)."""
    return 2 * fee_long + 2 * fee_short + slip_long + slip_short
