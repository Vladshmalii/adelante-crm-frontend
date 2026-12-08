"""Telegram-бот платформы (aiogram 3, long polling на MVP).

Один бот на все салоны (решение от 25.08.2026). Исходящие уведомления шлёт
Celery-воркер backend'а напрямую в Telegram API — этот процесс отвечает
только за интерактивные диалоги.

Бот не создаёт записи (решение от 28.09.2026):
- клиенту — ссылки на сайт записи, «Мій баланс» (особовий рахунок, карта
  лояльности, кешбэк, уровень, абонементы — только просмотр) и «Нагадування» — выбор канала
  напоминаний (Telegram / SMS / не надсилати); сами напоминания шлёт воркер;
- мастеру — его записи на сегодня или на выбранную дату;
- администратору — только уведомления от воркера.
Узнаёт пользователя по контакту: телефон ищется среди администраторов,
мастеров и клиентов. Сотрудник может привязаться и по одноразовой ссылке из
профиля CRM (/start link_<код>) — номер тогда не важен.

Токен бота вводит суперюзер в CRM; процесс берёт его у backend'а и раз в
token_check_interval проверяет — сменился, перезапускает polling с новым.
"""

import asyncio
import contextlib
import html
import logging
import re
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    Contact,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from tgbot.api_client import BackendClient
from tgbot.config import get_settings

logger = logging.getLogger(__name__)
router = Router()

TZ = ZoneInfo("Europe/Kyiv")

BTN_TODAY = "📅 Записи на сьогодні"
BTN_DATE = "🗓 Записи на дату"
BTN_BOOK = "✍️ Записатися"
BTN_CONTACT = "📱 Поділитися контактом"
BTN_BALANCE = "💳 Мій баланс"
BTN_REMINDERS = "🔔 Нагадування"

# Канал напоминаний (backend/docs/sms-reminders.md, раздел 10): auto в боте — это Telegram
REMINDER_CHOICES = [("telegram", "Telegram"), ("sms", "SMS"), ("none", "Не надсилати")]
REMINDER_TEXT = {
    "telegram": "сюди, у Telegram (якщо не дійде — SMS)",
    "sms": "SMS на ваш номер телефону",
    "none": "не надсилати",
}

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]
STATUS_ICONS = {
    "scheduled": "🕓",
    "confirmed": "✅",
    "arrived": "🙋",
    "completed": "✔️",
    "no_show": "🚫",
}

MASTER_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_DATE)]],
    resize_keyboard=True,
)
CONTACT_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_CONTACT, request_contact=True)],
        [KeyboardButton(text=BTN_BOOK)],
    ],
    resize_keyboard=True,
)
CLIENT_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_BOOK), KeyboardButton(text=BTN_BALANCE)],
        [KeyboardButton(text=BTN_REMINDERS)],
    ],
    resize_keyboard=True,
)


def today() -> date:
    return datetime.now(TZ).date()


def _hhmm(value: str) -> str:
    return datetime.fromisoformat(value).astimezone(TZ).strftime("%H:%M")


def _day_label(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day:%d.%m}"


async def booking_keyboard(backend: BackendClient) -> InlineKeyboardMarkup | None:
    salons = await backend.salons()
    if not salons:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Записатися: {s['name']}", url=s["booking_url"])]
            for s in salons
        ]
    )


async def send_booking_links(message: Message, backend: BackendClient) -> None:
    keyboard = await booking_keyboard(backend)
    if keyboard is None:
        await message.answer("Онлайн-запис поки недоступний.")
        return
    await message.answer("Оберіть салон, щоб записатися онлайн:", reply_markup=keyboard)


def format_day(data: dict[str, Any], day: date) -> str:
    lines = [f"<b>Ваші записи на {_day_label(day)}</b>"]
    total = 0
    many_salons = len(data["salons"]) > 1
    for salon in data["salons"]:
        if not salon["records"]:
            continue
        if many_salons:
            lines.append(f"\n🏠 <b>{html.escape(salon['salon_name'])}</b>")
        for r in salon["records"]:
            total += 1
            icon = STATUS_ICONS.get(r["status"], "•")
            # Запись без клиента — только услуги
            client = html.escape(r.get("client_name") or "")
            if r.get("visitor_name"):
                client += f" (для: {html.escape(r['visitor_name'])})"
            services = html.escape(", ".join(r["services"]))
            phone = r.get("client_phone")
            lines.append(
                f"{icon} <b>{_hhmm(r['start_at'])}–{_hhmm(r['end_at'])}</b> {client}\n"
                f"    {services}" + (f" · {html.escape(phone)}" if phone else "")
            )
            if r.get("comment"):
                lines.append(f"    💬 {html.escape(r['comment'])}")
    if total == 0:
        return f"На {_day_label(day)} записів немає."
    return "\n".join(lines)


async def send_master_day(
    message: Message, backend: BackendClient, telegram_user_id: int, day: date
) -> None:
    data = await backend.master_records(telegram_user_id, day)
    if data is None:
        await message.answer("Розклад доступний лише майстрам салону.")
        return
    await message.answer(format_day(data, day), reply_markup=MASTER_KEYBOARD)


async def greet(message: Message, backend: BackendClient, identity: dict[str, Any]) -> None:
    name = html.escape(identity.get("name") or message.from_user.full_name)
    role = identity.get("role")
    if role == "administrator":
        await message.answer(
            f"Вітаємо, <b>{name}</b>!\nВи адміністратор салону. Сюди надходитимуть сповіщення "
            "про нові записи та записи без майстра.",
            reply_markup=ReplyKeyboardRemove(),
        )
    elif role == "master":
        await message.answer(
            f"Вітаємо, <b>{name}</b>!\nСюди надходитимуть сповіщення про нові, перенесені та "
            "скасовані записи до вас. Розклад — кнопками нижче.",
            reply_markup=MASTER_KEYBOARD,
        )
    elif role == "client":
        await message.answer(
            f"Вітаємо, <b>{name}</b>!\nСюди надходитимуть нагадування про ваші візити.",
            reply_markup=CLIENT_KEYBOARD,
        )
        await send_booking_links(message, backend)
    else:
        await message.answer(
            f"Вітаємо, <b>{name}</b>!\nЩоб я вас впізнав, поділіться своїм контактом кнопкою "
            "нижче. Записатися можна на сайті.",
            reply_markup=CONTACT_KEYBOARD,
        )


LINK_PREFIX = "link_"


@router.message(CommandStart(deep_link=True))
async def cmd_start_link(message: Message, command: CommandObject, backend: BackendClient) -> None:
    """/start с параметром: ссылка привязки сотрудника из профиля CRM."""
    args = command.args or ""
    if args.startswith(LINK_PREFIX):
        identity = await backend.link_by_code(args[len(LINK_PREFIX) :], message.from_user.id)
        if identity is None:
            await message.answer(
                "Посилання недійсне або прострочене. Створіть нове в профілі CRM "
                "(«Підключити Telegram»)."
            )
        else:
            await message.answer("Telegram підключено до CRM ✅")
            await greet(message, backend, identity)
            return
    await greet(message, backend, await backend.identify(message.from_user.id))


@router.message(CommandStart())
async def cmd_start(message: Message, backend: BackendClient) -> None:
    identity = await backend.identify(message.from_user.id)
    await greet(message, backend, identity)


@router.message(F.contact)
async def on_contact(message: Message, backend: BackendClient) -> None:
    contact: Contact = message.contact
    if contact.user_id != message.from_user.id:
        await message.answer("Будь ласка, надішліть свій власний контакт.")
        return
    identity = await backend.link_telegram(contact.phone_number, message.from_user.id)
    if identity.get("role") is None:
        await message.answer(
            "Не знайшов вас за цим номером. Запишіться на сайті — і після першого запису "
            "надішліть контакт ще раз.",
            reply_markup=CLIENT_KEYBOARD,
        )
        await send_booking_links(message, backend)
        return
    await message.answer("Готово, контакт підтверджено ✅")
    await greet(message, backend, identity)


@router.message(Command("book"))
@router.message(F.text == BTN_BOOK)
async def cmd_book(message: Message, backend: BackendClient) -> None:
    await send_booking_links(message, backend)


@router.message(Command("today"))
@router.message(F.text == BTN_TODAY)
async def cmd_today(message: Message, backend: BackendClient) -> None:
    await send_master_day(message, backend, message.from_user.id, today())


def days_keyboard(start: date) -> InlineKeyboardMarkup:
    days = [start + timedelta(days=i) for i in range(14)]
    rows = [
        [
            InlineKeyboardButton(text=_day_label(d), callback_data=f"day:{d.isoformat()}")
            for d in days[i : i + 4]
        ]
        for i in range(0, len(days), 4)
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("date"))
@router.message(F.text == BTN_DATE)
async def cmd_date(message: Message) -> None:
    await message.answer(
        "Оберіть день або надішліть дату у форматі ДД.ММ (наприклад, 05.10):",
        reply_markup=days_keyboard(today()),
    )


@router.callback_query(F.data.startswith("day:"))
async def on_day(callback: CallbackQuery, backend: BackendClient) -> None:
    await callback.answer()
    day = date.fromisoformat(callback.data.removeprefix("day:"))
    if isinstance(callback.message, Message):
        await send_master_day(callback.message, backend, callback.from_user.id, day)


DATE_RE = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{2}|\d{4}))?\s*$")


@router.message(F.text.regexp(DATE_RE))
async def on_date_text(message: Message, backend: BackendClient) -> None:
    match = DATE_RE.match(message.text or "")
    assert match is not None
    day_num, month, year = match.groups()
    current = today()
    if year is None:
        full_year = current.year
    else:
        full_year = int(year) + 2000 if len(year) == 2 else int(year)
    try:
        day = date(full_year, int(month), int(day_num))
    except ValueError:
        await message.answer("Не вдалося розпізнати дату. Формат: ДД.ММ або ДД.ММ.РРРР")
        return
    # «05.01» в декабре — это январь следующего года
    if year is None and day < current - timedelta(days=31):
        day = day.replace(year=full_year + 1)
    await send_master_day(message, backend, message.from_user.id, day)


def _money(value: str | float) -> str:
    amount = Decimal(str(value))
    text = f"{amount:,.2f}".replace(",", " ").removesuffix(".00")
    return f"{text} ₴"


SUBSCRIPTION_STATUS = {
    "active": "діє",
    "pending": "почне діяти з першого візиту",
    "frozen": "заморожено",
}


def _units(value: int, kind: str) -> str:
    return f"{value} хв" if kind == "minutes" else f"{value} відв."


def _date(value: str) -> str:
    return datetime.fromisoformat(value).astimezone(TZ).strftime("%d.%m.%Y")


def format_subscriptions(items: list[dict[str, Any]]) -> list[str]:
    """Абонементы: название, статус, «діє до», остатки по услугам (только просмотр)."""
    lines = []
    for item in items:
        status = SUBSCRIPTION_STATUS.get(item["status"], item["status"])
        if item["status"] == "frozen" and item.get("freeze_until"):
            status += f" до {_date(item['freeze_until'])}"
        elif item.get("expires_at"):
            status += f", до {_date(item['expires_at'])}"
        lines.append(f"🎟 Абонемент <b>{html.escape(item['name'])}</b> — {status}")
        kind = item["unit_kind"]
        if item["shared"]:
            names = ", ".join(html.escape(s["name"] or "послуга") for s in item["services"])
            lines.append(f"   Залишок: <b>{_units(item['balance'], kind)}</b> ({names})")
        else:
            for service in item["services"]:
                name = html.escape(service["name"] or "послуга")
                lines.append(f"   {name}: <b>{_units(service['balance'], kind)}</b>")
    return lines


def format_balance(data: dict[str, Any]) -> str:
    """«Мій баланс»: особовий рахунок (депозит или борг), карта, кешбэк, уровень и скидка,
    абонементы."""
    balance = Decimal(str(data["account_balance"]))
    if balance > 0:
        account = f"депозит <b>{_money(balance)}</b>"
    elif balance < 0:
        account = f"борг <b>{_money(-balance)}</b>"
    else:
        account = "0 ₴"
    lines = [f"💳 Особовий рахунок: {account}"]
    subscriptions = format_subscriptions(data.get("subscriptions") or [])
    card = data.get("card")
    if not card:
        lines.append("🎫 Картки лояльності немає — її видають у салоні.")
        return "\n".join(lines + subscriptions)
    number = " ".join(card["number"][i : i + 4] for i in range(0, len(card["number"]), 4))
    lines.append(f"🎫 Картка: <code>{number}</code> ({html.escape(card['card_type'])})")
    lines.append(f"💰 Кешбек: <b>{_money(card['cashback'])}</b>")
    discounts = []
    percent = Decimal(str(card["discount_percent"]))
    if percent > 0:
        discounts.append(f"{percent.normalize():f}%")
    if Decimal(str(card["discount_fixed"])) > 0:
        discounts.append(_money(card["discount_fixed"]))
    parts = []
    if card.get("level_name"):
        parts.append(html.escape(card["level_name"]))
    if discounts:
        parts.append("знижка " + " / ".join(discounts))
    if parts:
        lines.append("⭐ Рівень: " + " · ".join(parts))
    return "\n".join(lines + subscriptions)


@router.message(Command("balance"))
@router.message(F.text == BTN_BALANCE)
async def cmd_balance(message: Message, backend: BackendClient) -> None:
    data = await backend.client_loyalty(message.from_user.id)
    if data is None:
        await message.answer(
            "Не знайшов вас серед клієнтів. Поділіться контактом кнопкою нижче.",
            reply_markup=CONTACT_KEYBOARD,
        )
        return
    await message.answer(format_balance(data), reply_markup=CLIENT_KEYBOARD)


def shown_channel(channel: str) -> str:
    """auto показываем как Telegram: клиент пишет боту — значит, бот подключён."""
    return "telegram" if channel == "auto" else channel


def format_reminders(channel: str) -> str:
    return (
        "🔔 <b>Нагадування про візит</b>\n"
        f"Зараз: {REMINDER_TEXT[shown_channel(channel)]}.\n"
        "Оберіть, як вам нагадувати:"
    )


def reminders_keyboard(channel: str) -> InlineKeyboardMarkup:
    current = shown_channel(channel)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ {label}" if value == current else label,
                    callback_data=f"rem:{value}",
                )
                for value, label in REMINDER_CHOICES
            ]
        ]
    )


@router.message(Command("reminders"))
@router.message(F.text == BTN_REMINDERS)
async def cmd_reminders(message: Message, backend: BackendClient) -> None:
    channel = await backend.client_reminders(message.from_user.id)
    if channel is None:
        await message.answer(
            "Не знайшов вас серед клієнтів. Поділіться контактом кнопкою нижче.",
            reply_markup=CONTACT_KEYBOARD,
        )
        return
    await message.answer(format_reminders(channel), reply_markup=reminders_keyboard(channel))


@router.callback_query(F.data.startswith("rem:"))
async def on_reminders(callback: CallbackQuery, backend: BackendClient) -> None:
    choice = callback.data.removeprefix("rem:")
    if choice not in REMINDER_TEXT:
        await callback.answer()
        return
    # Канал меняется только у того, кто нажал: клиент определяется по его Telegram
    channel = await backend.set_client_reminders(callback.from_user.id, choice)
    if channel is None:
        await callback.answer("Не знайшов вас серед клієнтів", show_alert=True)
        return
    await callback.answer("Збережено ✅")
    if isinstance(callback.message, Message):
        # Повторное нажатие на текущий вариант — «message is not modified», это не ошибка
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(
                format_reminders(channel), reply_markup=reminders_keyboard(channel)
            )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "/start — почати\n"
        "/book — записатися онлайн\n"
        "/balance — мій баланс і картка лояльності\n"
        "/reminders — як нагадувати про візити\n"
        "/today — мої записи на сьогодні (для майстрів)\n"
        "/date — мої записи на дату (для майстрів)\n"
        "/help — допомога"
    )


async def current_token(backend: BackendClient) -> str | None:
    """Токен из CRM (через backend), иначе ADELANTE_TELEGRAM_BOT_TOKEN этого процесса."""
    try:
        token = await backend.bot_token()
    except httpx.HTTPError as exc:
        logger.warning("Токен бота: backend недоступний (%s)", type(exc).__name__)
        token = None
    return token or get_settings().telegram_bot_token or None


async def watch_token(
    dp: Dispatcher, backend: BackendClient, token: str, state: dict[str, bool]
) -> None:
    """Сменили токен в CRM — останавливаем polling, main() поднимет бот с новым."""
    interval = get_settings().token_check_interval
    while True:
        await asyncio.sleep(interval)
        new = await current_token(backend)
        if new and new != token:
            logger.info("Токен бота змінено в CRM — перезапуск")
            state["reload"] = True
            with contextlib.suppress(RuntimeError):
                await dp.stop_polling()
            return


async def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    backend = BackendClient()
    dp = Dispatcher(backend=backend)
    dp.include_router(router)

    try:
        while True:
            token = await current_token(backend)
            if token is None:
                logger.warning("Токен бота не задано ні в CRM, ні в оточенні — чекаю")
                await asyncio.sleep(get_settings().token_check_interval)
                continue
            bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
            state = {"reload": False}
            watcher = asyncio.create_task(watch_token(dp, backend, token, state))
            try:
                await dp.start_polling(bot)
            finally:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
            # Остановка сигналом (SIGTERM/SIGINT) — выходим; сменой токена — новый круг
            if not state["reload"]:
                break
    finally:
        await backend.close()


if __name__ == "__main__":
    asyncio.run(main())
