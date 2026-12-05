import pytest

from core.pnl import position_pnl
from core.positions import Position
from core.scanner import ScanParams
from exchanges.base import FundingRate
from storage.db import Database
from telegram.bot import format_pnl, format_positions

P = ScanParams(poll_interval_sec=60, fees={"a": 0.0, "b": 0.0004})


async def hist(db, apr_a, apr_b, t0, t1, step=60):
    t = t0
    while t <= t1:
        await db.save_funding([FundingRate("a", "BTC", apr_a / 8760, 1, ts=t),
                               FundingRate("b", "BTC", apr_b / 8760, 1, ts=t)])
        t += step


async def test_funding_and_fees():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 86400)                  # 1 сутки, спред 45% (шорт на b)
    pid = db.open_position("BTC", "a", "b", 1000, 2, 0)
    p = Position.from_row(db.get_position(pid))
    x = position_pnl(db, p, P, 86400)
    assert x.funding == pytest.approx(1000 * 0.45 / 365, rel=0.01)
    assert x.fees_entry == pytest.approx(0.4) and x.fees_exit == pytest.approx(0.4)
    assert x.net == pytest.approx(x.funding - 0.8)
    assert x.hours == 24
    assert "BTC" in format_positions([(p, x)]) and "$" in format_pnl(x)


async def test_negative_spread_loses():
    db = Database(":memory:")
    await hist(db, 0.50, 0.05, 0, 3600)                   # спред развернулся
    p = Position.from_row(db.get_position(db.open_position("BTC", "a", "b", 1000, 2, 0)))
    assert position_pnl(db, p, P, 3600).funding < 0


async def test_gap_ignored():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 600)
    await hist(db, 0.05, 0.50, 36000, 36600)              # бот молчал 10 ч
    p = Position.from_row(db.get_position(db.open_position("BTC", "a", "b", 1000, 2, 0)))
    full = 1000 * 0.45 * 37000 / (365 * 86400)
    assert position_pnl(db, p, P, 36600).funding < full / 10


async def test_closed_uses_close_time():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 7200)
    pid = db.open_position("BTC", "a", "b", 1000, 2, 0)
    db.close_position(pid, 3600)
    p = Position.from_row(db.get_position(pid))
    assert position_pnl(db, p, P, 7200).hours == 1
