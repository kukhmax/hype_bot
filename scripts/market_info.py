"""Минимальные размеры ордеров, плечо и шаги цены по монете на каждой бирже (живые API).
Использование: python scripts/market_info.py STABLE"""
import asyncio
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.normalizer import normalize_symbol  # noqa: E402
from main import EXCHANGES  # noqa: E402

KEEP = re.compile(r"min|max|leverage|size|step|tick|decimal|lot|margin|status", re.IGNORECASE)


def flatten(d, prefix=""):
    """Вложенный словарь -> плоский {a.b.c: значение}."""
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        elif not isinstance(v, (list, tuple)):
            out[key] = v
    return out


def relevant(entry: dict) -> dict:
    return {k: v for k, v in flatten(entry).items() if KEEP.search(k)}


async def main(symbol: str):
    sym = normalize_symbol(symbol)
    cfg = yaml.safe_load(open(Path(__file__).resolve().parent.parent / "config.yaml"))["exchanges"]
    async with EXCHANGES["hyperliquid"](cfg["hyperliquid"]["base_url"], 1) as hl, \
               EXCHANGES["lighter"](cfg["lighter"]["base_url"], 8) as li, \
               EXCHANGES["extended"](cfg["extended"]["base_url"], 1) as ex:
        sources = {
            "hyperliquid": ((await hl._post("/info", {"type": "meta"}))["universe"], "name"),
            "lighter": ((await li._get("/api/v1/orderBooks")).get("order_books", []), "symbol"),
            "extended": ((await ex._get("/api/v1/info/markets")).get("data", []), "name"),
        }
    for name, (items, field) in sources.items():
        print(f"\n=== {name} ===")
        found = [i for i in items if normalize_symbol(str(i.get(field, ""))) == sym]
        if not found:
            print("  рынка нет")
        for item in found:
            for k, v in relevant(item).items():
                print(f"  {k} = {v}")
    print("\nHyperliquid: минимальная стоимость ордера $10 (по документации, из API не отдаётся).")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("python scripts/market_info.py STABLE")
    asyncio.run(main(sys.argv[1]))
