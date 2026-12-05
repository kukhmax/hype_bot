"""SQLite-хранилище: funding_snapshots, orderbook_snapshots."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

from exchanges.base import FundingRate, OrderBook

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
"""


class Database:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.executescript(SCHEMA)
        self._lock = asyncio.Lock()

    async def save_funding(self, rows: list[FundingRate]):
        data = [(r.ts, r.exchange, r.symbol, r.rate, r.interval_hours, r.apr, r.mark_price) for r in rows]
        await self._exec("INSERT INTO funding_snapshots VALUES (?,?,?,?,?,?,?)", data)

    async def save_orderbooks(self, books: list[OrderBook]):
        data = [(b.ts, b.exchange, b.symbol, json.dumps(b.bids), json.dumps(b.asks)) for b in books]
        await self._exec("INSERT INTO orderbook_snapshots VALUES (?,?,?,?,?)", data)

    async def _exec(self, sql: str, data: list):
        if not data:
            return
        async with self._lock:
            def run():
                with self._conn:
                    self._conn.executemany(sql, data)
            await asyncio.to_thread(run)

    def query(self, sql: str, args=()):
        return self._conn.execute(sql, args).fetchall()

    def close(self):
        self._conn.close()
