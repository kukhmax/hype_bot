"""Алерты на выход из связки."""
from __future__ import annotations

from dataclasses import dataclass

from core.positions import Position
from core.scanner import ScanParams
from storage.db import Database


@dataclass(frozen=True)
class Alert:
    position_id: int
    kind: str       # low_spread | flipped | liquidation | better_pair
    text: str

    @property
    def key(self) -> str:
        return f"alert:{self.position_id}:{self.kind}"


def run_hours(hist: list[tuple[float, float]], pred, now: float, need_hours: float,
              tol: float, max_age: float) -> float | None:
    """Сколько часов подряд (до текущего момента) выполняется pred(spread).
    None — если условие не выполняется сейчас, данные устарели или истории не хватает на окно need_hours."""
    need = need_hours * 3600
    if not hist or hist[-1][0] < now - max_age:
        return None
    start = None
    for ts, spread in reversed(hist):
        if not pred(spread):
            break
        start = ts
    if start is None or hist[0][0] > now - need + tol or now - start < need - tol:
        return None
    return (now - start) / 3600


def check_spread_alerts(db: Database, p: Position, params: ScanParams, now: float) -> list[Alert]:
    tol = 2 * params.poll_interval_sec
    horizon = max(params.exit_persist_hours, params.flip_persist_hours) * 3600
    since = max(p.opened_at, now - horizon - tol)      # данные до открытия связки не учитываем
    hist = db.pair_history(p.symbol, p.long_ex, p.short_ex, since)
    out = []
    common = dict(now=now, tol=tol, max_age=params.max_data_age_sec)
    flip = run_hours(hist, lambda s: s < 0, need_hours=params.flip_persist_hours, **common)
    if flip is not None:
        out.append(Alert(p.id, "flipped",
                         f"⚠️ #{p.id} {p.symbol}: спред отрицательный уже {flip:.1f} ч "
                         f"({hist[-1][1]:.0%} APR) — связка теряет деньги. Закрой: /close {p.id}"))
    elif (low := run_hours(hist, lambda s: s < params.exit_threshold_apr,
                           need_hours=params.exit_persist_hours, **common)) is not None:
        out.append(Alert(p.id, "low_spread",
                         f"📉 #{p.id} {p.symbol}: спред {hist[-1][1]:.0%} APR ниже порога выхода "
                         f"{params.exit_threshold_apr:.0%} уже {low:.1f} ч. Пора выходить: /close {p.id}"))
    return out
