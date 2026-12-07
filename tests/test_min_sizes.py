import pytest

from core.scanner import ScanParams, scan, size_rules
from exchanges.base import FundingRate, MarketLimit, OrderBook
from storage.db import Database
from telegram.bot import format_signal, signal_keyboard

NOW = 1_000_000.0
P = ScanParams(min_persist_hours=1, poll_interval_sec=60, fees={"a": 0.0, "b": 0.0})


async def setup(px=100.0, book_tokens=1000, limits=()):
    db = Database(":memory:")
    t = NOW - 2 * 3600
    while t <= NOW:
        await db.save_funding([FundingRate("a", "TKN", 0.50 / 8760, 1, px, ts=t),
                               FundingRate("b", "TKN", 0.05 / 8760, 1, px, ts=t)])
        t += 60
    for ex in "ab":
        await db.save_orderbooks([OrderBook(ex, "TKN", [(px - px * 1e-4, book_tokens)], [(px + px * 1e-4, book_tokens)], ts=NOW)])
    db.save_limits(list(limits), NOW)
    return db


def test_size_rules():
    lim = [MarketLimit("a", "T", 1000, 100, 0), MarketLimit("b", "T", 250, 1, 10)]
    assert size_rules(lim, 0.5) == (100.0, 1000.0)          # строже Extended-подобный минимум и шаг 100
    assert size_rules([MarketLimit("a", "T", 0.001, 0.001, 10)], 100) == (0.001, 0.1)   # $10 / $100 = 0.1 монеты
    assert size_rules([None, None], 1) == (0.0, 0.0)
    assert size_rules([MarketLimit("a", "T", 1, 0.25, 0), MarketLimit("b", "T", 1, 0.1, 0)], 1)[0] == pytest.approx(0.5)


async def test_quantity_rounded_to_step():
    db = await setup(px=3.0, limits=[MarketLimit("a", "TKN", 1, 1, 10), MarketLimit("b", "TKN", 100, 100, 0)])
    o = scan(db, P, NOW)[0]
    assert o.quantity == 300 and o.notional == pytest.approx(900)     # 1000 / 3 = 333 -> 300 по шагу 100
    assert "300 TKN" in format_signal(o)


async def test_market_requires_more_than_we_invest():
    db = await setup(px=100.0, limits=[MarketLimit("a", "TKN", 1000, 100, 0)])   # минимум $100 000 при потолке $1 000
    assert scan(db, P, NOW) == []


async def test_depth_and_min_size_together():
    # цена 0.5, минимум 1000 монет = $500; стакан вмещает ~$690 -> 750 не проходит, 500 проходит
    db = await setup(px=0.5, book_tokens=1400, limits=[MarketLimit("b", "TKN", 1000, 100, 0)])
    o = scan(db, P, NOW)[0]
    assert o.quantity == 1000 and o.notional == pytest.approx(500) and o.depth_limited
    assert o.min_notional == pytest.approx(500)


async def test_unknown_limits_keep_old_behaviour():
    db = await setup()
    o = scan(db, P, NOW)[0]
    assert o.quantity is None and o.notional == 1000 and o.min_notional == 0
    assert "TKN ≈" not in format_signal(o)


async def test_test_button_not_below_exchange_minimum():
    db = await setup(px=0.5, book_tokens=5000, limits=[MarketLimit("b", "TKN", 1000, 100, 0)])   # минимум $500, потолок $1000
    o = scan(db, P, NOW)[0]
    labels = [b.text for b in signal_keyboard(o).inline_keyboard[0]]
    assert labels[0].startswith("✅ Открыл $500") and "(тест)" in labels[0]
    assert not any("$100 " in x or x.endswith("$100") for x in labels)
