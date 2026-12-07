import pytest

from core.paper import DEFAULT_SCENARIOS, PaperPosition, Quote, Scenario, evaluate_position, quote_for_exit, scenario_result
from core.scanner import ScanParams
from exchanges.base import FundingRate, OrderBook
from storage.db import Database

BASE, STRESS, WORST = DEFAULT_SCENARIOS


def pos(**kw):
    d = dict(id=1, symbol="X", long_ex="a", short_ex="b", notional=1000.0, quantity=10.0, opened_at=0.0, closed_at=None,
             close_reason=None, mid_long0=100.0, mid_short0=100.0, slip_buy_long0=0.001, slip_sell_short0=0.001, spread_apr0=0.5)
    d.update(kw)
    return PaperPosition(**d)


def test_scenarios_are_ordered_by_pessimism():
    p = pos()
    q = Quote(100.0, 100.0, 0.001, 0.001)
    nets = [scenario_result(p, sc, 5.0, 0.0004, 0.0004, q).net for sc in DEFAULT_SCENARIOS]
    assert nets[0] > nets[1] > nets[2]


def test_base_math_exact():
    # вход: лонг buy 100.1, шорт sell 99.9; выход: лонг sell 99.9, шорт buy 100.1 при тех же mid, slip 0.1%
    r = scenario_result(pos(), BASE, 4.0, 0.0004, 0.0004, Quote(100.0, 100.0, 0.001, 0.001))
    assert r.price_pnl == pytest.approx(10 * ((99.9 - 100.1) + (99.9 - 100.1)))     # -4.0
    assert r.fees == pytest.approx(1000 * 0.0008 * 2) and r.funding == 4.0
    assert r.net == pytest.approx(4.0 - 4.0 - 1.6)


def test_basis_move_is_pnl():
    # цена шорт-биржи выросла на 1% относительно лонг-биржи -> шорт теряет
    r = scenario_result(pos(slip_buy_long0=0, slip_sell_short0=0), BASE, 0.0, 0, 0, Quote(100.0, 101.0, 0, 0))
    assert r.price_pnl == pytest.approx(-10.0)


def test_funding_haircut_only_on_gains():
    s = Scenario("t", funding_haircut=0.5)
    assert scenario_result(pos(), s, 10.0, 0, 0, None).funding == 5.0
    assert scenario_result(pos(), s, -10.0, 0, 0, None).funding == -10.0      # убыток по фандингу не уменьшаем


def test_no_exit_quote_fallback():
    r = scenario_result(pos(), BASE, 0.0, 0, 0, None)
    assert r.price_pnl == pytest.approx(10 * ((100 * (1 - 0.001) - 100 * 1.001) + (100 * 0.999 - 100 * 1.001)))


async def test_exit_quote_and_evaluate_from_db():
    db = Database(":memory:")
    for t in range(0, 3601, 60):
        await db.save_funding([FundingRate("a", "X", 0.05 / 8760, 1, ts=float(t)), FundingRate("b", "X", 0.50 / 8760, 1, ts=float(t))])
    for ex in "ab":
        await db.save_orderbooks([OrderBook(ex, "X", [(99.99, 1000)], [(100.01, 1000)], ts=3600.0)])
    p = pos(quantity=10)
    q = quote_for_exit(db, p, 3600.0, 600.0)
    assert q and not q.thin and q.mid_long == pytest.approx(100.0)
    assert quote_for_exit(db, p, 99999.0, 600.0) is None                       # книги устарели
    thin = pos(notional=1e9)
    assert quote_for_exit(db, thin, 3600.0, 600.0).thin
    res = evaluate_position(db, p, ScanParams(poll_interval_sec=60, fees={"a": 0, "b": 0}), DEFAULT_SCENARIOS, 3600.0, q)
    assert [r.scenario for r in res] == ["base", "stress", "worst"] and res[0].funding > 0
