import pytest

from core.alerts import check_liquidation, liquidation_distance
from core.positions import Position, reference_price
from core.scanner import ScanParams
from exchanges.base import FundingRate
from storage.db import Database

P = ScanParams(maintenance_margin=0.01, liq_warn_fraction=0.7)


def test_distance():
    assert liquidation_distance(2, 0.01) == pytest.approx(0.49)
    assert liquidation_distance(3, 0.01) == pytest.approx(1 / 3 - 0.01)


def test_reference_price_fallback():
    marks = {("a", "BTC"): 100.0, ("b", "BTC"): None, ("c", "BTC"): 102.0}
    assert reference_price(marks, "a", "BTC") == 100.0
    assert reference_price(marks, "b", "BTC") == 101.0
    assert reference_price(marks, "a", "ETH") is None


async def setup(price_a, price_b, lev=3):
    db = Database(":memory:")
    await db.save_funding([FundingRate("a", "BTC", 0.0, 1, price_a, ts=1000),
                           FundingRate("b", "BTC", 0.0, 1, price_b, ts=1000)])
    pid = db.open_position("BTC", "a", "b", 500, lev, 0, 100.0, 100.0)   # лонг a, шорт b
    return db, Position.from_row(db.get_position(pid))


async def test_no_alert_small_move():
    db, p = await setup(95, 95)
    assert check_liquidation(db, p, P, 1000) == []


async def test_long_leg_alert_on_drop():
    db, p = await setup(70, 70)                 # -30% при 3x (ликвидация ≈ -32%)
    al = check_liquidation(db, p, P, 1000)
    assert [a.kind for a in al] == ["liquidation_лонг"] and "a" in al[0].text


async def test_short_leg_alert_on_pump():
    db, p = await setup(130, 130)
    assert [a.kind for a in check_liquidation(db, p, P, 1000)] == ["liquidation_шорт"]


async def test_missing_entry_skipped():
    db, p = await setup(70, 70)
    p = Position(**{**p.__dict__, "entry_long_px": None})
    assert check_liquidation(db, p, P, 1000) == []


def test_reference_price_ignores_other_scale_markets():
    from core.positions import reference_price
    marks = {("extended", "NOT"): 0.2824, ("hyperliquid", "NOT"): 0.000283, ("lighter", "NOT"): None}
    assert reference_price(marks, "lighter", "NOT") == pytest.approx(0.14134, rel=1e-3)          # без входа — как раньше
    assert reference_price(marks, "lighter", "NOT", entry=0.2823) == pytest.approx(0.2824)       # масштаб HL отброшен
    assert reference_price({("hyperliquid", "NOT"): 0.000283}, "lighter", "NOT", entry=0.2823) is None
