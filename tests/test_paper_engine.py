import pytest

from core.collector import collect_once
from core.paper import PaperPosition
from core.paper_engine import PaperConfig, step
from core.scanner import ScanParams
from exchanges.base import BaseExchange, FundingRate, OrderBook
from storage.db import Database

H = 3600.0
NOW = 10 * H
P = ScanParams(min_persist_hours=1, poll_interval_sec=60, fees={"a": 0.0004, "b": 0.0004})
CFG = PaperConfig(capital_usd=1000, max_positions=2, reopen_cooldown_hours=3, max_hold_days=14)


async def feed(db, t0, t1, apr_long, apr_short, sym="X", px=100.0, step_=60):
    """Фандинг за [t0,t1] (a — лонг-нога с apr_long, b — шорт-нога с apr_short) и стаканы на момент t1."""
    t = t0
    while t <= t1:
        await db.save_funding([FundingRate("a", sym, apr_long / 8760, 1, px, ts=t),
                               FundingRate("b", sym, apr_short / 8760, 1, px, ts=t)])
        t += step_
    for ex in "ab":
        await db.save_orderbooks([OrderBook(ex, sym, [(px - 0.01, 5000)], [(px + 0.01, 5000)], ts=t1)])


async def test_opens_on_signal_once():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    ev = step(db, P, CFG, NOW)
    assert [e.kind for e in ev] == ["open"] and ev[0].position.symbol == "X"
    assert ev[0].position.notional == 1000 and ev[0].position.quantity == pytest.approx(10.0, rel=1e-3)
    assert step(db, P, CFG, NOW + 60) == []                       # повторно ту же монету не открываем
    assert len(db.paper_positions(closed=False)) == 1


async def test_capital_and_max_positions():
    db = Database(":memory:")
    for sym in ("X", "Y", "Z"):
        await feed(db, NOW - 2 * H, NOW, 0.05, 0.50, sym=sym)
    cfg = PaperConfig(capital_usd=1500, max_positions=3)
    ev = step(db, P, cfg, NOW)
    notionals = sorted(e.position.notional for e in ev)
    assert notionals == [500, 1000] and len(ev) == 2              # капитал $1500 ограничивает: 1000 + 500
    cfg2 = PaperConfig(capital_usd=5000, max_positions=2)
    db2 = Database(":memory:")
    for sym in ("X", "Y", "Z"):
        await feed(db2, NOW - 2 * H, NOW, 0.05, 0.50, sym=sym)
    assert len(step(db2, P, cfg2, NOW)) == 2                       # лимит позиций


async def test_closes_on_low_spread_with_scenarios_ordered():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    step(db, P, CFG, NOW)
    later = NOW + 5 * H
    await feed(db, NOW + 60, later, 0.05, 0.08)                    # спред упал до 3% на 5 часов
    ev = step(db, P, CFG, later)
    assert [e.kind for e in ev] == ["close"] and ev[0].reason == "low_spread"
    res = {r.scenario: r for r in ev[0].results}
    assert set(res) == {"base", "stress", "worst"}
    assert res["base"].net > res["stress"].net > res["worst"].net
    assert res["base"].funding > 0 and res["base"].fees > 0
    assert len(db.paper_results()) == 3
    p = PaperPosition.from_row(db.paper_positions(closed=True)[0])
    assert p.closed_at == later and p.close_reason == "low_spread"


async def test_cooldown_after_close_blocks_reopen():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    step(db, P, CFG, NOW)
    later = NOW + 5 * H
    await feed(db, NOW + 60, later, 0.05, 0.08)
    step(db, P, CFG, later)
    await feed(db, later + 60, later + 2 * H, 0.05, 0.50)          # спред снова высокий
    assert step(db, P, CFG, later + 2 * H) == []                   # 2 ч < кулдаун 3 ч
    await feed(db, later + 2 * H + 60, later + 4 * H + 60, 0.05, 0.50)
    ev = step(db, P, CFG, later + 4 * H + 60)                      # 4 ч > кулдаун 3 ч: можно открыть снова
    assert [e.kind for e in ev] == ["open"]


async def test_max_hold_closes():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    step(db, P, CFG, NOW)
    far = NOW + 15 * 86400
    await feed(db, far - H, far, 0.05, 0.50)
    ev = step(db, P, PaperConfig(max_hold_days=14), far)
    assert ev and ev[0].kind == "close" and ev[0].reason == "max_hold"


class Fake(BaseExchange):
    def __init__(self, name, rates):
        self.name, self._rates, self.asked = name, rates, []

    async def fetch_funding(self): return self._rates

    async def fetch_orderbook(self, symbol, depth=20):
        self.asked.append(symbol)
        return OrderBook(self.name, symbol, [(99.99, 1000)], [(100.01, 1000)])


async def test_collector_fetches_books_for_open_paper_positions():
    db = Database(":memory:")
    db.open_paper("OLD", "a", "b", 500, 5, 0.0, 100, 100, 0.001, 0.001, 0.5)
    mk = lambda ex, sym, apr: FundingRate(ex, sym, apr / 8760, 1, 100)
    a = Fake("a", [mk("a", "NEW", 0.6), mk("a", "OLD", 0.0)])
    b = Fake("b", [mk("b", "NEW", 0.0), mk("b", "OLD", 0.0)])
    await collect_once([a, b], db, top_n=1, notional=100)           # в топ-1 попадает NEW, OLD — только из-за paper
    assert "OLD" in a.asked and "OLD" in b.asked and "NEW" in a.asked


async def test_summary_and_telegram_text():
    from core.paper_engine import summarize
    from telegram.bot import format_paper_event, format_paper_summary
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    step(db, P, CFG, NOW)
    sm = summarize(db, P, CFG, NOW + 60)
    assert sm.closed_count == 0 and len(sm.open) == 1 and sm.used == 1000
    text = format_paper_summary(sm)
    assert "Открытые сейчас" in text and "обычный" in text and "худший" in text
    later = NOW + 5 * H
    await feed(db, NOW + 60, later, 0.05, 0.08)
    closed_ev = step(db, P, CFG, later)[0]
    assert "Закрыта" in format_paper_event(closed_ev) and "спред упал ниже порога" in format_paper_event(closed_ev)
    sm2 = summarize(db, P, CFG, later)
    assert sm2.closed_count == 1 and not sm2.open and sm2.used == 0
    total_base = sm2.totals["base"][0]
    assert total_base == pytest.approx(sum(r.net for r in closed_ev.results if r.scenario == "base"))
    assert sm2.totals["base"][0] > sm2.totals["stress"][0] > sm2.totals["worst"][0]
    assert "Последние закрытые" in format_paper_summary(sm2)


def test_html_safe_paper_texts():
    import re
    from core.paper import PaperPosition
    from core.paper_engine import PaperSummary
    from telegram.bot import format_paper_summary
    pos = PaperPosition(1, "A<b>&<i>", "a", "b", 500, 5, 0.0, 3600.0, "low<x>", 100, 100, 0, 0, 0.5)
    sm = PaperSummary(1000, 0, ("base",), (), 1, {"base": (1.0, 1)}, ((pos, {"base": 1.0}),))
    tags = set(re.findall(r"</?([a-zA-Z]+)", format_paper_summary(sm)))
    assert tags <= {"b"}


async def test_strategies_trade_independently():
    from core.paper_engine import summarize
    from telegram.bot import format_paper_summary
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)          # спред 45%, окупаемость ≈1,4 дня, истории 2 ч
    cfg = PaperConfig(capital_usd=1000, max_positions=2, strategies=(
        ("baseline", {}), ("payback_1d", {"max_payback_days": 1.0}), ("persist_6h", {"min_persist_hours": 6.0}),
        ("loose", {"min_persist_hours": 1.0, "max_payback_days": 5.0})))
    p1 = ScanParams(min_persist_hours=1, poll_interval_sec=60, max_payback_days=3.0, fees={"a": 0.0004, "b": 0.0004})
    ev = step(db, p1, cfg, NOW)
    opened = sorted(e.position.strategy for e in ev if e.kind == "open")
    assert opened == ["baseline", "loose"]                 # payback_1d и persist_6h фильтры не прошли
    assert step(db, p1, cfg, NOW + 60) == []               # у каждой стратегии монета уже занята
    sm = summarize(db, p1, cfg, NOW + 60)
    assert set(sm.by_strategy) == {"baseline", "payback_1d", "persist_6h", "loose"}
    assert sm.by_strategy["baseline"].open == 1 and sm.by_strategy["payback_1d"].open == 0
    one = summarize(db, p1, cfg, NOW + 60, strategy="loose")
    assert len(one.open) == 1 and one.capital == 1000 and one.open[0][0].strategy == "loose"
    text = format_paper_summary(sm)
    assert "сравнение стратегий" in text and "payback_1d" in text
    assert "стратегия loose" in format_paper_summary(one)


async def test_each_strategy_has_own_capital():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    cfg = PaperConfig(capital_usd=1000, max_positions=1, strategies=(("s1", {}), ("s2", {})))
    ev = step(db, P, cfg, NOW)
    assert sorted((e.position.strategy, e.position.notional) for e in ev) == [("s1", 1000), ("s2", 1000)]


def test_unknown_strategy_param_rejected():
    from core.paper_engine import variant_params
    with pytest.raises(ValueError):
        variant_params(P, {"max_paybak_days": 1})


async def test_breakdown_for_open_and_closed_positions():
    from core.paper_engine import summarize
    from telegram.bot import format_paper_summary
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    cfg = PaperConfig(capital_usd=1000, max_positions=1, strategies=(("baseline", {}),))
    step(db, P, cfg, NOW)
    later = NOW + 3 * H
    await feed(db, NOW + 60, later, 0.05, 0.35)               # спред просел с 45% до 30%
    sm = summarize(db, P, cfg, later, strategy="baseline")
    item = sm.open[0]
    assert item.spread_now == pytest.approx(0.30, abs=1e-6)
    assert item.spread_avg == pytest.approx(0.30, abs=0.02)   # фактический средний спред за время удержания
    text = format_paper_summary(sm)
    assert "при входе 45% → сейчас 30% (в среднем за время 30%)" in text
    assert "фандинг +" in text and "комиссии −" in text and "разница цен" in text and "жёсткий" in text
    base = item.results[0]
    assert base.funding > 0 and base.net == pytest.approx(base.funding + base.price_pnl - base.fees)
    # закрытая позиция: разбивка берётся из сохранённых результатов
    final = later + 6 * H
    await feed(db, later + 60, final, 0.05, 0.08)
    step(db, P, cfg, final)
    sm2 = summarize(db, P, cfg, final, strategy="baseline")
    assert sm2.closed_count == 1 and sm2.components[1]["base"][1] > 0
    t2 = format_paper_summary(sm2)
    assert "фандинг +" in t2 and "Последние закрытые" in t2 and "Почему закрыта" in t2


async def test_overview_stays_compact_and_points_to_detail():
    from core.paper_engine import summarize
    from telegram.bot import format_paper_summary
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    cfg = PaperConfig(capital_usd=1000, strategies=(("baseline", {}),))
    step(db, P, cfg, NOW)
    text = format_paper_summary(summarize(db, P, cfg, NOW + 60))
    assert "при входе" not in text and "/paper имя_стратегии" in text


def test_split_message_respects_limit():
    from telegram.bot import split_message
    text = "\n".join(f"строка {i} " + "x" * 90 for i in range(200))
    parts = split_message(text, 1000)
    assert all(len(p) <= 1000 for p in parts) and "\n".join(parts) == text and len(parts) > 10
    assert split_message("коротко") == ["коротко"]


async def test_require_exchange_and_fast_exit_strategies():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)                # пара a/b — без lighter
    cfg = PaperConfig(capital_usd=1000, max_positions=1, strategies=(
        ("baseline", {}), ("lighter_only", {"require_exchange": "lighter"}), ("on_a", {"require_exchange": "a"})))
    opened = sorted(e.position.strategy for e in step(db, P, cfg, NOW) if e.kind == "open")
    assert opened == ["baseline", "on_a"]                        # lighter_only: в связке нет lighter — не торгует


async def test_fast_exit_closes_earlier_than_baseline():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    cfg = PaperConfig(capital_usd=1000, max_positions=1, strategies=(
        ("baseline", {}), ("fast_exit", {"exit_threshold_apr": 0.30, "exit_persist_hours": 1.0})))
    step(db, P, cfg, NOW)
    later = NOW + 2 * H
    await feed(db, NOW + 60, later, 0.05, 0.20)                   # спред упал до 15%: ниже 30%, но выше 10%
    ev = step(db, P, cfg, later)
    assert [(e.kind, e.position.strategy, e.reason) for e in ev] == [("close", "fast_exit", "low_spread")]
    assert len(db.paper_positions(closed=False, strategy="baseline")) == 1    # baseline держит


def test_config_strategies_are_valid():
    import yaml
    import main
    cfg = yaml.safe_load(open("config.yaml"))
    names = [n for n, _ in main.make_paper_config(cfg).strategies]
    assert {"baseline", "persist_6h", "persist_12h", "persist_6h_liquid"} <= set(names)


async def test_removed_strategy_positions_are_closed():
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    both = PaperConfig(capital_usd=1000, max_positions=1, strategies=(("baseline", {}), ("old", {})))
    step(db, P, both, NOW)
    only = PaperConfig(capital_usd=1000, max_positions=1, strategies=(("baseline", {}),))
    ev = step(db, P, only, NOW + 60)
    assert [(e.kind, e.position.strategy, e.reason) for e in ev] == [("close", "old", "strategy_removed")]
    assert len(db.paper_positions(closed=False, strategy="old")) == 0


async def test_mismatched_prices_are_not_traded():
    """Цены бирж по «одной» монете расходятся в разы (разные активы/сбой данных) — не открываем."""
    db = Database(":memory:")
    await feed(db, NOW - 2 * H, NOW, 0.05, 0.50)
    ok = Database(":memory:")
    await feed(ok, NOW - 2 * H, NOW, 0.05, 0.50)
    assert [e.kind for e in step(ok, P, CFG, NOW)] == ["open"]          # контроль: с нормальными ценами открывается
    await db.save_orderbooks([OrderBook("b", "X", [(0.99, 5000)], [(1.01, 5000)], ts=NOW + 1)])
    assert step(db, P, CFG, NOW + 2) == []
