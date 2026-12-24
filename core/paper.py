"""Paper-торговля на реальных данных: виртуальные связки с консервативными сценариями исполнения.

Каждая сделка оценивается сразу в нескольких сценариях (base / stress / worst): они отличаются только
допущениями об исполнении (проскальзывание, комиссии, потеря части фандинга), а входы и выходы берутся
из реальных стаканов и ставок.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.costs import slippage_pct
from core.pnl import accrued_funding
from core.positions import Position
from core.scanner import ScanParams
from storage.db import Database

# Если стакан на выходе не вмещает объём — считаем, что вышли с таким проскальзыванием (консервативно)
ILLIQUID_EXIT_SLIP = 0.02


@dataclass(frozen=True)
class Scenario:
    name: str
    slip_mult: float = 1.0          # множитель к рассчитанному по стакану проскальзыванию
    extra_slip_bps: float = 0.0     # добавка на каждый из 4 ордеров (задержка между ногами, дрейф цены), б.п.
    fee_mult: float = 1.0           # множитель комиссий (худший тир, ставка выше расчётной)
    funding_haircut: float = 0.0    # доля положительного фандинга, которой не получаем (сдвиг ставок, момент начисления)

    def adverse(self, slip: float) -> float:
        """Неблагоприятное смещение цены исполнения от mid, доля."""
        return slip * self.slip_mult + self.extra_slip_bps / 1e4


DEFAULT_SCENARIOS = (
    Scenario("base"),
    Scenario("stress", slip_mult=2.0, extra_slip_bps=5.0, fee_mult=1.5, funding_haircut=0.2),
    Scenario("worst", slip_mult=3.0, extra_slip_bps=15.0, fee_mult=2.0, funding_haircut=0.4),
)


@dataclass(frozen=True)
class PaperPosition:
    id: int
    symbol: str
    long_ex: str
    short_ex: str
    notional: float
    quantity: float
    opened_at: float
    closed_at: float | None
    close_reason: str | None
    mid_long0: float
    mid_short0: float
    slip_buy_long0: float
    slip_sell_short0: float
    spread_apr0: float
    mid_long1: float | None = None
    mid_short1: float | None = None
    slip_sell_long1: float | None = None
    slip_buy_short1: float | None = None
    strategy: str = "baseline"

    @classmethod
    def from_row(cls, row: tuple) -> "PaperPosition":
        return cls(*row)

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    def as_position(self) -> Position:
        """Представление для общей логики алертов/PnL (плечо 2x, цены входа — mid на момент открытия)."""
        return Position(self.id, self.symbol, self.long_ex, self.short_ex, self.notional, 2.0, self.opened_at,
                        self.closed_at, self.mid_long0, self.mid_short0)


@dataclass(frozen=True)
class Quote:
    """Состояние стаканов обеих бирж: mid и проскальзывание при выходе."""
    mid_long: float
    mid_short: float
    slip_sell_long: float
    slip_buy_short: float
    thin: bool = False       # стакан не вмещал объём: подставлено ILLIQUID_EXIT_SLIP


@dataclass(frozen=True)
class Result:
    scenario: str
    funding: float
    fees: float
    price_pnl: float
    net: float


MAX_EXIT_BASIS = 0.10                                  # выход оценивается по стаканам, только если цены бирж расходятся не больше


def _mid(book) -> float:
    return (book[0][0][0] + book[1][0][0]) / 2        # book = (bids, asks)


def quote_for_exit(db: Database, pos: PaperPosition, now: float, max_age: float) -> Quote | None:
    """Выход: лонг-нога продаёт по bids, шорт-нога покупает по asks. None — нет свежих стаканов."""
    bl = db.latest_orderbook(pos.symbol, pos.long_ex, now - max_age)
    bs = db.latest_orderbook(pos.symbol, pos.short_ex, now - max_age)
    if not bl or not bs:
        return None
    ml, ms = _mid(bl), _mid(bs)
    if abs(ml - ms) / ((ml + ms) / 2) > MAX_EXIT_BASIS:
        return None                                   # цены на биржах не бьются — данные сомнительны, не считаем по ним
    sl = slippage_pct(bl[0], bl[1], "sell", pos.notional)
    sb = slippage_pct(bs[0], bs[1], "buy", pos.notional)
    thin = sl is None or sb is None
    return Quote(_mid(bl), _mid(bs), ILLIQUID_EXIT_SLIP if sl is None else sl,
                 ILLIQUID_EXIT_SLIP if sb is None else sb, thin)


def scenario_result(pos: PaperPosition, sc: Scenario, funding_raw: float, fee_long: float, fee_short: float,
                    exit_q: Quote | None) -> Result:
    """Итог сценария. Без выходной котировки (нет стакана) считаем mid неизменным, а проскальзывание
    выхода — таким же, как на входе."""
    if exit_q is None:
        exit_q = Quote(pos.mid_long0, pos.mid_short0, pos.slip_buy_long0, pos.slip_sell_short0)
    entry_long = pos.mid_long0 * (1 + sc.adverse(pos.slip_buy_long0))
    entry_short = pos.mid_short0 * (1 - sc.adverse(pos.slip_sell_short0))
    exit_long = exit_q.mid_long * (1 - sc.adverse(exit_q.slip_sell_long))
    exit_short = exit_q.mid_short * (1 + sc.adverse(exit_q.slip_buy_short))
    price_pnl = pos.quantity * ((exit_long - entry_long) + (entry_short - exit_short))
    funding = funding_raw * (1 - sc.funding_haircut) if funding_raw > 0 else funding_raw
    fees = pos.notional * (fee_long + fee_short) * 2 * sc.fee_mult      # вход + выход, обе биржи
    return Result(sc.name, funding, fees, price_pnl, funding + price_pnl - fees)


def evaluate_position(db: Database, pos: PaperPosition, params: ScanParams, scenarios, now: float,
                      exit_q: Quote | None = None) -> list[Result]:
    end = pos.closed_at or now
    funding_raw = accrued_funding(db, pos.as_position(), end, 3 * params.poll_interval_sec)
    return [scenario_result(pos, sc, funding_raw, params.fee(pos.long_ex), params.fee(pos.short_ex), exit_q)
            for sc in scenarios]
