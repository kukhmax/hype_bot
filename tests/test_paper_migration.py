import sqlite3

from storage.db import Database

OLD_SCHEMA = """
CREATE TABLE paper_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, long_ex TEXT NOT NULL, short_ex TEXT NOT NULL,
    notional REAL NOT NULL, quantity REAL NOT NULL, opened_at REAL NOT NULL, closed_at REAL, close_reason TEXT,
    mid_long0 REAL NOT NULL, mid_short0 REAL NOT NULL, slip_buy_long0 REAL NOT NULL, slip_sell_short0 REAL NOT NULL,
    spread_apr0 REAL NOT NULL, mid_long1 REAL, mid_short1 REAL, slip_sell_long1 REAL, slip_buy_short1 REAL
);
"""


def test_old_paper_table_gets_strategy_column(tmp_path):
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)
    c.executescript(OLD_SCHEMA)
    c.execute("INSERT INTO paper_positions (symbol,long_ex,short_ex,notional,quantity,opened_at,mid_long0,mid_short0,"
              "slip_buy_long0,slip_sell_short0,spread_apr0) VALUES ('LUNC','a','b',1000,5,1.0,1,1,0,0,1.2)")
    c.commit()
    c.close()
    db = Database(path)                                   # миграция при открытии
    rows = db.paper_positions()
    assert len(rows) == 1 and rows[0][-1] == "baseline"
    db.close()
    Database(path).close()                                # повторное открытие безопасно


def test_strategy_filter():
    db = Database(":memory:")
    db.open_paper("X", "a", "b", 100, 1, 0.0, 1, 1, 0, 0, 0.5, "s1")
    db.open_paper("Y", "a", "b", 100, 1, 0.0, 1, 1, 0, 0, 0.5, "s2")
    assert [r[1] for r in db.paper_positions(strategy="s1")] == ["X"]
    assert len(db.paper_positions()) == 2 and db.paper_positions(closed=True) == []
