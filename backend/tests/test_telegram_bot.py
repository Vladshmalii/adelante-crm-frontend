"""Telegram-бот сети в CRM: токен (суперюзер), привязка сотрудника по ссылке, отвязка.

docs/telegram-bot.md. Telegram (getMe) подменён — тесты не ходят в сеть.
"""

from collections.abc import Iterator
from typing import Any

import pytest

from app.services import telegram_bot
from tests.conftest import BOT_KEY, Salon

BOT = {"prefix": "/api/bot", "headers": {"X-API-Key": BOT_KEY}}
TOKEN = "987654321:AAnew-secret-token-XYZ9"


@pytest.fixture(autouse=True)
def fake_get_me(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    seen: list[str] = []

    async def get_me(token: str) -> dict[str, Any]:
        seen.append(token)
        if token.startswith("bad"):
            raise telegram_bot.BotTokenError("Telegram не прийняв токен — перевірте його")
        return {"id": int(token.split(":")[0]), "username": f"bot_{token.split(':')[0]}"}

    monkeypatch.setattr(telegram_bot, "get_me", get_me)
    telegram_bot._env_usernames.clear()
    yield seen
    telegram_bot._env_usernames.clear()
    telegram_bot._token_cache = None


def test_bot_token_settings(new_salon: Salon) -> None:
    s, api = new_salon, new_salon.api
    _, admin = s.create_staff("administrator", firstName="Адмін")

    # Без токена в CRM — токен окружения (ADELANTE_TELEGRAM_BOT_TOKEN=123:test)
    env = api.get("/telegram/bot", token=s.su, salon=s.id)
    assert env == {
        "configured": True,
        "source": "env",
        "tokenMask": "123:••••test",
        "username": "bot_123",
        "url": "https://t.me/bot_123",
    }
    api.get("/telegram/bot", token=admin, salon=s.id, expect=403)
    api.call("PUT", "/telegram/bot", token=admin, salon=s.id, json={"token": TOKEN}, expect=403)

    api.call(
        "PUT", "/telegram/bot", token=s.su, salon=s.id, json={"token": "bad:1234567890"}, expect=422
    )
    saved = api.call("PUT", "/telegram/bot", token=s.su, salon=s.id, json={"token": f" {TOKEN} "})
    assert saved == {
        "configured": True,
        "source": "crm",
        "tokenMask": "987654321:••••XYZ9",
        "username": "bot_987654321",
        "url": "https://t.me/bot_987654321",
    }
    assert TOKEN not in str(api.get("/telegram/bot", token=s.su, salon=s.id))

    # Процесс бота берёт токен у backend'а
    assert api.get("/config", **BOT) == {"token": TOKEN, "username": "bot_987654321"}
    api.get("/config", prefix="/api/bot", expect=401)

    # Воркер видит токен из CRM
    from workers import db

    telegram_bot._token_cache = None
    assert telegram_bot.token_sync(db.master_session) == TOKEN

    # Удаление — снова окружение
    assert api.delete("/telegram/bot", token=s.su, salon=s.id)["source"] == "env"
    assert api.get("/config", **BOT)["token"] == "123:test"
    telegram_bot._token_cache = None
    assert telegram_bot.token_sync(db.master_session) == "123:test"


def test_link_staff_by_code(new_salon: Salon) -> None:
    s, api = new_salon, new_salon.api
    _, admin = s.create_staff("administrator", firstName="Менеджер")
    master, master_token = s.create_staff()
    tg = 700_000_001

    me = api.get("/auth/me", token=admin)
    assert me["telegramLinked"] is False

    link = api.post("/auth/me/telegram-link", token=admin)
    assert link["expiresInSeconds"] == telegram_bot.LINK_TTL
    assert link["url"].startswith("https://t.me/bot_123?start=link_")
    code = link["url"].split("start=link_")[1]
    assert len("link_" + code) <= 64

    who = api.post("/link-telegram-code", **BOT, json={"code": code, "telegram_user_id": tg})
    assert who["role"] == "administrator" and who["user_id"] == me["id"]
    assert api.get("/auth/me", token=admin)["telegramLinked"] is True
    # Одноразовая
    api.post("/link-telegram-code", **BOT, json={"code": code, "telegram_user_id": tg}, expect=404)
    api.post(
        "/link-telegram-code", **BOT, json={"code": "nope", "telegram_user_id": tg}, expect=404
    )

    # Тот же Telegram другим администратором — переезжает на него
    _, admin2 = s.create_staff("administrator", firstName="Другий")
    code2 = api.post("/auth/me/telegram-link", token=admin2)["url"].split("start=link_")[1]
    api.post("/link-telegram-code", **BOT, json={"code": code2, "telegram_user_id": tg})
    assert api.get("/auth/me", token=admin2)["telegramLinked"] is True
    assert api.get("/auth/me", token=admin)["telegramLinked"] is False

    # Мастер тоже может привязаться ссылкой
    code3 = api.post("/auth/me/telegram-link", token=master_token)["url"].split("start=link_")[1]
    who = api.post("/link-telegram-code", **BOT, json={"code": code3, "telegram_user_id": tg + 1})
    assert who["role"] == "master" and who["user_id"] == master["id"]

    # Отвязка
    me2 = api.delete("/auth/me/telegram", token=admin2)
    assert me2["telegramLinked"] is False
    assert api.get("/identify", **BOT, params={"telegram_user_id": tg})["role"] is None


def test_link_without_bot(new_salon: Salon, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "telegram_bot_token", "")
    s, api = new_salon, new_salon.api
    assert api.get("/telegram/bot", token=s.su, salon=s.id)["configured"] is False
    assert api.get("/config", **BOT) == {"token": None, "username": None}
    api.post("/auth/me/telegram-link", token=s.su, expect=409)
