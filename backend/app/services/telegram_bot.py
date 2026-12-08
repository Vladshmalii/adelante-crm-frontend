"""Единый Telegram-бот сети: токен из CRM и одноразовые ссылки привязки (docs/telegram-bot.md).

Токен вводит суперюзер (network_settings, ключ telegram_bot) вместе с именем бота,
полученным из getMe. Не задан в CRM — используется ADELANTE_TELEGRAM_BOT_TOKEN.
Токен — секрет: наружу только маска, в логи не пишется (он входит в URL Bot API).

Привязка сотрудника по ссылке: CRM выдаёт t.me/<бот>?start=link_<код>, код живёт
в Redis LINK_TTL секунд и одноразовый; бот передаёт код и telegram_user_id в
POST /api/bot/link-telegram-code.
"""

import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.master import NetworkSetting

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

KEY = "telegram_bot"
LINK_TTL = 600
LINK_PREFIX = "link_"
_GET_ME = "https://api.telegram.org/bot{token}/getMe"

Source = Literal["crm", "env"]


class BotTokenError(Exception):
    """Токен не принят Telegram или Telegram недоступен. Текст — без токена."""


@dataclass(frozen=True)
class BotConfig:
    token: str
    username: str | None
    source: Source

    @property
    def url(self) -> str | None:
        return f"https://t.me/{self.username}" if self.username else None


def mask_token(token: str) -> str:
    # «123456789:AA…» — id бота не секрет, секрет — часть после двоеточия
    bot_id, _, secret = token.partition(":")
    return f"{bot_id}:••••{secret[-4:]}" if secret else "••••"


async def get_me(token: str) -> dict[str, Any]:
    """getMe: проверка токена; возвращает описание бота (username, id)."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(_GET_ME.format(token=token))
    except httpx.TransportError as exc:
        raise BotTokenError(f"Telegram недоступний: {type(exc).__name__}") from None
    if response.status_code in (401, 404):
        raise BotTokenError("Telegram не прийняв токен — перевірте його в @BotFather")
    if response.status_code != 200:
        raise BotTokenError(f"Telegram відповів HTTP {response.status_code}")
    try:
        result = response.json().get("result")
    except ValueError:
        result = None
    if not isinstance(result, dict) or not result.get("username"):
        raise BotTokenError("Telegram: некоректна відповідь")
    return result


# --- Хранение -------------------------------------------------------------------


def _stored(value: dict[str, Any] | None) -> tuple[str, str | None] | None:
    if not value or not isinstance(value.get("token"), str) or not value["token"]:
        return None
    username = value.get("username")
    return value["token"], username if isinstance(username, str) else None


async def load_stored(session: AsyncSession) -> BotConfig | None:
    setting = await session.get(NetworkSetting, KEY)
    stored = _stored(setting.value if setting is not None else None)
    return BotConfig(stored[0], stored[1], "crm") if stored else None


async def save(session: AsyncSession, token: str, username: str) -> None:
    value = {"token": token, "username": username}
    setting = await session.get(NetworkSetting, KEY)
    if setting is None:
        session.add(NetworkSetting(key=KEY, value=value))
    else:
        setting.value = value


async def clear(session: AsyncSession) -> None:
    setting = await session.get(NetworkSetting, KEY)
    if setting is not None:
        await session.delete(setting)


# Имя бота из окружения: getMe один раз на процесс и токен
_env_usernames: dict[str, str] = {}


async def effective(session: AsyncSession) -> BotConfig | None:
    """Токен из CRM, иначе из окружения; None — бот не настроен."""
    stored = await load_stored(session)
    if stored is not None:
        return stored
    token = get_settings().telegram_bot_token
    if not token:
        return None
    if token not in _env_usernames:
        try:
            _env_usernames[token] = str((await get_me(token))["username"])
        except BotTokenError as exc:
            logger.warning("Токен бота з оточення: %s", exc)
            return BotConfig(token, None, "env")
    return BotConfig(token, _env_usernames[token], "env")


# --- Воркеры (sync) -------------------------------------------------------------

_TOKEN_CACHE_TTL = 60.0
_token_cache: tuple[float, str] | None = None


def token_sync(session_factory: Any) -> str:
    """Токен для отправки из воркера: CRM (кэш на минуту), иначе окружение.

    session_factory — workers.db.master_session; ошибка БД — токен из окружения.
    """
    global _token_cache
    now = time.monotonic()
    if _token_cache is not None and now - _token_cache[0] < _TOKEN_CACHE_TTL:
        return _token_cache[1]
    token = get_settings().telegram_bot_token
    try:
        session: Session
        with session_factory() as session:
            setting = session.get(NetworkSetting, KEY)
            stored = _stored(setting.value if setting is not None else None)
    except Exception:
        logger.exception("Токен бота: Master DB недоступна — беру з оточення")
        return token
    if stored is not None:
        token = stored[0]
    _token_cache = (now, token)
    return token


# --- Одноразовые ссылки привязки -------------------------------------------------


def new_link_code() -> str:
    # deep-link start: до 64 символов [A-Za-z0-9_-]
    return secrets.token_urlsafe(24)


def link_key(code: str) -> str:
    return f"tglink:{code}"


def link_url(config: BotConfig, code: str) -> str | None:
    return f"{config.url}?start={LINK_PREFIX}{code}" if config.url else None
