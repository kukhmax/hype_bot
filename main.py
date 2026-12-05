"""Точка входа: периодический сбор фандинга (Этап 1)."""
import asyncio
import contextlib
import logging
import logging.handlers
from pathlib import Path

import yaml
from dotenv import load_dotenv

from core.collector import collect_once
from exchanges.extended import Extended
from exchanges.hyperliquid import Hyperliquid
from exchanges.lighter import Lighter
from storage.db import Database

EXCHANGES = {"hyperliquid": Hyperliquid, "lighter": Lighter, "extended": Extended}


def setup_logging(log_dir: str):
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(),
                logging.handlers.RotatingFileHandler(f"{log_dir}/bot.log", maxBytes=5_000_000, backupCount=5)]
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def run(cfg: dict):
    db = Database(cfg["db_path"])
    async with contextlib.AsyncExitStack() as stack:
        exchanges = [await stack.enter_async_context(
                        EXCHANGES[n](c["base_url"], c["funding_interval_hours"]))
                     for n, c in cfg["exchanges"].items() if c.get("enabled", True)]
        while True:
            try:
                await collect_once(exchanges, db, cfg["orderbook_depth"], cfg["orderbook_top_n_symbols"])
            except Exception:
                logging.getLogger(__name__).exception("сбой цикла")
            await asyncio.sleep(cfg["poll_interval_sec"])


if __name__ == "__main__":
    load_dotenv()
    cfg = yaml.safe_load(open("config.yaml"))
    setup_logging(cfg["log_dir"])
    asyncio.run(run(cfg))
