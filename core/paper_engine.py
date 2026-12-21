"""Движок paper-торговли: автоматическое открытие по сигналам и закрытие по правилам выхода."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import NamedTuple

from core.alerts import check_liquidation, check_spread_alerts
from core.costs import slippage_pct
from core.pnl import SECONDS_PER_YEAR, accrued_funding
from core.paper import (DEFAULT_SCENARIOS, PaperPosition, Result, evaluate_position, quote_for_exit)
from core.scanner import Opportunity, ScanParams, group_by_symbol, scan
from storage.db import Database


@dataclass(frozen=True)
class PaperConfig:
    capital_usd: float = 1000.0         # виртуальный капитал: сумма номиналов открытых связок (маржа 2 ног при 2x)
    max_positions: int = 3
    reopen_cooldown_hours: float = 3.0  # не открывать монету повторно сразу после закрытия
    max_hold_days: float = 14.0
    scenarios: tuple = DEFAULT_SCENARIOS
    # стратегии: (имя, переопределения ScanParams); у каждой свой капитал и свои позиции, данные общие
    strategies: tuple = (("baseline", {}),)


@dataclass(frozen=True)
class PaperEvent:
    kind: str                           # open | close
    position: PaperPosition
    reason: str | None = None
    results: tuple[Result, ...] = ()
    thin_exit: bool = False             # стакан на выходе не вмещал объём (подставлено консервативное проскальзывание)


def variant_params(base: ScanParams, overrides: dict) -> ScanParams:
    """Параметры стратегии = основные + её переопределения; неизвестный ключ — ошибка конфигурации."""
    unknown = set(overrides) - {f.name for f in dataclasses.fields(ScanParams)}
    if unknown:
        raise ValueError(f"неизвестные параметры стратегии: {sorted(unknown)}")
    return dataclasses.replace(base, **overrides)


def exit_reason(db: Database, p: PaperPosition, params: ScanParams, cfg: PaperConfig, now: float) -> str | None:
    """Те же условия выхода, что и для реальных связок (низкий спред, смена знака, риск ликвидации) + предельный срок."""
    pos = p.as_position()
    alerts = check_spread_alerts(db, pos, params, now) + check_liquidation(db, pos, params, now)
    if alerts:
        return alerts[0].kind
    if now - p.opened_at > cfg.max_hold_days * 86400:
        return "max_hold"
    return None


def try_open(db: Database, opp: Opportunity, notional: float, params: ScanParams, now: float,
             strategy: str = "baseline") -> PaperPosition | None:
    """Вход по реальным стаканам: лонг покупает по asks, шорт продаёт по bids."""
    since = now - params.max_data_age_sec
    bl, bs = db.latest_orderbook(opp.symbol, opp.long_ex, since), db.latest_orderbook(opp.symbol, opp.short_ex, since)
    if not bl or not bs:
        return None
    sb = slippage_pct(bl[0], bl[1], "buy", notional)
    ss = slippage_pct(bs[0], bs[1], "sell", notional)
    if sb is None or ss is None:
        return None
    mid_l, mid_s = (bl[0][0][0] + bl[1][0][0]) / 2, (bs[0][0][0] + bs[1][0][0]) / 2
    qty = opp.quantity if (opp.quantity and abs(notional - opp.notional) < 1e-9) else notional / mid_l
    pid = db.open_paper(opp.symbol, opp.long_ex, opp.short_ex, notional, qty, now, mid_l, mid_s, sb, ss, opp.spread_apr, strategy)
    return PaperPosition.from_row(db.query(f"SELECT {db.PAPER_COLS} FROM paper_positions WHERE id=?", (pid,))[0])


def close_position(db: Database, p: PaperPosition, reason: str, params: ScanParams, cfg: PaperConfig,
                   now: float) -> PaperEvent:
    q = quote_for_exit(db, p, now, params.max_data_age_sec)
    closing = dataclasses.replace(p, closed_at=now)
    results = evaluate_position(db, closing, params, cfg.scenarios, now, q)
    db.close_paper(p.id, now, reason, q.mid_long if q else None, q.mid_short if q else None,
                   q.slip_sell_long if q else None, q.slip_buy_short if q else None,
                   [(r.scenario, r.funding, r.fees, r.price_pnl, r.net) for r in results])
    closed = PaperPosition.from_row(db.query(f"SELECT {db.PAPER_COLS} FROM paper_positions WHERE id=?", (p.id,))[0])
    return PaperEvent("close", closed, reason, tuple(results), thin_exit=bool(q and q.thin))


def step(db: Database, params: ScanParams, cfg: PaperConfig, now: float) -> list[PaperEvent]:
    """Шаг для всех стратегий: у каждой свои параметры фильтров/выхода, свой капитал и свои позиции."""
    events: list[PaperEvent] = []
    known = {n for n, _ in cfg.strategies}
    for row in db.paper_positions(closed=False):                      # стратегию убрали из конфига — позиция не должна зависнуть
        p = PaperPosition.from_row(row)
        if p.strategy not in known:
            events.append(close_position(db, p, "strategy_removed", params, cfg, now))
    for name, overrides in cfg.strategies:
        events += _step_strategy(db, name, variant_params(params, overrides), cfg, now)
    return events


def _step_strategy(db: Database, strategy: str, params: ScanParams, cfg: PaperConfig, now: float) -> list[PaperEvent]:
    """Закрыть то, что пора, затем открыть новые связки по лучшим сигналам (если есть место и капитал)."""
    events: list[PaperEvent] = []
    for row in db.paper_positions(closed=False, strategy=strategy):
        p = PaperPosition.from_row(row)
        reason = exit_reason(db, p, params, cfg, now)
        if reason:
            events.append(close_position(db, p, reason, params, cfg, now))

    open_pos = [PaperPosition.from_row(r) for r in db.paper_positions(closed=False, strategy=strategy)]
    if len(open_pos) >= cfg.max_positions:
        return events
    blocked = {p.symbol for p in open_pos}
    cooldown = cfg.reopen_cooldown_hours * 3600
    closed = [PaperPosition.from_row(r) for r in db.paper_positions(closed=True, strategy=strategy)]
    blocked |= {p.symbol for p in closed if now - p.closed_at < cooldown}
    free = cfg.capital_usd - sum(p.notional for p in open_pos)
    for best, _alts in group_by_symbol(scan(db, params, now)):
        if len(open_pos) >= cfg.max_positions:
            break
        n = min(best.notional, free)
        if best.symbol in blocked or n < max(params.min_notional_usd, best.min_notional):
            continue
        p = try_open(db, best, n, params, now, strategy)
        if p:
            events.append(PaperEvent("open", p))
            open_pos.append(p)
            free -= n
    return events


@dataclass(frozen=True)
class StrategyStats:
    closed: int
    open: int
    totals: dict            # сценарий -> (сумма net, число сделок в плюсе)


class OpenItem(NamedTuple):
    position: PaperPosition
    results: tuple[Result, ...]        # оценка «если закрыть сейчас» по сценариям (с разбивкой на компоненты)
    has_book: bool                     # был ли свежий стакан для оценки выхода
    spread_now: float | None           # текущий спред связки, APR (доли)
    spread_avg: float | None           # средний фактический спред с момента открытия, APR


@dataclass(frozen=True)
class PaperSummary:
    capital: float
    used: float
    scenarios: tuple[str, ...]
    open: tuple[OpenItem, ...]
    closed_count: int
    totals: dict                                                            # сценарий -> (сумма net, число в плюсе)
    recent: tuple[tuple[PaperPosition, dict], ...]                         # последние закрытые: (позиция, {сценарий: net})
    by_strategy: dict = None                                                # имя -> StrategyStats (по всем стратегиям)
    strategy: str | None = None                                             # None — все
    components: dict = None                                                 # id закрытой позиции -> {сценарий: (фандинг, комиссии, цены)}
    overrides: dict = None                                                  # имя стратегии -> её переопределения параметров


def summarize(db: Database, params: ScanParams, cfg: PaperConfig, now: float, recent_n: int = 5,
              strategy: str | None = None) -> PaperSummary:
    names = tuple(s.name for s in cfg.scenarios)
    by_pos: dict[int, dict[str, float]] = {}
    comps: dict[int, dict[str, tuple[float, float, float]]] = {}
    for pid, scen, fund, fees, price, net in db.paper_results():
        by_pos.setdefault(pid, {})[scen] = net
        comps.setdefault(pid, {})[scen] = (fund, fees, price)

    def totals_of(closed):
        return {n: (sum(by_pos.get(p.id, {}).get(n, 0.0) for p in closed),
                    sum(1 for p in closed if by_pos.get(p.id, {}).get(n, 0.0) > 0)) for n in names}

    all_closed = [PaperPosition.from_row(r) for r in db.paper_positions(closed=True)]
    all_open = [PaperPosition.from_row(r) for r in db.paper_positions(closed=False)]
    strat_names = list(dict.fromkeys([n for n, _ in cfg.strategies] + [p.strategy for p in all_closed + all_open]))
    by_strategy = {n: StrategyStats(sum(1 for p in all_closed if p.strategy == n),
                                    sum(1 for p in all_open if p.strategy == n),
                                    totals_of([p for p in all_closed if p.strategy == n])) for n in strat_names}

    sel = lambda ps: [p for p in ps if strategy is None or p.strategy == strategy]
    open_items = []
    for p in sel(all_open):
        q = quote_for_exit(db, p, now, params.max_data_age_sec)
        raw = accrued_funding(db, p.as_position(), now, 3 * params.poll_interval_sec)
        hours = (now - p.opened_at) / 3600
        avg = raw / (p.notional * hours / 8760) if hours > 0.05 else None
        hist = db.pair_history(p.symbol, p.long_ex, p.short_ex, now - params.max_data_age_sec)
        open_items.append(OpenItem(p, tuple(evaluate_position(db, p, params, cfg.scenarios, now, q)), q is not None,
                                   hist[-1][1] if hist else None, avg))
    closed = sel(all_closed)
    recent = tuple((p, by_pos.get(p.id, {})) for p in closed[-recent_n:][::-1])
    n_strat = 1 if strategy else max(len(cfg.strategies), 1)
    return PaperSummary(cfg.capital_usd * n_strat, sum(i.position.notional for i in open_items), names, tuple(open_items),
                        len(closed), totals_of(closed), recent, by_strategy, strategy, comps, dict(cfg.strategies))
