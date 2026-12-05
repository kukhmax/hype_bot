"""Нормализация тикеров: BTC, BTC-USD, BTCUSDT, BTC-PERP, kPEPE, 1000PEPE -> базовый тикер."""
import re

_SUFFIXES = re.compile(r"(?:[-_/]?(?:USDT|USDC|USD|PERP))+$", re.IGNORECASE)
# Масштабные префиксы: 1000PEPE / kPEPE / 1MBONK — разные контракты по размеру,
# но для сопоставления фандинга по % это один и тот же актив.
_SCALE = re.compile(r"^(?:1000000|1000|1M|k)(?=[A-Z]{2,})")


def normalize_symbol(raw: str) -> str:
    s = raw.strip()
    s = _SUFFIXES.sub("", s)
    s = _SCALE.sub("", s)
    return s.upper()
