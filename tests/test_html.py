"""Все тексты бота идут в Telegram с parse_mode=HTML: посторонние теги недопустимы."""
import re

from core.alerts import check_better_pair, check_liquidation, check_spread_alerts  # noqa: F401
from core.pnl import PnL
from core.positions import Position
from core.scanner import Opportunity
from telegram.bot import HELP, format_pnl, format_positions, format_signal, format_top

EVIL = "A<b>&<i>"


def only_b_tags(text: str):
    tags = set(re.findall(r"</?([a-zA-Z]+)", text))
    assert tags <= {"b"}, f"лишние теги {tags} в: {text!r}"


def test_help_and_usage_texts():
    only_b_tags(HELP)
    assert "<id>" not in HELP


def test_formats_escape_external_data():
    o = Opportunity(EVIL, "a", "b", 0.5, 1000, 0.002, 1.3, 1.5, 5.0, 3.0)
    only_b_tags(format_signal(o))
    only_b_tags(format_top([(EVIL, "a", "b", 0.4)]))
    p = Position(1, EVIL, "a", "b", 500, 2, 0, None, None, None)
    only_b_tags(format_positions([(p, PnL(1, 0.1, 0.1, 2))]))
    only_b_tags(format_pnl(PnL(1, 0.1, 0.1, 2)))
