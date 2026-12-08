"""SQLite-хранилище: funding_snapshots, orderbook_snapshots, settings, sent_signals."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path

from exchanges.base import FundingRate, MarketLimit, OrderBook

SCHEMA = """
CREATE TABLE IF NOT EXISTS funding_snapshots (
    ts REAL NOT NULL, exchange TEXT NOT NULL, symbol TEXT NOT NULL,
    rate REAL NOT NULL, interval_hours REAL NOT NULL, apr REAL NOT NULL, mark_price REAL
);
CREATE INDEX IF NOT EXISTS ix_funding ON funding_snapshots(symbol, exchange, ts);
CREATE TABLE IF NOT EXISTS orderbook_snapshots (
    ts REAL NOT NULL, exchange TEXT NOT NULL, symbol TEXT NOT NULL,
    bids TEXT NOT NULL, asks TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ob ON orderbook_snapshots(symbol, exchange, ts);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sent_signals (key TEXT PRIMARY KEY, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS illiquid (
    exchange TEXT NOT NULL, symbol TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY (exchange, symbol)
);
CREATE TABLE IF NOT EXISTS market_limits (
    exchange TEXT NOT NULL, symbol TEXT NOT NULL, min_base REAL NOT NULL, step_base REAL NOT NULL,
    min_quote REAL NOT NULL, ts REAL NOT NULL, PRIMARY KEY (exchange, symbol)
);
CREATE TABLE IF NOT EXISTS paper_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, long_ex TEXT NOT NULL, short_ex TEXT NOT NULL,
    notional REAL NOT NULL, quantity REAL NOT NULL, opened_at REAL NOT NULL, closed_at REAL, close_reason TEXT,
    mid_long0 REAL NOT NULL, mid_short0 REAL NOT NULL, slip_buy_long0 REAL NOT NULL, slip_sell_short0 REAL NOT NULL,
    spread_apr0 REAL NOT NULL,
    mid_long1 REAL, mid_short1 REAL, slip_sell_long1 REAL, slip_buy_short1 REAL
);
CREATE TABLE IF NOT EXISTS paper_results (
    position_id INTEGER NOT NULL, scenario TEXT NOT NULL, funding REAL NOT NULL, fees REAL NOT NULL,
    price_pnl REAL NOT NULL, net REAL NOT NULL, PRIMARY KEY (position_id, scenario)
);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
    long_ex TEXT NOT NULL, short_ex TEXT NOT NULL, notional REAL NOT NULL, leverage REAL NOT NULL,
    opened_at REAL NOT NULL, closed_at REAL,
    entry_long_px REAL, entry_short_px REAL
);
"""


class Database:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        # для новой БД: освобождённые страницы можно возвращать файловой системе (работает только до создания таблиц)
        self._conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._lock = threading.RLock()   # соединение общее для потоков to_thread и event loop

    def _migrate(self):
        """Добавляет колонки, появившиеся после первого релиза (CREATE IF NOT EXISTS старые таблицы не меняет)."""
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(paper_positions)")}
        if "strategy" not in cols:
            with self._conn:
                self._conn.execute("ALTER TABLE paper_positions ADD COLUMN strategy TEXT NOT NULL DEFAULT 'baseline'")

    # ---- запись ----
    async def save_funding(self, rows: list[FundingRate]):
        data = [(r.ts, r.exchange, r.symbol, r.rate, r.interval_hours, r.apr, r.mark_price) for r in rows]
        await self._exec("INSERT INTO funding_snapshots VALUES (?,?,?,?,?,?,?)", data)

    async def save_orderbooks(self, books: list[OrderBook]):
        data = [(b.ts, b.exchange, b.symbol, json.dumps(b.bids), json.dumps(b.asks)) for b in books]
        await self._exec("INSERT INTO orderbook_snapshots VALUES (?,?,?,?,?)", data)

    async def _exec(self, sql: str, data: list):
        if not data:
            return

        def run():
            with self._lock, self._conn:
                self._conn.executemany(sql, data)
        await asyncio.to_thread(run)

    # ---- чтение ----
    def query(self, sql: str, args=()):
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def latest_funding(self, since: float) -> list[tuple]:
        """Последний снимок по каждой (биржа, монета) не старше since: (exchange, symbol, apr, mark, ts)."""
        return self.query(
            """SELECT f.exchange, f.symbol, f.apr, f.mark_price, f.ts FROM funding_snapshots f
               JOIN (SELECT exchange, symbol, MAX(ts) m FROM funding_snapshots WHERE ts >= ?
                     GROUP BY exchange, symbol) l
               ON f.exchange = l.exchange AND f.symbol = l.symbol AND f.ts = l.m""", (since,))

    def pair_history(self, symbol: str, long_ex: str, short_ex: str, since: float) -> list[tuple[float, float]]:
        """[(ts, spread_apr)] для связки; спред = apr(short) - apr(long)."""
        return self.query(
            """SELECT s.ts, s.apr - l.apr FROM funding_snapshots s
               JOIN funding_snapshots l ON s.ts = l.ts AND s.symbol = l.symbol
               WHERE s.symbol = ? AND s.exchange = ? AND l.exchange = ? AND s.ts >= ?
               ORDER BY s.ts""", (symbol, short_ex, long_ex, since))

    def latest_orderbook(self, symbol: str, exchange: str, since: float):
        rows = self.query("SELECT bids, asks FROM orderbook_snapshots WHERE symbol=? AND exchange=? "
                          "AND ts >= ? ORDER BY ts DESC LIMIT 1", (symbol, exchange, since))
        return (json.loads(rows[0][0]), json.loads(rows[0][1])) if rows else None

    def last_collect_ts(self) -> float | None:
        return self.query("SELECT MAX(ts) FROM funding_snapshots")[0][0]

    # ---- настройки и антиспам ----
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        rows = self.query("SELECT value FROM settings WHERE key=?", (key,))
        return rows[0][0] if rows else default

    def set_setting(self, key: str, value: str):
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))

    def last_signal(self, key: str) -> float | None:
        rows = self.query("SELECT ts FROM sent_signals WHERE key=?", (key,))
        return rows[0][0] if rows else None

    def mark_signal(self, key: str, ts: float):
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO sent_signals VALUES (?,?)", (key, ts))

    # ---- неликвидные рынки (стакан не вмещает рабочий объём) ----
    def mark_illiquid(self, items: list[tuple[str, str]], ts: float):
        with self._lock, self._conn:
            self._conn.executemany("INSERT OR REPLACE INTO illiquid VALUES (?,?,?)",
                                   [(ex, sym, ts) for ex, sym in items])

    def illiquid(self, since: float) -> set[tuple[str, str]]:
        return {(ex, sym) for ex, sym in self.query("SELECT exchange, symbol FROM illiquid WHERE ts >= ?", (since,))}

    # ---- минимальные размеры ордеров ----
    def save_limits(self, limits: list[MarketLimit], ts: float):
        with self._lock, self._conn:
            self._conn.executemany("INSERT OR REPLACE INTO market_limits VALUES (?,?,?,?,?,?)",
                                   [(m.exchange, m.symbol, m.min_base, m.step_base, m.min_quote, ts) for m in limits])

    def market_limits(self, since: float) -> dict[tuple[str, str], MarketLimit]:
        rows = self.query("SELECT exchange, symbol, min_base, step_base, min_quote FROM market_limits WHERE ts >= ?", (since,))
        return {(r[0], r[1]): MarketLimit(*r) for r in rows}

    # ---- paper-торговля ----
    PAPER_COLS = ("id, symbol, long_ex, short_ex, notional, quantity, opened_at, closed_at, close_reason, mid_long0, "
                  "mid_short0, slip_buy_long0, slip_sell_short0, spread_apr0, mid_long1, mid_short1, "
                  "slip_sell_long1, slip_buy_short1, strategy")

    def open_paper(self, symbol, long_ex, short_ex, notional, quantity, opened_at, mid_long0, mid_short0,
                   slip_buy_long0, slip_sell_short0, spread_apr0, strategy: str = "baseline") -> int:
        with self._lock, self._conn:
            return self._conn.execute(
                "INSERT INTO paper_positions (symbol,long_ex,short_ex,notional,quantity,opened_at,mid_long0,mid_short0,"
                "slip_buy_long0,slip_sell_short0,spread_apr0,strategy) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, long_ex, short_ex, notional, quantity, opened_at, mid_long0, mid_short0,
                 slip_buy_long0, slip_sell_short0, spread_apr0, strategy)).lastrowid

    def close_paper(self, pos_id: int, closed_at: float, reason: str, mid_long1, mid_short1,
                    slip_sell_long1, slip_buy_short1, results: list[tuple]):
        """results: [(scenario, funding, fees, price_pnl, net)]"""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE paper_positions SET closed_at=?, close_reason=?, mid_long1=?, mid_short1=?, slip_sell_long1=?, "
                "slip_buy_short1=? WHERE id=? AND closed_at IS NULL",
                (closed_at, reason, mid_long1, mid_short1, slip_sell_long1, slip_buy_short1, pos_id))
            self._conn.executemany("INSERT OR REPLACE INTO paper_results VALUES (?,?,?,?,?,?)",
                                   [(pos_id, *r) for r in results])

    def paper_positions(self, closed: bool | None = None, strategy: str | None = None) -> list[tuple]:
        conds, args = [], []
        if closed is not None:
            conds.append("closed_at IS NOT NULL" if closed else "closed_at IS NULL")
        if strategy is not None:
            conds.append("strategy = ?")
            args.append(strategy)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        return self.query(f"SELECT {self.PAPER_COLS} FROM paper_positions{where} ORDER BY id", tuple(args))

    def paper_results(self, pos_id: int | None = None) -> list[tuple]:
        """[(position_id, scenario, funding, fees, price_pnl, net)]"""
        if pos_id is None:
            return self.query("SELECT * FROM paper_results ORDER BY position_id")
        return self.query("SELECT * FROM paper_results WHERE position_id=?", (pos_id,))

    # ---- связки ----
    POS_COLS = ("id, symbol, long_ex, short_ex, notional, leverage, opened_at, closed_at, "
                "entry_long_px, entry_short_px")

    def open_position(self, symbol, long_ex, short_ex, notional, leverage, opened_at,
                      entry_long_px=None, entry_short_px=None) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO positions (symbol,long_ex,short_ex,notional,leverage,opened_at,"
                "entry_long_px,entry_short_px) VALUES (?,?,?,?,?,?,?,?)",
                (symbol, long_ex, short_ex, notional, leverage, opened_at, entry_long_px, entry_short_px))
            return cur.lastrowid

    def close_position(self, pos_id: int, closed_at: float) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("UPDATE positions SET closed_at=? WHERE id=? AND closed_at IS NULL",
                                     (closed_at, pos_id))
            return cur.rowcount > 0

    def get_position(self, pos_id: int):
        rows = self.query(f"SELECT {self.POS_COLS} FROM positions WHERE id=?", (pos_id,))
        return rows[0] if rows else None

    def open_positions(self) -> list[tuple]:
        return self.query(f"SELECT {self.POS_COLS} FROM positions WHERE closed_at IS NULL ORDER BY id")

    def purge(self, now: float, funding_days: float, orderbook_days: float) -> dict[str, int]:
        """Удаляет старые снимки. Фандинг не трогаем с момента открытия самой старой открытой связки —
        он нужен для расчёта её PnL и алертов."""
        f_cut = now - funding_days * 86400
        oldest_open = self.query("SELECT MIN(opened_at) FROM positions WHERE closed_at IS NULL")[0][0]
        if oldest_open is not None:
            f_cut = min(f_cut, oldest_open)
        o_cut = now - orderbook_days * 86400
        with self._lock:
            with self._conn:
                f = self._conn.execute("DELETE FROM funding_snapshots WHERE ts < ?", (f_cut,)).rowcount
                o = self._conn.execute("DELETE FROM orderbook_snapshots WHERE ts < ?", (o_cut,)).rowcount
            self._conn.execute("PRAGMA incremental_vacuum")
        return {"funding": f, "orderbooks": o}

    def close(self):
        self._conn.close()
