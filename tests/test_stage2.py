import pytest

from core.costs import round_trip_cost_pct, slippage_pct, walk_book
from core.scanner import ScanParams, all_spreads, evaluate, scan
from exchanges.base import FundingRate, OrderBook
from storage.db import Database
from telegram.bot import format_signal, format_top

NOW = 1_000_000.0
P = ScanParams(min_persist_hours=1, poll_interval_sec=60, fees={"a": 0.0, "b": 0.0002})


def test_walk_book():
    lv = [(100, 1), (101, 10)]
    assert walk_book(lv, 50) == (100, 50)
    avg, _ = walk_book(lv, 200)
    assert 100 < avg < 101
    assert walk_book(lv, 10_000) is None


def test_slippage():
    bids, asks = [(99, 100)], [(101, 100)]
    assert slippage_pct(bids, asks, "buy", 1000) == pytest.approx(0.01)
    assert slippage_pct(bids, asks, "sell", 1000) == pytest.approx(0.01)
    assert slippage_pct(bids, asks, "buy", 1e9) is None


def test_cost():
    assert round_trip_cost_pct(0.0002, 0.0004, 0.001, 0.001) == pytest.approx(0.0004 + 0.0008 + 0.002)


async def fill(db, apr_a, apr_b, hours=2, step=60, book_depth=1000, sym="BTC"):
    """История: a и b с постоянным APR, интервал 1ч => rate = apr/8760."""
    t = NOW - hours * 3600
    while t <= NOW:
        await db.save_funding([FundingRate("a", sym, apr_a / 8760, 1, 100, ts=t),
                               FundingRate("b", sym, apr_b / 8760, 1, 100, ts=t)])
        t += step
    for ex in "ab":
        await db.save_orderbooks([OrderBook(ex, sym, [(99.99, book_depth)], [(100.01, book_depth)], ts=NOW)])


async def test_signal_found():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05)          # шорт на a, лонг на b: спред 45%
    ops = scan(db, P, NOW)
    assert len(ops) == 1
    o = ops[0]
    assert (o.long_ex, o.short_ex) == ("b", "a") and o.spread_apr == pytest.approx(0.45)
    assert o.persisted_hours >= 1 and o.payback_days < 3
    assert "BTC" in format_signal(o)


async def test_below_threshold():
    db = Database(":memory:")
    await fill(db, 0.20, 0.05)
    assert scan(db, P, NOW) == []


async def test_not_sustained():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05, hours=0.2)   # истории меньше окна
    assert scan(db, P, NOW) == []


async def test_spike_rejected():
    db = Database(":memory:")
    await fill(db, 0.05, 0.05)
    await db.save_funding([FundingRate("a", "BTC", 0.9 / 8760, 1, 100, ts=NOW + 1)])  # разовый всплеск
    await db.save_funding([FundingRate("b", "BTC", 0.05 / 8760, 1, 100, ts=NOW + 1)])
    assert scan(db, P, NOW + 1) == []


async def test_no_depth():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05, book_depth=1)   # $100 глубины при $1000
    assert scan(db, P, NOW) == []


async def test_costs_kill_signal():
    db = Database(":memory:")
    await fill(db, 0.35, 0.05)   # спред 30%: $0.82/день
    p = ScanParams(min_persist_hours=1, poll_interval_sec=60, fees={"a": 0.003, "b": 0.003})
    assert scan(db, p, NOW) == []


async def test_stale_data():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05)
    assert scan(db, P, NOW + 3600) == []


def test_top_and_settings():
    assert all_spreads({"X": {"a": 0.1, "b": 0.5}, "Y": {"a": 0.1}}) == [("X", "a", "b", pytest.approx(0.4))]
    assert "X" in format_top([("X", "a", "b", 0.4)])
    db = Database(":memory:")
    db.set_setting("entry_threshold_apr", "0.4")
    assert db.get_setting("entry_threshold_apr") == "0.4"
    db.mark_signal("k", 5.0)
    assert db.last_signal("k") == 5.0


async def test_bot_cooldown_and_threshold():
    from telegram.bot import FundingBot
    db = Database(":memory:")
    await fill(db, 0.50, 0.05)
    bot = FundingBot("123:ABC", 1, db, P, signal_cooldown_hours=6)
    sent = []

    async def fake_send(chat, text, **kw):
        sent.append(text)
    bot.bot.send_message = fake_send
    import time as _t
    orig = _t.time
    _t.time = lambda: NOW
    try:
        assert await bot.send_signals() == 1
        assert await bot.send_signals() == 0          # антиспам
        db.set_setting("entry_threshold_apr", "0.9")  # /threshold 90
        assert bot.params.entry_threshold_apr == 0.9
    finally:
        _t.time = orig


async def test_volume_reduced_to_depth():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05, book_depth=6)    # ~$600 на каждой стороне при цене ~100
    ops = scan(db, P, NOW)
    assert len(ops) == 1 and ops[0].notional == 500 and ops[0].depth_limited
    assert "ограничен глубиной" in format_signal(ops[0])


async def test_full_volume_not_flagged():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05)
    o = scan(db, P, NOW)[0]
    assert o.notional == 1000 and not o.depth_limited
    assert "ограничен" not in format_signal(o)


async def test_below_min_notional_rejected():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05, book_depth=1.5)  # ~$150 < min 200
    assert scan(db, P, NOW) == []


async def test_persisted_hours_shows_real_duration():
    db = Database(":memory:")
    await fill(db, 0.50, 0.05, hours=6)         # спред держится 6 ч, требуется 1 ч
    o = scan(db, P, NOW)[0]
    assert 5.9 <= o.persisted_hours <= 6.1


async def fill_px(db, apr_a, apr_b, px_a, px_b, hours=2):
    """Как fill, но у бирж разные цены."""
    t = NOW - hours * 3600
    while t <= NOW:
        await db.save_funding([FundingRate("a", "BTC", apr_a / 8760, 1, px_a, ts=t),
                               FundingRate("b", "BTC", apr_b / 8760, 1, px_b, ts=t)])
        t += 60
    for ex, px in (("a", px_a), ("b", px_b)):
        await db.save_orderbooks([OrderBook(ex, "BTC", [(px - 0.01, 1000)], [(px + 0.01, 1000)], ts=NOW)])


async def test_unfavorable_basis_rejects_and_favorable_ignored():
    # a: фандинг 50% (шорт), b: 5% (лонг). Лонг на b: если b дороже a на 1% — теряем 1% при входе
    db = Database(":memory:")
    await fill_px(db, 0.50, 0.05, px_a=100.0, px_b=101.0)
    assert scan(db, P, NOW) == []                       # 1% ≈ $10 против $1.23/день — не окупится за 3 дня
    db2 = Database(":memory:")
    await fill_px(db2, 0.50, 0.05, px_a=101.0, px_b=100.0)
    o = scan(db2, P, NOW)[0]
    assert o.basis_pct == 0.0 and "разница цен" not in format_signal(o)


async def test_small_basis_shown_in_signal():
    db = Database(":memory:")
    await fill_px(db, 0.50, 0.05, px_a=100.0, px_b=100.05)   # 0.05%
    o = scan(db, P, NOW)[0]
    assert 0.0004 < o.basis_pct < 0.0006 and "разница цен" in format_signal(o)


async def test_one_signal_per_symbol_with_alternatives():
    from core.scanner import group_by_symbol
    from telegram.bot import FundingBot
    db = Database(":memory:")
    t = NOW - 2 * 3600
    while t <= NOW:   # BTC: три биржи; a — самая «дорогая» для шорта
        await db.save_funding([FundingRate("a", "BTC", 0.50 / 8760, 1, 100, ts=t),
                               FundingRate("b", "BTC", 0.05 / 8760, 1, 100, ts=t),
                               FundingRate("c", "BTC", 0.20 / 8760, 1, 100, ts=t)])
        t += 60
    for ex in "abc":
        await db.save_orderbooks([OrderBook(ex, "BTC", [(99.99, 1000)], [(100.01, 1000)], ts=NOW)])
    p = ScanParams(min_persist_hours=1, poll_interval_sec=60, fees={"a": 0.0, "b": 0.0, "c": 0.0})
    groups = group_by_symbol(scan(db, p, NOW))
    assert len(groups) == 1 and (groups[0][0].long_ex, groups[0][0].short_ex) == ("b", "a")
    assert len(groups[0][1]) >= 1 and "Другие пары" in format_signal(groups[0][0], groups[0][1])

    bot = FundingBot("123:ABC", 1, db, p, 6)
    sent = []

    async def fake(chat, text, **kw):
        sent.append(text)
    bot.bot.send_message = fake
    import time as _t
    orig, _t.time = _t.time, (lambda: NOW)
    try:
        assert await bot.send_signals() == 1       # одно сообщение на монету, хотя пар несколько
        assert await bot.send_signals() == 0
    finally:
        _t.time = orig
    assert len(sent) == 1
