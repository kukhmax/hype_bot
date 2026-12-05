"""Учёт PnL связки: накопленный фандинг (оценка по истории ставок) и комиссии."""
from __future__ import annotations

from dataclasses import dataclass

from core.positions import Position
from core.scanner import ScanParams
from storage.db import Database

SECONDS_PER_YEAR = 365 * 86400


@dataclass(frozen=True)
class PnL:
    funding: float          # накопленный фандинг, USD (может быть < 0)
    fees_entry: float       # комиссии входа (оценка по taker-ставкам)
    fees_exit: float        # комиссии выхода (оценка; для закрытой связки — уже уплачены)
    hours: float

    @property
    def net(self) -> float:
        """Итог с учётом закрытия связки по текущему моменту."""
        return self.funding - self.fees_entry - self.fees_exit


def accrued_funding(db: Database, p: Position, end: float, max_gap_sec: float) -> float:
    """∑ notional * spread_apr * dt / год по снимкам. Интервал между снимками длиннее max_gap_sec
    (бот был выключен) в расчёт не берём: за это время ставка неизвестна."""
    hist = [(t, s) for t, s in db.pair_history(p.symbol, p.long_ex, p.short_ex, p.opened_at) if t <= end]
    total = 0.0
    for i, (t, spread) in enumerate(hist):
        nxt = hist[i + 1][0] if i + 1 < len(hist) else end
        dt = nxt - t
        if 0 < dt <= max_gap_sec:
            total += p.notional * spread * dt / SECONDS_PER_YEAR
    return total


def position_pnl(db: Database, p: Position, params: ScanParams, now: float) -> PnL:
    end = p.closed_at or now
    fee_rate = params.fee(p.long_ex) + params.fee(p.short_ex)
    return PnL(funding=accrued_funding(db, p, end, 3 * params.poll_interval_sec),
               fees_entry=p.notional * fee_rate, fees_exit=p.notional * fee_rate,
               hours=(end - p.opened_at) / 3600)
