"""Сканер: ищет связки лонг/шорт с устойчивым спредом и положительной чистой доходностью."""
from __future__ import annotations

import math
import time
from fractions import Fraction
from dataclasses import dataclass
from itertools import permutations

from core.costs import round_trip_cost_pct, slippage_pct
from storage.db import Database


@dataclass(frozen=True)
class ScanParams:
    entry_threshold_apr: float = 0.30
    min_persist_hours: float = 3.0
    max_payback_days: float = 3.0
    hold_days: float = 7.0              # горизонт, на котором считаем чистую доходность
    notional_usd: float = 1000.0        # желаемый номинал одной ноги (потолок рекомендации)
    min_notional_usd: float = 200.0     # меньше — связка не стоит комиссий и внимания
    max_data_age_sec: float = 600.0
    poll_interval_sec: float = 120.0
    fees: dict | None = None            # taker-комиссии по биржам, доля
    # сопровождение связок (этап 3)
    exit_threshold_apr: float = 0.10    # спред ниже этого значения...
    exit_persist_hours: float = 3.0     # ...столько часов подряд -> алерт на выход
    flip_persist_hours: float = 1.0     # спред < 0 столько часов подряд -> алерт «связка теряет деньги»
    alert_cooldown_hours: float = 6.0
    max_slippage_pct: float = 0.01      # проскальзывание вход+выход по обеим ногам больше — размер уменьшаем, иначе пропуск
    max_basis_pct: float = 0.05         # цены на биржах расходятся сильнее — скорее всего разные активы/сбой данных: не торгуем
    require_exchange: str | None = None  # торговать только связки, в которых участвует эта биржа (напр. lighter: нулевые комиссии)
    switch_gain_ratio: float = 2.0      # перекладка оправдана, если выигрыш за горизонт ≥ ratio × издержки
    maintenance_margin: float = 0.01    # консервативная оценка поддерживающей маржи
    liq_warn_fraction: float = 0.7      # алерт, когда цена прошла эту долю пути до ликвидации ноги

    def fee(self, ex: str) -> float:
        return (self.fees or {}).get(ex, 0.0005)


@dataclass(frozen=True)
class Opportunity:
    symbol: str
    long_ex: str
    short_ex: str
    spread_apr: float
    notional: float
    cost_pct: float
    daily_income: float
    payback_days: float
    net_hold: float
    persisted_hours: float
    depth_limited: bool = False         # объём урезан до глубины стакана
    quantity: float | None = None       # размер каждой ноги в монетах (None — лимиты бирж неизвестны)
    min_notional: float = 0.0           # минимум биржи по этой связке, USD (0 — неизвестен)
    basis_pct: float = 0.0              # невыгодная разница цен между биржами при входе, доля (входит в cost_pct)

    @property
    def key(self) -> str:
        return f"{self.symbol}:{self.long_ex}:{self.short_ex}"


def latest_rates(db: Database, now: float, p: ScanParams,
                 exclude: frozenset | set = frozenset()) -> dict[str, dict[str, float]]:
    """{symbol: {exchange: apr}} по свежим снимкам; exclude — пары (биржа, монета), которые не учитываем."""
    out: dict[str, dict[str, float]] = {}
    for ex, sym, apr, _mark, _ts in db.latest_funding(now - p.max_data_age_sec):
        if (ex, sym) not in exclude:
            out.setdefault(sym, {})[ex] = apr
    return out


def all_spreads(rates: dict[str, dict[str, float]]) -> list[tuple[str, str, str, float]]:
    """Лучшая связка по каждой монете: (symbol, long_ex, short_ex, spread_apr), по убыванию спреда."""
    res = []
    for sym, by_ex in rates.items():
        if len(by_ex) < 2:
            continue
        long_ex = min(by_ex, key=by_ex.get)     # лонг там, где фандинг ниже
        short_ex = max(by_ex, key=by_ex.get)    # шорт там, где выше
        res.append((sym, long_ex, short_ex, by_ex[short_ex] - by_ex[long_ex]))
    return sorted(res, key=lambda x: x[3], reverse=True)


MAX_LOOKBACK_SEC = 24 * 3600


def sustained_hours(db: Database, symbol: str, long_ex: str, short_ex: str,
                    now: float, p: ScanParams) -> float | None:
    """Сколько часов спред держится выше порога. None, если условие устойчивости не выполнено."""
    need = p.min_persist_hours * 3600
    tol = 2 * p.poll_interval_sec
    # смотрим глубже требуемого окна (до 24 ч), чтобы показать реальную длительность, а не минимум
    hist = db.pair_history(symbol, long_ex, short_ex, now - max(need + tol, MAX_LOOKBACK_SEC))
    if not hist:
        return None
    # идём от свежих к старым, пока спред выше порога
    run_start = None
    for ts, spread in reversed(hist):
        if spread < p.entry_threshold_apr:
            break
        run_start = ts
    if run_start is None:
        return None
    held = now - run_start
    # истории должно хватать на всё окно (иначе данных ещё мало)
    if need > 0 and (hist[0][0] > now - need + tol or held < need - tol):
        return None
    return held / 3600


LIMITS_MAX_AGE_SEC = 24 * 3600
SIZE_STEPS = (1.0, 0.75, 0.5, 0.35, 0.25, 0.15, 0.1)


def _leg_slippage(bl, bs, n: float) -> tuple[float, float] | None:
    """Суммарное проскальзывание за вход+выход по лонг-ноге и шорт-ноге; None — глубины не хватает.
    лонг: вход buy / выход sell; шорт: вход sell / выход buy."""
    legs = []
    for (bids, asks), entry, exit_ in ((bl, "buy", "sell"), (bs, "sell", "buy")):
        a, b = slippage_pct(bids, asks, entry, n), slippage_pct(bids, asks, exit_, n)
        if a is None or b is None:
            return None
        legs.append(a + b)
    return legs[0], legs[1]


def entry_basis_pct(bl, bs) -> float:
    """Невыгодная разница цен при входе: лонг-биржа дороже шорт-биржи (покупаем дороже, продаём дешевле).
    Выгодную разницу не засчитываем — консервативно: к моменту выхода она может исчезнуть."""
    mid = lambda b: (b[0][0][0] + b[1][0][0]) / 2          # b = (bids, asks)
    ml, ms = mid(bl), mid(bs)
    return max((ml - ms) / ((ml + ms) / 2), 0.0)


def _lcm_step(steps: list[float]) -> float:
    fr = [Fraction(str(x)).limit_denominator(10**9) for x in steps if x > 0]
    out = fr[0]
    for f in fr[1:]:
        out = Fraction(math.lcm(out.numerator, f.numerator), math.gcd(out.denominator, f.denominator))
    return float(out)


def size_rules(limits: list, price: float) -> tuple[float, float]:
    """(общий шаг размера, минимальный размер) в монетах для обеих ног; (0, 0) — лимиты неизвестны.
    Количество монет на ногах одинаково (дельта-нейтрально), поэтому берём самый строгий минимум и общий шаг."""
    ls = [x for x in limits if x]
    if not ls or price <= 0:
        return 0.0, 0.0
    step = _lcm_step([x.step_base for x in ls]) or 0.0
    min_qty = max(max(x.min_base, x.min_quote / price) for x in ls)
    if step:
        min_qty = math.ceil(min_qty / step - 1e-9) * step
    return step, min_qty


def evaluate(db: Database, symbol: str, long_ex: str, short_ex: str, spread_apr: float,
             now: float, p: ScanParams, limits: dict | None = None) -> Opportunity | None:
    if spread_apr < p.entry_threshold_apr:
        return None
    hours = sustained_hours(db, symbol, long_ex, short_ex, now, p)
    if hours is None:
        return None
    since = now - p.max_data_age_sec
    bl, bs = db.latest_orderbook(symbol, long_ex, since), db.latest_orderbook(symbol, short_ex, since)
    if not bl or not bs:
        return None
    # минимальные размеры ордеров бирж (в монетах) -> общий шаг и минимум
    if limits is None:
        limits = db.market_limits(now - LIMITS_MAX_AGE_SEC)
    price = (bl[0][0][0] + bl[1][0][0]) / 2
    step, min_qty = size_rules([limits.get((long_ex, symbol)), limits.get((short_ex, symbol))], price)
    # ищем наибольший объём ≤ желаемого, который вмещают стаканы обеих бирж и допускают лимиты
    for frac in SIZE_STEPS:
        n = p.notional_usd * frac
        if n < p.min_notional_usd:
            return None
        qty = None
        if step:
            qty = math.floor(n / price / step + 1e-9) * step
            if qty < min_qty - 1e-12 or qty <= 0:
                return None             # рынок требует больше, чем мы готовы вложить: открыть нельзя
            n = qty * price
        legs = _leg_slippage(bl, bs, n)
        if legs is not None and sum(legs) <= p.max_slippage_pct:
            break
    else:
        return None
    ml, ms = (bl[0][0][0] + bl[1][0][0]) / 2, (bs[0][0][0] + bs[1][0][0]) / 2
    if abs(ml - ms) / ((ml + ms) / 2) > p.max_basis_pct:
        return None
    basis = entry_basis_pct(bl, bs)
    cost_pct = round_trip_cost_pct(p.fee(long_ex), p.fee(short_ex), legs[0], legs[1]) + basis
    daily = n * spread_apr / 365
    cost = n * cost_pct
    if daily <= 0:
        return None
    payback = cost / daily
    net = daily * p.hold_days - cost
    if net <= 0 or payback > p.max_payback_days:
        return None
    return Opportunity(symbol, long_ex, short_ex, spread_apr, n, cost_pct, daily, payback, net, hours,
                       depth_limited=frac < 1, basis_pct=basis, quantity=qty, min_notional=min_qty * price)


def scan(db: Database, p: ScanParams, now: float | None = None) -> list[Opportunity]:
    now = now or time.time()
    rates = latest_rates(db, now, p)
    # перебираем все пары бирж, а не только лучшую, — вторая пара может пройти фильтры
    found = []
    limits = db.market_limits(now - LIMITS_MAX_AGE_SEC)
    for sym, by_ex in rates.items():
        for long_ex, short_ex in permutations(by_ex, 2):
            if p.require_exchange and p.require_exchange not in (long_ex, short_ex):
                continue
            spread = by_ex[short_ex] - by_ex[long_ex]
            op = evaluate(db, sym, long_ex, short_ex, spread, now, p, limits)
            if op:
                found.append(op)
    return sorted(found, key=lambda o: o.net_hold, reverse=True)


def group_by_symbol(ops: list[Opportunity]) -> list[tuple[Opportunity, list[Opportunity]]]:
    """[(лучшая связка по монете, остальные варианты)], монеты — по убыванию чистой доходности.
    ops должен быть отсортирован по net_hold (как возвращает scan)."""
    groups: dict[str, list[Opportunity]] = {}
    for o in ops:
        groups.setdefault(o.symbol, []).append(o)
    return [(v[0], v[1:]) for v in groups.values()]
