import pytest

from core.positions import OpenArgsError, Position, parse_open
from storage.db import Database

EX = {"hyperliquid", "lighter", "extended"}


def test_parse_open():
    assert parse_open("btc-usd Hyperliquid lighter 500", EX) == ("BTC", "hyperliquid", "lighter", 500.0, 2.0)
    assert parse_open("ETH lighter extended 1000 3", EX)[4] == 3.0
    for bad in ["", "BTC a b", "BTC hyperliquid hyperliquid 5", "BTC hyperliquid lighter x",
                "BTC hyperliquid lighter -5", "BTC hyperliquid lighter 500 5", "BTC foo lighter 500"]:
        with pytest.raises(OpenArgsError):
            parse_open(bad, EX)


def test_position_lifecycle():
    db = Database(":memory:")
    pid = db.open_position("BTC", "lighter", "extended", 500, 2, 100.0, 60000, 60010)
    p = Position.from_row(db.get_position(pid))
    assert p.is_open and p.key == "BTC:lighter:extended" and p.entry_short_px == 60010
    assert len(db.open_positions()) == 1
    assert db.close_position(pid, 200.0) and not db.close_position(pid, 300.0)
    assert db.open_positions() == [] and not Position.from_row(db.get_position(pid)).is_open
