"""Алерты на выход из связки."""
from __future__ import annotations

from dataclasses import dataclass

import dataclasses
from html import escape as _esc

from core.positions import Position, reference_price
from core.scanner import ScanParams, latest_rates, scan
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
                         f"⚠️ #{p.id} {_esc(p.symbol)}: спред отрицательный уже {flip:.1f} ч "
                         f"({hist[-1][1]:.0%} APR) — связка теряет деньги. Закрой: /close {p.id}"))
    elif (low := run_hours(hist, lambda s: s < params.exit_threshold_apr,
                           need_hours=params.exit_persist_hours, **common)) is not None:
        out.append(Alert(p.id, "low_spread",
                         f"📉 #{p.id} {_esc(p.symbol)}: спред {hist[-1][1]:.0%} APR ниже порога выхода "
                         f"{params.exit_threshold_apr:.0%} уже {low:.1f} ч. Пора выходить: /close {p.id}"))
    return out


def liquidation_distance(leverage: float, maintenance_margin: float) -> float:
    """Движение цены против ноги (доля от входа), при котором её ликвидируют (изолированная маржа, оценка)."""
    return max(1 / leverage - maintenance_margin, 0.0)


def check_liquidation(db: Database, p: Position, params: ScanParams, now: float) -> list[Alert]:
    """Одна нога выигрывает, другая проигрывает при движении цены. Алерт, если проигрывающая нога
    прошла liq_warn_fraction пути до ликвидации — пора переносить маржу или закрывать связку."""
    marks = {(ex, sym): mk for ex, sym, _a, mk, _t in db.latest_funding(now - params.max_data_age_sec)}
    dist = liquidation_distance(p.leverage, params.maintenance_margin)
    if dist <= 0:
        return []
    out = []
    for leg, ex, entry, sign in (("лонг", p.long_ex, p.entry_long_px, 1), ("шорт", p.short_ex, p.entry_short_px, -1)):
        cur = reference_price(marks, ex, p.symbol, entry)
        if not entry or not cur:
            continue
        adverse = sign * (entry - cur) / entry      # лонг проигрывает при падении, шорт — при росте
        if adverse >= params.liq_warn_fraction * dist:
            out.append(Alert(p.id, f"liquidation_{leg}",
                             f"🚨 #{p.id} {_esc(p.symbol)}: {leg} на {ex} против {adverse:.1%} от входа, "
                             f"ликвидация примерно при {dist:.0%} (плечо {p.leverage:g}x). "
                             f"Добавь маржу на {ex} или закрой связку: /close {p.id}"))
    return out


def check_better_pair(db: Database, p: Position, params: ScanParams, now: float) -> list[Alert]:
    """Есть ли связка, выгоднее текущей даже с учётом издержек перекладки
    (выход из текущей + вход в новую; вход ≈ половина полного цикла новой связки)."""
    rates = latest_rates(db, now, params).get(p.symbol, {})
    if p.long_ex not in rates or p.short_ex not in rates:
        return []
    cur_daily = p.notional * (rates[p.short_ex] - rates[p.long_ex]) / 365
    sized = dataclasses.replace(params, notional_usd=p.notional)
    best = None
    for o in scan(db, sized, now):
        if o.key == p.key:
            continue
        switch_cost = p.notional * (params.fee(p.long_ex) + params.fee(p.short_ex)) + p.notional * o.cost_pct / 2
        gain = (o.daily_income - cur_daily) * params.hold_days
        if gain >= params.switch_gain_ratio * switch_cost and (best is None or gain - switch_cost > best[1]):
            best = (o, gain - switch_cost, switch_cost)
    if not best:
        return []
    o, net, cost = best
    return [Alert(p.id, "better_pair",
                  f"💡 #{p.id} {_esc(p.symbol)}: есть выгоднее — {_esc(o.symbol)}, лонг {o.long_ex} / шорт {o.short_ex}, "
                  f"{o.spread_apr:.0%} APR (текущая {cur_daily * 365 / p.notional:.0%}). "
                  f"Перекладка ${cost:.2f}, выигрыш за {params.hold_days:g} дн ≈ ${net:+.2f} после издержек")]
