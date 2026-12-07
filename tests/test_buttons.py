from core.positions import make_callback, parse_callback
from core.scanner import Opportunity, ScanParams
from exchanges.base import FundingRate
from storage.db import Database
from telegram.bot import FundingBot, signal_keyboard

EX = {"hyperliquid", "lighter", "extended"}


def opp(n=1000.0, sym="STABLE"):
    return Opportunity(sym, "lighter", "extended", 3.5, n, 0.005, 9.5, 0.5, 60.0, 10.0)


def test_callback_roundtrip_and_validation():
    d = make_callback("STABLE", "lighter", "extended", 1000)
    assert parse_callback(d, EX) == ("STABLE", "lighter", "extended", 1000.0)
    assert make_callback("X" * 60, "lighter", "extended", 1000) is None      # > 64 байт
    for bad in [None, "", "x|a", "o|STABLE|lighter|lighter|100", "o|STABLE|foo|extended|100",
                "o|STABLE|lighter|extended|-5", "o|STABLE|lighter|extended|abc", "o|S|lighter|extended"]:
        assert parse_callback(bad, EX) is None


def test_keyboard_sizes():
    labels = lambda o: [b.text for b in signal_keyboard(o).inline_keyboard[0]]
    assert labels(opp(1000)) == ["✅ Открыл $100 (тест)", "✅ Открыл $1,000"]
    assert labels(opp(100)) == ["✅ Открыл $100"]
    assert signal_keyboard(opp(1000, sym="Y" * 70)) is None


async def test_register_from_callback_and_duplicates():
    db = Database(":memory:")
    await db.save_funding([FundingRate("lighter", "STABLE", 0.0, 8, None, ts=1e12),
                           FundingRate("extended", "STABLE", 0.0, 1, 0.5, ts=1e12)])
    bot = FundingBot("123:ABC", 1, db, ScanParams(fees={"lighter": 0, "extended": 0, "hyperliquid": 0},
                                                  max_data_age_sec=1e13), 6)
    data = make_callback("STABLE", "lighter", "extended", 100)
    ok, text = bot.register_from_callback(data)
    assert ok and "#1" in text
    pos = db.open_positions()[0]
    assert pos[1:4] == ("STABLE", "lighter", "extended") and pos[4] == 100 and pos[8] == 0.5   # цена Lighter — с других бирж
    ok2, text2 = bot.register_from_callback(data)
    assert not ok2 and "уже" in text2 and len(db.open_positions()) == 1
    assert bot.register_from_callback("bad")[0] is False
