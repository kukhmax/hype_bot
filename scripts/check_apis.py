"""Проверка коннекторов на живых API: python scripts/check_apis.py
Ничего не пишет в БД, ключи не нужны. Покажет, совпадают ли форматы ответов с ожидаемыми."""
import asyncio
import sys
import traceback
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import EXCHANGES  # noqa: E402


RATES: dict[str, dict[str, float]] = {}   # биржа -> {монета: APR}


async def check(name: str, cfg: dict) -> bool:
    print(f"\n=== {name} ===")
    try:
        async with EXCHANGES[name](cfg["base_url"], cfg["funding_interval_hours"]) as ex:
            rates = await ex.fetch_funding()
            print(f"фандинг: {len(rates)} монет")
            RATES[name] = {r.symbol: r.apr for r in rates}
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


async def cross_check(cfg: dict):
    """Сверка единиц/интервала: Lighter отдаёт ставки и других бирж. Сравниваем его цифры по Hyperliquid
    с родным API Hyperliquid. Отношение ≈ 1 — единицы и интервал совпадают, иначе Lighter считает иначе."""
    print("\n=== сверка единиц Lighter ↔ Hyperliquid ===")
    try:
        ex = cfg["exchanges"]
        async with EXCHANGES["hyperliquid"](ex["hyperliquid"]["base_url"], 1) as hl, \
                   EXCHANGES["lighter"](ex["lighter"]["base_url"], 1) as li:
            native = {r.symbol: r.rate for r in await hl.fetch_funding()}
            raw = await li._get("/api/v1/funding-rates")
            via = {r["symbol"].upper(): float(r["rate"]) for r in raw.get("funding_rates", [])
                   if r.get("exchange") == "hyperliquid"}
        print("  монета   HL (родной)   Lighter про HL   отношение")
        for sym in ("BTC", "ETH", "SOL", "HYPE"):
            if sym in native and sym in via:
                ratio = via[sym] / native[sym] if native[sym] else float("nan")
                print(f"  {sym:6} {native[sym]:+.7f}   {via[sym]:+.7f}   {ratio:.2f}")
        if not via:
            print("  Lighter не отдаёт ставки Hyperliquid — сверить нечем")
    except Exception as e:
        print(f"  не удалось: {e!r}")


async def main():
    cfg = yaml.safe_load(open(Path(__file__).resolve().parent.parent / "config.yaml"))
    ok = [await check(n, c) for n, c in cfg["exchanges"].items() if c.get("enabled", True)]
    await cross_check(cfg)
    print("\n=== APR по крупным монетам после нормализации (у BTC/ETH/SOL должны быть одного порядка) ===")
    names = list(RATES)
    print("  монета " + "".join(f"{n:>14}" for n in names))
    for sym in ("BTC", "ETH", "SOL"):
        print(f"  {sym:6} " + "".join(f"{RATES[n].get(sym, float('nan')):>14.1%}" for n in names))
    print("\nИТОГ:", "всё работает" if all(ok) else "есть проблемы — пришли вывод")
    sys.exit(0 if all(ok) else 1)


asyncio.run(main())
