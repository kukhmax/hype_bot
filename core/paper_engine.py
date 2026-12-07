"""Движок paper-торговли: автоматическое открытие по сигналам и закрытие по правилам выхода."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from core.alerts import check_liquidation, check_spread_alerts
from core.costs import slippage_pct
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


@dataclass(frozen=True)
class PaperEvent:
    kind: str                           # open | close
    position: PaperPosition
    reason: str | None = None
    results: tuple[Result, ...] = ()
    thin_exit: bool = False             # стакан на выходе не вмещал объём (подставлено консервативное проскальзывание)


def exit_reason(db: Database, p: PaperPosition, params: ScanParams, cfg: PaperConfig, now: float) -> str | None:
    """Те же условия выхода, что и для реальных связок (низкий спред, смена знака, риск ликвидации) + предельный срок."""
    pos = p.as_position()
    alerts = check_spread_alerts(db, pos, params, now) + check_liquidation(db, pos, params, now)
    if alerts:
        return alerts[0].kind
    if now - p.opened_at > cfg.max_hold_days * 86400:
        return "max_hold"
    return None


def try_open(db: Database, opp: Opportunity, notional: float, params: ScanParams, now: float) -> PaperPosition | None:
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
    pid = db.open_paper(opp.symbol, opp.long_ex, opp.short_ex, notional, qty, now, mid_l, mid_s, sb, ss, opp.spread_apr)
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
    """Один шаг: закрыть то, что пора, затем открыть новые связки по лучшим сигналам (если есть место и капитал)."""
    events: list[PaperEvent] = []
    for row in db.paper_positions(closed=False):
        p = PaperPosition.from_row(row)
        reason = exit_reason(db, p, params, cfg, now)
        if reason:
            events.append(close_position(db, p, reason, params, cfg, now))

    open_pos = [PaperPosition.from_row(r) for r in db.paper_positions(closed=False)]
    if len(open_pos) >= cfg.max_positions:
        return events
    blocked = {p.symbol for p in open_pos}
    cooldown = cfg.reopen_cooldown_hours * 3600
    blocked |= {PaperPosition.from_row(r).symbol for r in db.paper_positions(closed=True)
                if now - PaperPosition.from_row(r).closed_at < cooldown}
    free = cfg.capital_usd - sum(p.notional for p in open_pos)
    for best, _alts in group_by_symbol(scan(db, params, now)):
        if len(open_pos) >= cfg.max_positions:
            break
        n = min(best.notional, free)
        if best.symbol in blocked or n < max(params.min_notional_usd, best.min_notional):
            continue
        p = try_open(db, best, n, params, now)
        if p:
            events.append(PaperEvent("open", p))
            open_pos.append(p)
            free -= n
    return events


@dataclass(frozen=True)
class PaperSummary:
    capital: float
    used: float
    scenarios: tuple[str, ...]
    open: tuple[tuple[PaperPosition, tuple[Result, ...], bool], ...]       # (позиция, оценка «если закрыть сейчас», есть ли свежий стакан)
    closed_count: int
    totals: dict                                                            # сценарий -> (сумма net, число в плюсе)
    recent: tuple[tuple[PaperPosition, dict], ...]                         # последние закрытые: (позиция, {сценарий: net})


def summarize(db: Database, params: ScanParams, cfg: PaperConfig, now: float, recent_n: int = 5) -> PaperSummary:
    names = tuple(s.name for s in cfg.scenarios)
    open_items = []
    for row in db.paper_positions(closed=False):
        p = PaperPosition.from_row(row)
        q = quote_for_exit(db, p, now, params.max_data_age_sec)
        open_items.append((p, tuple(evaluate_position(db, p, params, cfg.scenarios, now, q)), q is not None))
    by_pos: dict[int, dict[str, float]] = {}
    for pid, scen, _f, _fe, _pp, net in db.paper_results():
        by_pos.setdefault(pid, {})[scen] = net
    closed = [PaperPosition.from_row(r) for r in db.paper_positions(closed=True)]
    totals = {n: (sum(by_pos.get(p.id, {}).get(n, 0.0) for p in closed),
                  sum(1 for p in closed if by_pos.get(p.id, {}).get(n, 0.0) > 0)) for n in names}
    recent = tuple((p, by_pos.get(p.id, {})) for p in closed[-recent_n:][::-1])
    return PaperSummary(cfg.capital_usd, sum(p.notional for p, _r, _q in open_items), names, tuple(open_items),
                        len(closed), totals, recent)
