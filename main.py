"""Точка входа: сбор фандинга + сканер + Telegram-бот."""
import asyncio
import contextlib
import logging
import logging.handlers
import os
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

from core.collector import collect_once, refresh_limits
from core.health import HealthMonitor
from core.paper import Scenario
from core import paper_engine
from core.scanner import ScanParams
from exchanges.extended import Extended
from exchanges.hyperliquid import Hyperliquid
from exchanges.lighter import Lighter
from storage.db import Database

EXCHANGES = {"hyperliquid": Hyperliquid, "lighter": Lighter, "extended": Extended}
log = logging.getLogger("main")


def setup_logging(log_dir: str):
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    warn = None
    try:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(f"{log_dir}/bot.log", maxBytes=5_000_000, backupCount=5))
    except OSError as e:   # напр. нет прав на смонтированную папку: пишем только в stdout (docker logs)
        warn = f"файловый лог отключён ({e}); логи только в stdout"
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if warn:
        logging.getLogger("main").warning(warn)


def make_params(cfg: dict) -> ScanParams:
    sc = cfg["scanner"]
    return ScanParams(entry_threshold_apr=cfg["entry_threshold_apr"],
                      min_persist_hours=sc["min_persist_hours"], max_payback_days=sc["max_payback_days"],
                      hold_days=sc["hold_days"], notional_usd=sc["notional_usd"],
                      min_notional_usd=sc["min_notional_usd"],
                      max_slippage_pct=sc.get("max_slippage_pct", 0.01),
                      max_data_age_sec=sc["max_data_age_sec"], poll_interval_sec=cfg["poll_interval_sec"],
                      fees=sc["fees"], exit_threshold_apr=sc["exit_threshold_apr"],
                      exit_persist_hours=sc["exit_persist_hours"], flip_persist_hours=sc["flip_persist_hours"],
                      alert_cooldown_hours=sc["alert_cooldown_hours"],
                      switch_gain_ratio=sc["switch_gain_ratio"],
                      maintenance_margin=sc["maintenance_margin"], liq_warn_fraction=sc["liq_warn_fraction"])


async def purge_loop(cfg: dict, db: Database):
    while True:
        try:
            res = await asyncio.to_thread(db.purge, time.time(), cfg["retention_days"],
                                          cfg["orderbook_retention_days"])
            log.info("очистка БД: удалено %s", res)
        except Exception:
            log.exception("сбой очистки БД")
        await asyncio.sleep(cfg["purge_interval_hours"] * 3600)


def make_paper_config(cfg: dict) -> paper_engine.PaperConfig | None:
    pc = cfg.get("paper") or {}
    if not pc.get("enabled"):
        return None
    scenarios = tuple(Scenario(name, **vals) for name, vals in pc["scenarios"].items())
    strategies = tuple((name, dict(vals or {})) for name, vals in (pc.get("strategies") or {"baseline": {}}).items())
    base = make_params(cfg)
    for name, overrides in strategies:           # ошибка в конфиге — сразу при старте, а не в середине работы
        paper_engine.variant_params(base, overrides)
    return paper_engine.PaperConfig(pc["capital_usd"], pc["max_positions"], pc["reopen_cooldown_hours"],
                                    pc["max_hold_days"], scenarios, strategies)


async def safe_notify(tg, text: str):
    """Сбой Telegram не должен ронять сбор данных."""
    if tg:
        try:
            await tg.notify(text)
        except Exception:
            log.exception("не удалось отправить уведомление в Telegram")


async def collect_loop(cfg: dict, db: Database, tg, paper_cfg):
    monitor = HealthMonitor()
    base_params = make_params(cfg)
    async with contextlib.AsyncExitStack() as stack:
        exchanges = [await stack.enter_async_context(
                        EXCHANGES[n](c["base_url"], c["funding_interval_hours"]))
                     for n, c in cfg["exchanges"].items() if c.get("enabled", True)]
        await safe_notify(tg, "🟢 Бот запущен: " + ", ".join(e.name for e in exchanges))
        last_limits = 0.0
        while True:
            try:
                if time.time() - last_limits > 3600:     # лимиты ордеров — раз в час
                    await refresh_limits(exchanges, db)
                    last_limits = time.time()
                res = await collect_once(exchanges, db, cfg["orderbook_depth"], cfg["orderbook_top_n_symbols"],
                                         notional=cfg["scanner"]["min_notional_usd"])   # «тонкий» = не вмещает даже минимальный объём
                for msg in monitor.update([e.name for e in exchanges], res["failed"]):
                    await safe_notify(tg, msg)
                if tg:
                    await tg.send_signals()
                    await tg.check_positions()
                if paper_cfg:
                    params = tg.params if tg else base_params
                    for ev in paper_engine.step(db, params, paper_cfg, time.time()):
                        log.info("paper %s #%d %s %s→%s%s", ev.kind, ev.position.id, ev.position.symbol,
                                 ev.position.long_ex, ev.position.short_ex, f" ({ev.reason})" if ev.reason else "")
                        if tg:
                            await tg.notify_paper(ev)
            except Exception as err:
                log.exception("сбой цикла")
                msg = monitor.crash(time.time(), err)
                if msg:
                    await safe_notify(tg, msg)
            await asyncio.sleep(cfg["poll_interval_sec"])


async def run(cfg: dict):
    db = Database(cfg["db_path"])
    paper_cfg = make_paper_config(cfg)
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    tg = None
    if token and chat:
        from telegram.bot import FundingBot
        tg = FundingBot(token, int(chat), db, make_params(cfg), cfg["scanner"]["signal_cooldown_hours"], paper_cfg)
    else:
        log.warning("TELEGRAM_BOT_TOKEN/CHAT_ID не заданы — работает только сбор данных")
    tasks = [collect_loop(cfg, db, tg, paper_cfg), purge_loop(cfg, db)] + ([tg.poll()] if tg else [])
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    load_dotenv()
    cfg = yaml.safe_load(open("config.yaml"))
    setup_logging(cfg["log_dir"])
    asyncio.run(run(cfg))
