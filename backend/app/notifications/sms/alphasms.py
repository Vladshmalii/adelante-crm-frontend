"""Провайдер AlphaSMS — JSON API v1.5 (alphasms-api-json.1.5.pdf от 04.04.2024, сверено 2026-12-08).

- Один endpoint: POST https://alphasms.ua/api/json.php, JSON {auth: <API-ключ>, data: [...]},
  в data — пачка запросов {type: sms | status | balance, ...}.
- HTTP-статус — 200 на любой разобранный запрос; результат в теле:
  {success, error?, data: [{success, error?, data}, ...]} — по элементу на каждый запрос пачки.
  Ошибка всего запроса (неверный ключ) — {success: false, error: "Access denied"}.
- Отправка: {type: "sms", id, phone, sms_signature, sms_message} → data: {id, msg_id, parts}.
  id — наш ключ (строка принимается и возвращается как есть).
- Статус: {type: "status", id} — по НАШЕМУ id, поэтому provider_message_id = reference.
  Неизвестный id — элемент {success: false, error: "Message not found"}.
- Идемпотентность повтора по id в документации не описана: перед отправкой спрашиваем
  статус по id — если сообщение уже есть (повтор после таймаута), второго SMS не будет.
- Стоимость в ответе не возвращается: сегменты = parts, стоимость — по ADELANTE_SMS_PRICE_UAH.

Ключ в URL не передаётся, тело запроса не логируется; текст ошибок — только ответ AlphaSMS.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from app.notifications.sms.base import (
    DeliveryStatus,
    SendResult,
    SmsPermanentError,
    SmsTemporaryError,
)
from app.notifications.sms.text import segments

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

DEFAULT_API_URL = "https://alphasms.ua/api/json.php"
NOT_FOUND = "message not found"
ACCESS_DENIED = "access denied"
# Ошибки отдельного сообщения, после которых имеет смысл повторить
TEMPORARY_HINTS = ("try again", "too many", "limit", "timeout", "temporar", "internal")

STATUS_MAP = {
    "DELIVERED": DeliveryStatus.DELIVERED,
    "READ": DeliveryStatus.DELIVERED,
    "PARTIALLY DELIVERED": DeliveryStatus.DELIVERED,
    "EXPIRED": DeliveryStatus.UNDELIVERED,
    "DELETED": DeliveryStatus.UNDELIVERED,
    "FILTERED": DeliveryStatus.UNDELIVERED,
    "INVALID DESTINATION ADDRESS": DeliveryStatus.UNDELIVERED,
    "INVALID SOURCE ADDRESS": DeliveryStatus.UNDELIVERED,
    "NO ROUTE": DeliveryStatus.UNDELIVERED,
    "REJECTED": DeliveryStatus.UNDELIVERED,
    "SIM FULL": DeliveryStatus.UNDELIVERED,
    "UNDELIVERABLE": DeliveryStatus.UNDELIVERED,
    "ACCEPTED": DeliveryStatus.SENT,
    "QUEUED": DeliveryStatus.SENT,
    "ROUTING": DeliveryStatus.SENT,
    "WAIT": DeliveryStatus.SENT,
    "UNKNOWN": DeliveryStatus.SENT,
    "REPLIED": DeliveryStatus.SENT,
}
STATUS_BATCH = 100


@dataclass(frozen=True)
class Balance:
    amount: Decimal
    currency: str


class AlphaSmsProvider:
    name = "alphasms"

    def __init__(
        self,
        api_key: str,
        sender: str,
        *,
        api_url: str = DEFAULT_API_URL,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._sender = sender
        self._api_url = api_url
        self._timeout = timeout
        self._transport = transport

    def __repr__(self) -> str:  # ключ не должен попасть в логи через repr
        return f"AlphaSmsProvider(sender={self._sender!r})"

    def _call(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Пачка запросов → по элементу ответа на каждый (в том же порядке)."""
        if not self._api_key:
            raise SmsPermanentError("AlphaSMS: не задано API-ключ (Налаштування → Нагадування)")
        try:
            with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
                response = client.post(self._api_url, json={"auth": self._api_key, "data": items})
        except httpx.TransportError as exc:
            raise SmsTemporaryError(f"AlphaSMS недоступний: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise SmsTemporaryError(f"AlphaSMS відповів HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise SmsTemporaryError("AlphaSMS: некоректна відповідь") from None
        if not isinstance(body, dict):
            raise SmsTemporaryError("AlphaSMS: некоректна відповідь")
        if body.get("success") is not True:
            error = str(body.get("error") or "невідома помилка")
            if error.lower() == ACCESS_DENIED:
                raise SmsPermanentError("AlphaSMS: невірний API-ключ (Access denied)")
            raise SmsTemporaryError(f"AlphaSMS: {error}")
        results = body.get("data")
        if not isinstance(results, list) or len(results) != len(items):
            raise SmsTemporaryError("AlphaSMS: некоректна відповідь")
        return [r if isinstance(r, dict) else {} for r in results]

    @staticmethod
    def _item_error(item: dict[str, Any]) -> Exception:
        error = str(item.get("error") or "невідома помилка")
        message = f"AlphaSMS: {error}"
        if any(hint in error.lower() for hint in TEMPORARY_HINTS):
            return SmsTemporaryError(message)
        return SmsPermanentError(message)

    def _status_item(self, item: dict[str, Any]) -> DeliveryStatus | None:
        status = str((item.get("data") or {}).get("status") or "").upper()
        mapped = STATUS_MAP.get(status)
        if mapped is None:
            logger.warning("AlphaSMS: невідомий статус %r", status)
        return mapped

    def send(self, phone: str, text: str, reference: str) -> SendResult:
        # Повтор после таймаута: если первое сообщение дошло до AlphaSMS — не дублируем
        (existing,) = self._call([{"type": "status", "id": reference}])
        if existing.get("success") is True:
            logger.info("AlphaSMS: повідомлення %s вже прийняте — повтор пропущено", reference)
            return SendResult(provider_message_id=reference, segments=segments(text))

        (item,) = self._call(
            [
                {
                    "type": "sms",
                    "id": reference,
                    "phone": phone,
                    "sms_signature": self._sender,
                    "sms_message": text,
                }
            ]
        )
        if item.get("success") is not True:
            raise self._item_error(item)
        data = item.get("data") or {}
        parts = _int(data.get("parts")) if isinstance(data, dict) else -1
        return SendResult(
            provider_message_id=reference,
            segments=parts if parts > 0 else segments(text),
        )

    def fetch_status(self, message_ids: list[str]) -> dict[str, DeliveryStatus]:
        statuses: dict[str, DeliveryStatus] = {}
        for i in range(0, len(message_ids), STATUS_BATCH):
            batch = message_ids[i : i + STATUS_BATCH]
            results = self._call([{"type": "status", "id": mid} for mid in batch])
            for mid, item in zip(batch, results, strict=True):
                if item.get("success") is not True:
                    if str(item.get("error") or "").lower() != NOT_FOUND:
                        logger.warning("AlphaSMS: статус %s — %s", mid, item.get("error"))
                    continue
                status = self._status_item(item)
                if status is not None:
                    statuses[mid] = status
        return statuses

    def balance(self) -> Balance:
        (item,) = self._call([{"type": "balance"}])
        data = item.get("data")
        if item.get("success") is not True or not isinstance(data, dict):
            raise self._item_error(item)
        try:
            amount = Decimal(str(data.get("amount")))
        except ArithmeticError:
            raise SmsTemporaryError("AlphaSMS: некоректна відповідь") from None
        return Balance(amount=amount, currency=str(data.get("currency") or "UAH"))


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1
