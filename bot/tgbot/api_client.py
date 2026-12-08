"""HTTP-клиент к Bot API backend'а.

Бот не имеет доступа к БД: любые данные — только через /api/bot/* с
service-ключом.
"""

from datetime import date
from typing import Any

import httpx

from tgbot.config import get_settings


class BackendClient:
    def __init__(self) -> None:
        settings = get_settings()
        self._client = httpx.AsyncClient(
            base_url=settings.api_base_url,
            headers={"X-API-Key": settings.bot_api_key},
            timeout=10.0,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def identify(self, telegram_user_id: int) -> dict[str, Any]:
        response = await self._client.get(
            "/api/bot/identify", params={"telegram_user_id": telegram_user_id}
        )
        response.raise_for_status()
        return response.json()

    async def link_telegram(self, phone: str, telegram_user_id: int) -> dict[str, Any]:
        """Привязка по телефону: администратор, мастер и/или клиент."""
        response = await self._client.post(
            "/api/bot/link-telegram",
            json={"phone": phone, "telegram_user_id": telegram_user_id},
        )
        response.raise_for_status()
        return response.json()

    async def link_by_code(self, code: str, telegram_user_id: int) -> dict[str, Any] | None:
        """Привязка по одноразовой ссылке из профиля CRM; None — ссылка недействительна."""
        response = await self._client.post(
            "/api/bot/link-telegram-code",
            json={"code": code, "telegram_user_id": telegram_user_id},
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    async def bot_token(self) -> str | None:
        """Текущий токен бота: из CRM, иначе из окружения backend'а."""
        response = await self._client.get("/api/bot/config")
        response.raise_for_status()
        token = response.json().get("token")
        return str(token) if token else None

    async def salons(self) -> list[dict[str, Any]]:
        """Салоны со ссылками на сайт записи."""
        response = await self._client.get("/api/bot/salons")
        response.raise_for_status()
        return response.json()

    async def client_loyalty(self, telegram_user_id: int) -> dict[str, Any] | None:
        """Баланс счёта, карта и кешбэк клиента; None — клиент не найден."""
        response = await self._client.get(
            f"/api/bot/clients/by-telegram/{telegram_user_id}/loyalty"
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    async def client_reminders(self, telegram_user_id: int) -> str | None:
        """Канал напоминаний клиента: auto | telegram | sms | none; None — клиент не найден."""
        response = await self._client.get(
            f"/api/bot/clients/by-telegram/{telegram_user_id}/reminders"
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return str(response.json()["channel"])

    async def set_client_reminders(self, telegram_user_id: int, channel: str) -> str | None:
        """Сменить свой канал напоминаний; None — клиент не найден."""
        response = await self._client.put(
            f"/api/bot/clients/by-telegram/{telegram_user_id}/reminders",
            json={"channel": channel},
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return str(response.json()["channel"])

    async def master_records(self, telegram_user_id: int, day: date) -> dict[str, Any] | None:
        """Записи мастера на день во всех его салонах; None — не мастер."""
        response = await self._client.get(
            "/api/bot/masters/records",
            params={"telegram_user_id": telegram_user_id, "day": day.isoformat()},
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
