"""Проверка коннекторов на живых API: python scripts/check_apis.py
Ничего не пишет в БД, ключи не нужны. Покажет, совпадают ли форматы ответов с ожидаемыми."""
import asyncio
import sys
import traceback
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import EXCHANGES  # noqa: E402


async def check(name: str, cfg: dict) -> bool:
    print(f"\n=== {name} ===")
    try:
        async with EXCHANGES[name](cfg["base_url"], cfg["funding_interval_hours"]) as ex:
            rates = await ex.fetch_funding()
            print(f"фандинг: {len(rates)} монет")
            if not rates:
                print("  ПУСТО — формат ответа не распознан")
                return False
            for r in sorted(rates, key=lambda r: abs(r.apr), reverse=True)[:3]:
                print(f"  {r.symbol:8} rate/интервал={r.rate:+.6f}  APR={r.apr:+.1%}  mark={r.mark_price}")
            print(f"  mark price есть у {sum(r.mark_price is not None for r in rates)}/{len(rates)}")
            sym = "BTC" if any(r.symbol == "BTC" for r in rates) else rates[0].symbol
            ob = await ex.fetch_orderbook(sym, 5)
            if ob is None or not ob.bids or not ob.asks:
                print(f"  стакан {sym}: ПУСТО")
                return False
            print(f"  стакан {sym}: bid {ob.bids[0]} / ask {ob.asks[0]}  (уровней: {len(ob.bids)}/{len(ob.asks)})")
        return True
    except Exception:
        print("ОШИБКА:\n" + traceback.format_exc(limit=3))
        return False


async def main():
    cfg = yaml.safe_load(open(Path(__file__).resolve().parent.parent / "config.yaml"))
    ok = [await check(n, c) for n, c in cfg["exchanges"].items() if c.get("enabled", True)]
    print("\nИТОГ:", "всё работает" if all(ok) else "есть проблемы — пришли вывод")
    sys.exit(0 if all(ok) else 1)


asyncio.run(main())
