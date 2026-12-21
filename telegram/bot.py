"""Telegram-бот (aiogram 3): сигналы и команды /status /top /threshold."""
from __future__ import annotations

import dataclasses
import html
import logging
import math
import time

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from core.alerts import Alert, check_better_pair, check_liquidation, check_spread_alerts
from core import paper_engine
from core.pnl import PnL, position_pnl
from core.positions import (TEST_NOTIONAL, OpenArgsError, Position, make_callback, parse_callback,
                            parse_open, reference_price)
from core.scanner import Opportunity, ScanParams, all_spreads, group_by_symbol, latest_rates, scan
from storage.db import Database

log = logging.getLogger(__name__)

ILLIQUID_TTL = 3600   # столько часов помним, что стакан рынка тонкий


HELP = ("/status — состояние\n/top — топ-5 спредов\n/threshold 30 — порог входа, % APR\n"
        "/open BTC hyperliquid lighter 500 — зарегистрировать связку (лонг, шорт, $ на ногу)\n"
        "/positions — открытые связки\n/close 1 — закрыть связку №1\n"
        "/paper — виртуальная торговля: сравнение стратегий; /paper имя — одна стратегия")


def e(x) -> str:
    """Экранирование данных извне (тикеры бирж, ввод пользователя) для HTML-режима Telegram."""
    return html.escape(str(x))


def size_text(o: Opportunity) -> str:
    return (f"{o.quantity:,.10g} {e(o.symbol)} ≈ ${o.notional:,.0f}" if o.quantity else f"${o.notional:,.0f}")


def format_signal(o: Opportunity, alts: list[Opportunity] | tuple = ()) -> str:
    text = (f"🔔 <b>{e(o.symbol)}</b>: APR {o.spread_apr:.0%}\n"
            f"Лонг: <b>{o.long_ex}</b> · Шорт: <b>{o.short_ex}</b>\n"
            f"Держится: {o.persisted_hours:.1f} ч\n"
            f"Объём: {size_text(o)} на ногу{' (ограничен глубиной стакана)' if o.depth_limited else ''}\n"
            + (f"Минимум бирж по этой связке: ≈${o.min_notional:,.0f}\n" if o.min_notional else "") +
            f"Издержки (4 комиссии + проскальзывание{' + разница цен ' + format(o.basis_pct, '.2%') if o.basis_pct else ''}): "
            f"{o.cost_pct:.2%} = ${o.notional * o.cost_pct:.2f}\n"
            f"Доход: ${o.daily_income:.2f}/день · окупаемость {o.payback_days:.1f} дн\n"
            f"Чистыми за горизонт: ${o.net_hold:.2f}")
    if alts:
        text += "\nДругие пары по этой монете:\n" + "\n".join(
            f"• лонг {a.long_ex} / шорт {a.short_ex}: {a.spread_apr:.0%}, чистыми ${a.net_hold:.0f}"
            for a in alts[:3])
    return text


def format_top(rows: list[tuple[str, str, str, float]]) -> str:
    if not rows:
        return "Нет данных: нужны монеты минимум на двух биржах."
    return "<b>Топ спредов сейчас</b> (без рынков с тонким стаканом; остальные фильтры не применяются)\n" + "\n".join(
        f"{i}. {e(s)}: {spr:.0%} — лонг {lo}, шорт {sh}" for i, (s, lo, sh, spr) in enumerate(rows, 1))


def format_pnl(x: PnL, closed: bool = False) -> str:
    exit_label = "комиссии выхода" if closed else "комиссии выхода (оценка)"
    return (f"фандинг ${x.funding:+.2f} − комиссии входа ${x.fees_entry:.2f} "
            f"− {exit_label} ${x.fees_exit:.2f} = <b>${x.net:+.2f}</b>")


def format_positions(items: list[tuple[Position, PnL]]) -> str:
    if not items:
        return "Открытых связок нет. Зарегистрировать: /open"
    return "<b>Открытые связки</b> (фандинг — оценка по ставкам, без проскальзывания)\n" + "\n".join(
        f"#{p.id} {e(p.symbol)}: лонг {p.long_ex} / шорт {p.short_ex}, ${p.notional:,.0f}, "
        f"{p.leverage:g}x, {x.hours:.1f} ч\n    {format_pnl(x)}" for p, x in items)


def signal_keyboard(o: Opportunity) -> InlineKeyboardMarkup | None:
    """Кнопки «Открыл»: тестовый объём (не меньше минимума бирж) и рекомендованный."""
    rec = int(o.notional)
    test = max(TEST_NOTIONAL, math.ceil(o.min_notional))
    sizes = sorted({test, rec}) if test <= rec else [rec]
    row = []
    for n in sizes:
        cb = make_callback(o.symbol, o.long_ex, o.short_ex, n)
        if cb:
            tag = " (тест)" if n == test and len(sizes) > 1 else ""
            row.append(InlineKeyboardButton(text=f"✅ Открыл ${n:,}{tag}", callback_data=cb))
    return InlineKeyboardMarkup(inline_keyboard=[row]) if row else None


SCENARIO_RU = {"base": "обычный", "stress": "жёсткий", "worst": "худший"}
REASON_RU = {
    "flipped": "спред стал отрицательным (дольше часа) — связка начала терять деньги",
    "low_spread": "спред упал ниже порога выхода — зарабатывать почти нечем",
    "liquidation_лонг": "лонг-нога близка к ликвидации",
    "liquidation_шорт": "шорт-нога близка к ликвидации",
    "max_hold": "истёк предельный срок удержания",
    "strategy_removed": "стратегию убрали из конфига — позиция закрыта по текущим ценам",
}
MIN_TRADES_FOR_CONCLUSION = 20


def money(x: float) -> str:
    """+$6.54 / −$5.82 (настоящий минус, чтобы знак не терялся)."""
    return f"{'+' if x >= 0 else '−'}${abs(x):.2f}"


def dot(x: float) -> str:
    return "⚪" if abs(x) < 0.005 else ("🟢" if x > 0 else "🔴")


def fmt_hours(h: float) -> str:
    return f"{int(h // 24)} д {int(h % 24)} ч" if h >= 24 else f"{h:.1f} ч"


def scen(name: str) -> str:
    return SCENARIO_RU.get(name, name)


def _nets_ru(names, nets: dict) -> str:
    return " · ".join(f"{money(nets.get(n, 0.0))} ({scen(n)})" for n in names)


def _trend(entry: float, now: float | None) -> str:
    if now is None:
        return ""
    if now < 0:
        return " — стал отрицательным ⚠️"
    if now < 0.15:
        return " — почти исчез"
    if now < 0.5 * entry:
        return " — сильно упал"
    return " — держится"


def _cost_sentence(funding: float, fees: float, price: float, net: float) -> str:
    return (f"фандинг {money(funding)}, комиссии {money(-fees)}, "
            f"разница цен и проскальзывание {money(price)} → итого <b>{money(net)}</b>")


def _strategy_title(name: str, overrides: dict | None, active: bool = True) -> str:
    if not active:
        return f"<b>{e(name)}</b> (снята с торговли, история сохранена)"
    if not overrides:
        return f"<b>{e(name)}</b> (как основной бот)"
    return f"<b>{e(name)}</b> ({e(', '.join(f'{k}={v}' for k, v in overrides.items()))})"


def format_paper_summary(sm) -> str:
    names = sm.scenarios
    first = names[0] if names else "base"
    lines = [f"📝 <b>Виртуальная торговля</b> — {'стратегия ' + e(sm.strategy) if sm.strategy else 'сравнение стратегий'}",
             f"Деньги не настоящие: у {'стратегии' if sm.strategy else 'каждой стратегии'} свой капитал "
             f"${sm.capital / (1 if sm.strategy else max(len(sm.overrides or {}), 1)):,.0f}; "
             f"сейчас в сделках {'' if sm.strategy else 'у всех вместе '}${sm.used:,.0f}."]
    ov = sm.overrides or {}
    if not sm.strategy and sm.by_strategy:
        lines.append("")
        for name, st in sm.by_strategy.items():
            head = f"{_strategy_title(name, ov.get(name), name in ov)} — закрыто {st.closed}"
            if st.closed:
                head += f" (в плюсе {st.totals[first][1]}), открыто {st.open}"
                total = st.totals[first][0]
                lines.append(f"{head}\n  {dot(total)} итог по закрытым: {_nets_ru(names, {n: v[0] for n, v in st.totals.items()})}")
            else:
                lines.append(f"{head}, открыто {st.open}\n  закрытых сделок пока нет")
    elif sm.closed_count:
        total = sm.totals[first][0]
        lines.append(f"Закрыто {sm.closed_count} (в плюсе {sm.totals[first][1]}), открыто {len(sm.open)}.\n"
                     f"{dot(total)} Итог по закрытым: {_nets_ru(names, {n: v[0] for n, v in sm.totals.items()})}")
    now = time.time()
    if sm.open:
        lines.append("\n<b>Открытые сейчас</b> (цифры — если закрыть прямо сейчас)")
        for item in sm.open:
            p, res = item.position, item.results
            base = res[0]
            lines.append(f"{dot(base.net)} #{p.id} [{e(p.strategy)}] <b>{e(p.symbol)}</b>: лонг {p.long_ex}, шорт {p.short_ex}, "
                         f"${p.notional:,.0f}, открыта {fmt_hours((now - p.opened_at) / 3600)} назад")
            if sm.strategy:
                lines.append(f"   Спред (разница фандинга): при входе {p.spread_apr0:.0%} → сейчас {_pct(item.spread_now)}"
                             f" (в среднем за время {_pct(item.spread_avg)}){_trend(p.spread_apr0, item.spread_now)}")
                lines.append("   Если закрыть: " + _cost_sentence(base.funding, base.fees, base.price_pnl, base.net))
                if len(res) > 1:
                    lines.append("   При худшем исполнении: " + _nets_ru(names[1:], {r.scenario: r.net for r in res[1:]}))
            else:
                lines.append("   " + _nets_ru(names, {r.scenario: r.net for r in res}))
            if not item.has_book:
                lines.append("   (нет свежего стакана — оценка по ценам входа)")
    if sm.recent:
        lines.append("\n<b>Последние закрытые</b>")
        for p, nets in sm.recent:
            net = nets.get(first, 0.0)
            lines.append(f"{dot(net)} #{p.id} [{e(p.strategy)}] <b>{e(p.symbol)}</b>: лонг {p.long_ex}, шорт {p.short_ex}, "
                         f"держалась {fmt_hours((p.closed_at - p.opened_at) / 3600)}")
            lines.append(f"   Почему закрыта: {e(REASON_RU.get(p.close_reason, p.close_reason))}")
            comp = (sm.components or {}).get(p.id, {}).get(first)
            if sm.strategy and comp:
                lines.append("   " + _cost_sentence(*comp, net))
                lines.append("   При худшем исполнении: " + _nets_ru(names[1:], nets))
            else:
                lines.append("   Итог: " + _nets_ru(names, nets))
    if not (sm.open or sm.recent):
        lines.append("\nСделок пока нет: бот откроет виртуальную связку, когда появится сигнал.")
    lines.append("")
    if sm.closed_count < MIN_TRADES_FOR_CONCLUSION:
        lines.append(f"Закрытых сделок {'у стратегии' if sm.strategy else 'всего'}: {sm.closed_count}. "
                     f"Выводы делать рано — нужно хотя бы {MIN_TRADES_FOR_CONCLUSION}–30.")
    lines.append("«Обычный» — расчёт по реальным стаканам; «жёсткий» и «худший» — те же сделки при худшем исполнении "
                 "(больше проскальзывание и комиссии, меньше фандинга).")
    if not sm.strategy:
        lines.append("Подробности по стратегии: /paper имя_стратегии")
    return "\n".join(lines)


def format_paper_event(ev) -> str:
    p = ev.position
    where = f"#{p.id} [{e(p.strategy)}] <b>{e(p.symbol)}</b>: лонг {p.long_ex}, шорт {p.short_ex}, ${p.notional:,.0f}"
    if ev.kind == "open":
        return f"📝 Открыта виртуальная связка {where}\nСпред при входе: {p.spread_apr0:.0%} годовых"
    res = {r.scenario: r for r in ev.results}
    base = ev.results[0]
    hours = ((p.closed_at or p.opened_at) - p.opened_at) / 3600
    text = (f"{dot(base.net)} Закрыта виртуальная связка {where}\n"
            f"Держалась {fmt_hours(hours)}. Причина: {e(REASON_RU.get(ev.reason, ev.reason))}\n"
            f"Итог ({scen(base.scenario)}): " + _cost_sentence(base.funding, base.fees, base.price_pnl, base.net))
    if len(ev.results) > 1:
        text += "\nПри худшем исполнении: " + _nets_ru([r.scenario for r in ev.results[1:]], {n: r.net for n, r in res.items()})
    if ev.thin_exit:
        text += "\n⚠️ Стакан на выходе был тонким — выход оценён с проскальзыванием 2%."
    return text


def _pct(x) -> str:
    return "—" if x is None else f"{x:.0%}"


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Делит длинный текст по строкам под лимит Telegram (4096 символов)."""
    parts, cur = [], ""
    for line in text.split("\n"):
        if cur and len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


class FundingBot:
    def __init__(self, token: str, chat_id: int, db: Database, params: ScanParams, signal_cooldown_hours: float, paper_cfg=None):
        self.bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.dp = Dispatcher()
        self.chat_id, self.db, self.base_params = chat_id, db, params
        self.cooldown = signal_cooldown_hours * 3600
        self.paper_cfg = paper_cfg
        self._register()

    @property
    def params(self) -> ScanParams:
        """Параметры с учётом порога, изменённого через /threshold (хранится в БД)."""
        thr = self.db.get_setting("entry_threshold_apr")
        if thr is None:
            return self.base_params
        return dataclasses.replace(self.base_params, entry_threshold_apr=float(thr))

    def register_position(self, sym: str, lo: str, sh: str, notional: float, leverage: float = 2.0) -> int:
        """Регистрирует связку; цены входа — текущие mark price (у Lighter — по остальным биржам)."""
        marks = {(ex, s): mk for ex, s, _a, mk, _t in
                 self.db.latest_funding(time.time() - self.params.max_data_age_sec)}
        return self.db.open_position(sym, lo, sh, notional, leverage, time.time(),
                                     reference_price(marks, lo, sym), reference_price(marks, sh, sym))

    def register_from_callback(self, data: str) -> tuple[bool, str]:
        """Нажатие кнопки «Открыл» -> (успех, текст ответа)."""
        parsed = parse_callback(data, set(self.params.fees or {}))
        if not parsed:
            return False, "Некорректные данные кнопки"
        sym, lo, sh, notional = parsed
        if any(r[1:4] == (sym, lo, sh) for r in self.db.open_positions()):
            return False, "Эта связка уже зарегистрирована"
        pid = self.register_position(sym, lo, sh, notional)
        return True, (f"Связка #{pid} зарегистрирована: {e(sym)}, лонг {lo}, шорт {sh}, "
                      f"${notional:,.0f} на ногу, плечо 2x. Цены входа — на момент нажатия")

    def _register(self):
        self.dp.message.filter(F.chat.id == self.chat_id)   # отвечаем только владельцу
        self.dp.callback_query.filter(F.message.chat.id == self.chat_id)

        @self.dp.message(Command("start", "help"))
        async def start(m: Message):
            await m.answer(HELP)

        @self.dp.message(Command("status"))
        async def status(m: Message):
            last = self.db.last_collect_ts()
            age = f"{time.time() - last:.0f} с назад" if last else "нет данных"
            rates = latest_rates(self.db, time.time(), self.params)
            await m.answer(f"Последний сбор: {age}\nМонет с данными: {len(rates)}\n"
                           f"Порог: {self.params.entry_threshold_apr:.0%} APR")

        @self.dp.message(Command("top"))
        async def top(m: Message):
            now = time.time()
            bad = self.db.illiquid(now - ILLIQUID_TTL)
            rows = all_spreads(latest_rates(self.db, now, self.params, exclude=bad))[:5]
            await m.answer(format_top(rows))

        @self.dp.message(Command("open"))
        async def open_(m: Message, command: CommandObject):
            try:
                sym, lo, sh, notional, lev = parse_open(command.args, set(self.params.fees or {}))
            except OpenArgsError as err:
                await m.answer(html.escape(str(err)))
                return
            pid = self.register_position(sym, lo, sh, notional, lev)
            await m.answer(f"Связка #{pid} зарегистрирована: {e(sym)}, лонг {lo}, шорт {sh}, "
                           f"${notional:,.0f} на ногу, плечо {lev:g}x")

        @self.dp.callback_query(F.data.startswith("o|"))
        async def opened(cb: CallbackQuery):
            ok, text = self.register_from_callback(cb.data)
            await cb.answer(text if not ok else "Зарегистрировано", show_alert=not ok)
            if ok and cb.message:
                await cb.message.edit_reply_markup(reply_markup=None)    # убрать кнопки, чтобы не нажать дважды
                await cb.message.answer(text)

        @self.dp.message(Command("positions"))
        async def positions(m: Message):
            now = time.time()
            ps = [Position.from_row(r) for r in self.db.open_positions()]
            await m.answer(format_positions([(p, position_pnl(self.db, p, self.params, now)) for p in ps]))

        @self.dp.message(Command("close"))
        async def close_(m: Message, command: CommandObject):
            arg = (command.args or "").strip().lstrip("#")
            now = time.time()
            if not arg.isdigit() or not self.db.close_position(int(arg), now):
                await m.answer("Использование: /close 1 (номер связки из /positions)")
                return
            p = Position.from_row(self.db.get_position(int(arg)))
            await m.answer(f"Связка #{p.id} ({e(p.symbol)}) закрыта.\n"
                           f"{format_pnl(position_pnl(self.db, p, self.params, now), closed=True)}",
                           parse_mode="HTML")

        @self.dp.message(Command("paper"))
        async def paper(m: Message, command: CommandObject):
            if not self.paper_cfg:
                await m.answer("Paper-торговля выключена (paper.enabled в config.yaml)")
                return
            names = [n for n, _ in self.paper_cfg.strategies]
            arg = (command.args or "").strip() or None
            if arg and arg not in names:
                await m.answer("Стратегии: " + ", ".join(e(n) for n in names) + "\nИспользование: /paper или /paper имя_стратегии")
                return
            text = format_paper_summary(
                paper_engine.summarize(self.db, self.params, self.paper_cfg, time.time(), strategy=arg))
            for part in split_message(text):
                await m.answer(part)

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
        for best, alts in group_by_symbol(scan(self.db, self.params, now)):
            key = f"signal:{best.symbol}"          # антиспам по монете, а не по паре бирж
            last = self.db.last_signal(key)
            if last and now - last < self.cooldown:
                continue
            await self.bot.send_message(self.chat_id, format_signal(best, alts), parse_mode="HTML",
                                        reply_markup=signal_keyboard(best))
            self.db.mark_signal(key, now)
            sent += 1
            log.info("сигнал отправлен: %s APR=%.0f%% объём=$%.0f (других пар: %d)",
                     best.key, best.spread_apr * 100, best.notional, len(alts))
        return sent

    async def check_positions(self) -> int:
        """Алерты по открытым связкам с антиспамом."""
        now, sent = time.time(), 0
        for row in self.db.open_positions():
            p = Position.from_row(row)
            for a in self.position_alerts(p, now):
                last = self.db.last_signal(a.key)
                if last and now - last < self.params.alert_cooldown_hours * 3600:
                    continue
                await self.bot.send_message(self.chat_id, a.text)
                self.db.mark_signal(a.key, now)
                sent += 1
                log.info("алерт отправлен: %s", a.key)
        return sent

    def position_alerts(self, p: Position, now: float) -> list[Alert]:
        return (check_spread_alerts(self.db, p, self.params, now)
                + check_liquidation(self.db, p, self.params, now)
                + check_better_pair(self.db, p, self.params, now))

    async def notify_paper(self, ev) -> None:
        """Уведомление об открытии/закрытии виртуальной связки (оформление — шаг 3)."""
        await self.notify(format_paper_event(ev))

    async def notify(self, text: str):
        await self.bot.send_message(self.chat_id, text)

    async def poll(self):
        await self.dp.start_polling(self.bot)
