"""Сопровождение связок: модель позиции и разбор команды /open."""
from __future__ import annotations

from dataclasses import dataclass

from core.normalizer import normalize_symbol


@dataclass(frozen=True)
class Position:
    id: int
    symbol: str
    long_ex: str
    short_ex: str
    notional: float        # номинал одной ноги, USD
    leverage: float
    opened_at: float
    closed_at: float | None
    entry_long_px: float | None
    entry_short_px: float | None

    @classmethod
    def from_row(cls, row: tuple) -> "Position":
        return cls(*row)

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    @property
    def key(self) -> str:
        return f"{self.symbol}:{self.long_ex}:{self.short_ex}"


class OpenArgsError(ValueError):
    pass


USAGE_OPEN = ("/open BTC hyperliquid lighter 500 [плечо]\n"
              "монета, биржа ЛОНГА, биржа ШОРТА, номинал одной ноги в $, плечо (по умолчанию 2)")


def parse_open(args: str | None, known_exchanges: set[str], max_leverage: float = 3.0
               ) -> tuple[str, str, str, float, float]:
    parts = (args or "").split()
    if len(parts) not in (4, 5):
        raise OpenArgsError(USAGE_OPEN)
    sym, long_ex, short_ex = normalize_symbol(parts[0]), parts[1].lower(), parts[2].lower()
    for ex in (long_ex, short_ex):
        if ex not in known_exchanges:
            raise OpenArgsError(f"Неизвестная биржа: {ex}. Доступные: {', '.join(sorted(known_exchanges))}")
    if long_ex == short_ex:
        raise OpenArgsError("Лонг и шорт должны быть на разных биржах")
    try:
        notional = float(parts[3].replace(",", "."))
        leverage = float(parts[4].replace(",", ".")) if len(parts) == 5 else 2.0
    except ValueError:
        raise OpenArgsError(USAGE_OPEN)
    if notional <= 0:
        raise OpenArgsError("Номинал должен быть > 0")
    if not 1 <= leverage <= max_leverage:
        raise OpenArgsError(f"Плечо должно быть от 1 до {max_leverage:g}")
    return sym, long_ex, short_ex, notional, leverage


def reference_price(marks: dict[tuple[str, str], float | None], ex: str, symbol: str,
                    entry: float | None = None, tolerance: float = 0.2) -> float | None:
    """Mark price биржи; если биржа его не отдаёт (Lighter) — среднее по остальным биржам.
    С `entry` берём только цены в пределах tolerance от цены входа: у части бирж тот же тикер означает другой
    масштаб (1000NOT против NOT), такое среднее давало ложную ликвидацию."""
    own = marks.get((ex, symbol))
    if own:
        return own
    others = [v for (e, s), v in marks.items() if s == symbol and v]
    if entry:
        others = [v for v in others if abs(v - entry) / entry <= tolerance]
    return sum(others) / len(others) if others else None


CB_PREFIX = "o|"
TEST_NOTIONAL = 100


def make_callback(symbol: str, long_ex: str, short_ex: str, notional: float) -> str | None:
    """callback_data кнопки «Открыл»; лимит Telegram — 64 байта, при превышении кнопки не будет."""
    data = f"{CB_PREFIX}{symbol}|{long_ex}|{short_ex}|{int(notional)}"
    return data if len(data.encode()) <= 64 else None


def parse_callback(data: str | None, known_exchanges: set[str]) -> tuple[str, str, str, float] | None:
    if not data or not data.startswith(CB_PREFIX):
        return None
    parts = data[len(CB_PREFIX):].split("|")
    if len(parts) != 4:
        return None
    sym, long_ex, short_ex, n = parts
    try:
        notional = float(n)
    except ValueError:
        return None
    if long_ex not in known_exchanges or short_ex not in known_exchanges or long_ex == short_ex \
            or notional <= 0 or not sym:
        return None
    return sym, long_ex, short_ex, notional
