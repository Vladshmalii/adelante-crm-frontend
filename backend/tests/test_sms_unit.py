"""SMS без БД: текст напоминания, номер получателя, провайдеры (AlphaSMS — на моках HTTP)."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.notifications.sms import (
    ConsoleProvider,
    DeliveryStatus,
    SmsPermanentError,
    SmsTemporaryError,
)
from app.notifications.sms.alphasms import AlphaSmsProvider
from app.notifications.sms.text import (
    SKIP_BAD_PHONE,
    SKIP_NO_PHONE,
    reminder_text,
    segments,
    skip_reason,
    sms_phone,
    ucs2_length,
)
from app.timeutils import SALON_TZ

NOW = datetime(2026, 11, 3, 9, 0, tzinfo=SALON_TZ)


def _at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=SALON_TZ)


# --- Текст --------------------------------------------------------------------


def test_text_example_from_spec() -> None:
    text = reminder_text(_at(3, 14, 30), "Adelante Позняки", NOW)
    assert text == "Нагадуємо: сьогодні о 14:30, Adelante Позняки. Чекаємо!"
    assert len(text) == 55


def test_text_day_labels() -> None:
    assert reminder_text(_at(4, 10, 0), "A", NOW).startswith("Нагадуємо: завтра о 10:00")
    assert reminder_text(_at(6, 9, 5), "A", NOW).startswith("Нагадуємо: 06.11 о 09:05")


def test_text_uses_kyiv_time() -> None:
    # 21:30 UTC 3 ноября = 23:30 по Киеву того же дня (зимнее время, UTC+2)
    start = datetime(2026, 11, 3, 21, 30, tzinfo=UTC)
    now = datetime(2026, 11, 3, 21, 0, tzinfo=UTC)
    assert reminder_text(start, None, now) == "Нагадуємо: сьогодні о 23:30. Чекаємо!"
    # 22:30 UTC — уже 00:30 4 ноября по Киеву: «сьогодні» относительно киевского now
    start = datetime(2026, 11, 3, 22, 30, tzinfo=UTC)
    now = datetime(2026, 11, 3, 22, 10, tzinfo=UTC)
    assert reminder_text(start, None, now).startswith("Нагадуємо: сьогодні о 00:30")
    # А для киевского вечера 3-го это «завтра»
    assert reminder_text(start, None, _at(3, 23, 0)).startswith("Нагадуємо: завтра о 00:30")


@pytest.mark.parametrize(
    "salon",
    [
        "Adelante " + "Дуже Довга Назва Салону Краси " * 5,
        "Салон 💅💅💅💅💅💅💅💅💅💅💅💅💅💅💅💅💅💅💅",
        "A" * 31,
        "A" * 32,
        "Б" * 200,
        "   ",
        None,
    ],
)
@pytest.mark.parametrize("start", [_at(3, 14, 30), _at(4, 14, 30), _at(20, 14, 30)])
def test_text_always_fits_one_sms(salon: str | None, start: datetime) -> None:
    text = reminder_text(start, salon, NOW)
    assert ucs2_length(text) <= 70
    assert segments(text) == 1
    assert text.startswith("Нагадуємо: ") and text.endswith(". Чекаємо!")


def test_text_long_salon_is_shortened_with_ellipsis() -> None:
    text = reminder_text(_at(3, 14, 30), "A" * 32, NOW)
    assert text == "Нагадуємо: сьогодні о 14:30, " + "A" * 30 + "…. Чекаємо!"
    assert len(text) == 70
    # Ровно 31 символ влезает без сокращения
    assert "…" not in reminder_text(_at(3, 14, 30), "A" * 31, NOW)


def test_text_without_salon() -> None:
    assert reminder_text(_at(3, 14, 30), "", NOW) == "Нагадуємо: сьогодні о 14:30. Чекаємо!"


def test_segments() -> None:
    assert segments("Я" * 70) == 1
    assert segments("Я" * 71) == 2
    assert segments("Я" * 134) == 2
    assert segments("Я" * 135) == 3
    assert segments("💅" * 35) == 1
    assert segments("💅" * 36) == 2


# --- Номер --------------------------------------------------------------------


def test_sms_phone_formats() -> None:
    for raw in ("+380 (67) 123-45-67", "0671234567", "380671234567", "671234567", "+38067 1234567"):
        assert sms_phone(raw) == "380671234567", raw


@pytest.mark.parametrize("raw", [None, "", "  ", "+48 512 345 678", "+1 202 555 0143", "12345"])
def test_sms_phone_rejects(raw: str | None) -> None:
    assert sms_phone(raw) is None


def test_skip_reason() -> None:
    assert skip_reason(None) == SKIP_NO_PHONE
    assert skip_reason(" ") == SKIP_NO_PHONE
    assert skip_reason("+48512345678") == SKIP_BAD_PHONE


# --- Провайдеры ---------------------------------------------------------------


def test_console_provider(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    result = ConsoleProvider().send("380671234567", "Нагадуємо", "ref-1")
    assert result.provider_message_id == "console-ref-1"
    assert result.segments == 1
    assert "380671234567" in caplog.text


KEY = "secret-key-123"
URL = "https://alphasms.ua/api/json.php"
NOT_FOUND = {"success": False, "error": "Message not found"}


def _alpha(handler: Any) -> tuple[AlphaSmsProvider, list[dict[str, Any]]]:
    """Провайдер на моке; handler(item) → элемент ответа на каждый запрос пачки."""
    bodies: list[dict[str, Any]] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL
        assert KEY not in str(request.url)
        body = json.loads(request.content)
        bodies.append(body)
        result = handler(body)
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json=result)

    provider = AlphaSmsProvider(KEY, "ADELANTE", transport=httpx.MockTransport(wrapped))
    return provider, bodies


def _items(per_item: Any) -> Any:
    return lambda body: {"success": True, "data": [per_item(i) for i in body["data"]]}


def _sent_ok(item: dict[str, Any]) -> dict[str, Any]:
    if item["type"] == "status":
        return NOT_FOUND
    return {"success": True, "data": {"id": item["id"], "msg_id": 123456789, "parts": 1}}


def test_alphasms_send_success() -> None:
    provider, bodies = _alpha(_items(_sent_ok))
    result = provider.send("380671234567", "Нагадуємо: сьогодні о 14:30. Чекаємо!", "evt-1")
    # Статус AlphaSMS спрашивается по нашему id — он и есть provider_message_id
    assert result.provider_message_id == "evt-1"
    assert result.segments == 1
    assert result.cost is None

    assert [b["auth"] for b in bodies] == [KEY, KEY]
    assert bodies[0]["data"] == [{"type": "status", "id": "evt-1"}]
    assert bodies[1]["data"] == [
        {
            "type": "sms",
            "id": "evt-1",
            "phone": "380671234567",
            "sms_signature": "ADELANTE",
            "sms_message": "Нагадуємо: сьогодні о 14:30. Чекаємо!",
        }
    ]


def test_alphasms_segments_from_parts() -> None:
    def item(i: dict[str, Any]) -> dict[str, Any]:
        if i["type"] == "status":
            return NOT_FOUND
        return {"success": True, "data": {"id": i["id"], "msg_id": 1, "parts": 3}}

    provider, _ = _alpha(_items(item))
    assert provider.send("380671234567", "x", "evt-1").segments == 3


def test_alphasms_retry_after_timeout_does_not_send_twice() -> None:
    """Сообщение с этим id уже есть у AlphaSMS — второе не отправляется."""

    def item(i: dict[str, Any]) -> dict[str, Any]:
        assert i["type"] == "status", "повторная отправка"
        return {"success": True, "data": {"id": i["id"], "type": "sms", "status": "QUEUED"}}

    provider, bodies = _alpha(_items(item))
    assert provider.send("380671234567", "x", "evt-1").provider_message_id == "evt-1"
    assert len(bodies) == 1


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        ("Operator not supported", SmsPermanentError),
        ("Error in sms alphaname", SmsPermanentError),
        ("Not enough money", SmsPermanentError),
        ("Too many requests, try again later", SmsTemporaryError),
    ],
)
def test_alphasms_item_errors(error: str, kind: type[Exception]) -> None:
    def item(i: dict[str, Any]) -> dict[str, Any]:
        if i["type"] == "status":
            return NOT_FOUND
        return {"success": False, "error": error, "data": {"id": i["id"]}}

    provider, _ = _alpha(_items(item))
    with pytest.raises(kind, match=error):
        provider.send("380671234567", "x", "evt-1")


def test_alphasms_access_denied_is_permanent() -> None:
    provider, _ = _alpha(lambda body: {"success": False, "error": "Access denied"})
    with pytest.raises(SmsPermanentError, match="API-ключ"):
        provider.send("380671234567", "x", "evt-1")


@pytest.mark.parametrize("http_status", [500, 502, 503, 429])
def test_alphasms_http_errors_are_temporary(http_status: int) -> None:
    provider, _ = _alpha(lambda body: httpx.Response(http_status, text="oops"))
    with pytest.raises(SmsTemporaryError):
        provider.send("380671234567", "x", "evt-1")


def test_alphasms_network_error_is_temporary_and_hides_key() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect {request.url} {request.content!r}")

    provider = AlphaSmsProvider(KEY, "ADELANTE", transport=httpx.MockTransport(fail))
    with pytest.raises(SmsTemporaryError) as info:
        provider.send("380671234567", "x", "evt-1")
    assert KEY not in str(info.value)
    assert info.value.__cause__ is None
    assert KEY not in repr(provider)


@pytest.mark.parametrize("body", ["<html>", "[]", '{"success": true, "data": []}'])
def test_alphasms_bad_response_is_temporary(body: str) -> None:
    provider, _ = _alpha(lambda b: httpx.Response(200, text=body))
    with pytest.raises(SmsTemporaryError):
        provider.send("380671234567", "x", "evt-1")


def test_alphasms_without_key_is_permanent() -> None:
    provider = AlphaSmsProvider("", "ADELANTE", transport=httpx.MockTransport(lambda r: None))  # type: ignore[arg-type,return-value]
    with pytest.raises(SmsPermanentError, match="API-ключ"):
        provider.send("380671234567", "x", "evt-1")


def test_alphasms_fetch_status() -> None:
    statuses = {
        "a": "DELIVERED",
        "b": "UNDELIVERABLE",
        "c": "QUEUED",
        "d": "REJECTED",
        "e": "INVALID DESTINATION ADDRESS",
        "f": "WAIT",
    }

    def item(i: dict[str, Any]) -> dict[str, Any]:
        assert i["type"] == "status"
        if i["id"] not in statuses:
            return NOT_FOUND
        return {
            "success": True,
            "data": {"id": i["id"], "type": "sms", "status": statuses[i["id"]]},
        }

    provider, bodies = _alpha(_items(item))
    assert provider.fetch_status(["a", "b", "c", "d", "e", "f", "zzz"]) == {
        "a": DeliveryStatus.DELIVERED,
        "b": DeliveryStatus.UNDELIVERED,
        "c": DeliveryStatus.SENT,
        "d": DeliveryStatus.UNDELIVERED,
        "e": DeliveryStatus.UNDELIVERED,
        "f": DeliveryStatus.SENT,
    }
    assert len(bodies) == 1


def test_alphasms_fetch_status_in_batches() -> None:
    def handler(body: dict[str, Any]) -> dict[str, Any]:
        assert len(body["data"]) <= 100
        return _items(lambda i: {"success": True, "data": {"id": i["id"], "status": "DELIVERED"}})(
            body
        )

    provider, bodies = _alpha(handler)
    assert len(provider.fetch_status([str(i) for i in range(250)])) == 250
    assert len(bodies) == 3


def test_alphasms_balance() -> None:
    provider, bodies = _alpha(
        lambda body: {
            "success": True,
            "data": [{"success": True, "data": {"amount": 411.5624, "currency": "UAH"}}],
        }
    )
    balance = provider.balance()
    assert str(balance.amount) == "411.5624" and balance.currency == "UAH"
    assert bodies[0]["data"] == [{"type": "balance"}]


def test_get_provider_prefers_salon_key() -> None:
    from app.notifications.sms import get_provider

    assert isinstance(get_provider(), ConsoleProvider)
    salon = get_provider("salon-key", "SALON")
    assert isinstance(salon, AlphaSmsProvider)
    assert repr(salon) == "AlphaSmsProvider(sender='SALON')"
    assert repr(get_provider("salon-key")) == "AlphaSmsProvider(sender='ADELANTE')"
