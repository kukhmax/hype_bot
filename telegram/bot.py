"""Telegram-бот (aiogram 3): сигналы и команды /status /top /threshold."""
from __future__ import annotations

import dataclasses
import time

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from core.scanner import Opportunity, ScanParams, all_spreads, latest_rates, scan
from storage.db import Database


def format_signal(o: Opportunity) -> str:
    return (f"🔔 <b>{o.symbol}</b>: APR {o.spread_apr:.0%}\n"
            f"Лонг: <b>{o.long_ex}</b> · Шорт: <b>{o.short_ex}</b>\n"
            f"Держится: {o.persisted_hours:.1f} ч\n"
            f"Объём: ${o.notional:,.0f} на ногу\n"
            f"Издержки (4 комиссии + проскальзывание): {o.cost_pct:.2%} = ${o.notional * o.cost_pct:.2f}\n"
            f"Доход: ${o.daily_income:.2f}/день · окупаемость {o.payback_days:.1f} дн\n"
            f"Чистыми за горизонт: ${o.net_hold:.2f}")


def format_top(rows: list[tuple[str, str, str, float]]) -> str:
    if not rows:
        return "Нет данных: нужны монеты минимум на двух биржах."
    return "<b>Топ спредов сейчас</b> (без фильтров)\n" + "\n".join(
        f"{i}. {s}: {spr:.0%} — лонг {lo}, шорт {sh}" for i, (s, lo, sh, spr) in enumerate(rows, 1))


class FundingBot:
    def __init__(self, token: str, chat_id: int, db: Database, params: ScanParams, signal_cooldown_hours: float):
        self.bot, self.dp = Bot(token), Dispatcher()
        self.chat_id, self.db, self.base_params = chat_id, db, params
        self.cooldown = signal_cooldown_hours * 3600
        self._register()

    @property
    def params(self) -> ScanParams:
        """Параметры с учётом порога, изменённого через /threshold (хранится в БД)."""
        thr = self.db.get_setting("entry_threshold_apr")
        if thr is None:
            return self.base_params
        return dataclasses.replace(self.base_params, entry_threshold_apr=float(thr))

    def _register(self):
        self.dp.message.filter(F.chat.id == self.chat_id)   # отвечаем только владельцу

        @self.dp.message(Command("start", "help"))
        async def start(m: Message):
            await m.answer("/status — состояние\n/top — топ-5 спредов\n/threshold 30 — порог входа, % APR")

        @self.dp.message(Command("status"))
        async def status(m: Message):
            last = self.db.last_collect_ts()
            age = f"{time.time() - last:.0f} с назад" if last else "нет данных"
            rates = latest_rates(self.db, time.time(), self.params)
            await m.answer(f"Последний сбор: {age}\nМонет с данными: {len(rates)}\n"
                           f"Порог: {self.params.entry_threshold_apr:.0%} APR")

        @self.dp.message(Command("top"))
        async def top(m: Message):
            rows = all_spreads(latest_rates(self.db, time.time(), self.params))[:5]
            await m.answer(format_top(rows))

        @self.dp.message(Command("threshold"))
        async def threshold(m: Message, command: CommandObject):
            try:
                v = float((command.args or "").replace(",", ".").strip())
                assert 0 < v <= 1000
            except (ValueError, AssertionError):
                await m.answer("Использование: /threshold 30 (в % годовых)")
                return
            self.db.set_setting("entry_threshold_apr", str(v / 100))
            await m.answer(f"Порог входа: {v:g}% APR")

    async def send_signals(self) -> int:
        """Скан + отправка новых сигналов с антиспамом по связке."""
        now, sent = time.time(), 0
        for o in scan(self.db, self.params, now):
            last = self.db.last_signal(o.key)
            if last and now - last < self.cooldown:
                continue
            await self.bot.send_message(self.chat_id, format_signal(o), parse_mode="HTML")
            self.db.mark_signal(o.key, now)
            sent += 1
        return sent

    async def notify(self, text: str):
        await self.bot.send_message(self.chat_id, text)

    async def poll(self):
        await self.dp.start_polling(self.bot)
