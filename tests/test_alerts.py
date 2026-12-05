from core.alerts import check_spread_alerts
from core.positions import Position
from core.scanner import ScanParams
from exchanges.base import FundingRate
from storage.db import Database

H = 3600
P = ScanParams(poll_interval_sec=60, exit_threshold_apr=0.10, exit_persist_hours=3, flip_persist_hours=1)


async def hist(db, apr_long, apr_short, t0, t1, step=60):
    t = t0
    while t <= t1:
        await db.save_funding([FundingRate("a", "BTC", apr_long / 8760, 1, ts=t),
                               FundingRate("b", "BTC", apr_short / 8760, 1, ts=t)])
        t += step


def pos(db, opened=0):
    return Position.from_row(db.get_position(db.open_position("BTC", "a", "b", 500, 2, opened)))


async def test_healthy_no_alert():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 6 * H)
    assert check_spread_alerts(db, pos(db), P, 6 * H) == []


async def test_low_spread_alert():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 2 * H)
    await hist(db, 0.05, 0.08, 2 * H + 60, 6 * H)        # спред 3% последние ~4 ч
    al = check_spread_alerts(db, pos(db), P, 6 * H)
    assert [a.kind for a in al] == ["low_spread"] and "/close 1" in al[0].text


async def test_short_dip_no_alert():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 5 * H)
    await hist(db, 0.05, 0.08, 5 * H + 60, 6 * H)        # просадка всего час
    assert check_spread_alerts(db, pos(db), P, 6 * H) == []


async def test_flip_alert():
    db = Database(":memory:")
    await hist(db, 0.05, 0.50, 0, 4 * H)
    await hist(db, 0.30, 0.05, 4 * H + 60, 6 * H)        # знак сменился ~2 ч назад
    al = check_spread_alerts(db, pos(db), P, 6 * H)
    assert [a.kind for a in al] == ["flipped"]


async def test_new_position_ignores_old_history():
    db = Database(":memory:")
    await hist(db, 0.05, 0.08, 0, 6 * H)                 # спред был низким ещё до открытия
    assert check_spread_alerts(db, pos(db, opened=5 * H), P, 6 * H) == []


async def test_stale_data_no_alert():
    db = Database(":memory:")
    await hist(db, 0.30, 0.05, 0, 4 * H)
    assert check_spread_alerts(db, pos(db), P, 4 * H + 3 * H) == []


async def test_bot_alert_cooldown():
    from telegram.bot import FundingBot
    import time as _t
    db = Database(":memory:")
    await hist(db, 0.30, 0.05, 0, 4 * H)
    pos(db)
    bot = FundingBot("123:ABC", 1, db, P, 6)
    sent = []

    async def fake(chat, text, **kw):
        sent.append(text)
    bot.bot.send_message = fake
    orig, _t.time = _t.time, (lambda: 4 * H)
    try:
        assert await bot.check_positions() == 1
        assert await bot.check_positions() == 0
    finally:
        _t.time = orig
