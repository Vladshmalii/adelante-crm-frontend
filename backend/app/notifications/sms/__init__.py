"""SMS: интерфейс провайдера, реализации и текст напоминания (backend/docs/sms-reminders.md)."""

from sqlalchemy.orm import Session

from app.config import get_settings
from app.notifications.sms.alphasms import AlphaSmsProvider, Balance
from app.notifications.sms.base import (
    DeliveryStatus,
    SendResult,
    SmsError,
    SmsPermanentError,
    SmsProvider,
    SmsTemporaryError,
)
from app.notifications.sms.console import ConsoleProvider


def get_provider(api_key: str | None = None, sender: str | None = None) -> SmsProvider:
    """Провайдер салона.

    Задан API-ключ салона (Налаштування → Нагадування) — AlphaSMS с этим ключом и
    альфа-именем салона (по умолчанию ADELANTE_SMS_SENDER). Иначе — общий провайдер
    из ADELANTE_SMS_PROVIDER: console (по умолчанию) или alphasms с ADELANTE_ALPHASMS_API_KEY.
    """
    settings = get_settings()
    if api_key or settings.sms_provider == "alphasms":
        return AlphaSmsProvider(
            api_key or settings.alphasms_api_key.get_secret_value(),
            sender or settings.sms_sender,
            api_url=settings.alphasms_api_url,
        )
    return ConsoleProvider()


def provider_for_shard(session: Session) -> SmsProvider:
    """Провайдер по SMS-настройкам салона из его шарда (sync-сессия воркера)."""
    from app.services.salon_settings import load_sms_sync

    sms = load_sms_sync(session)
    return get_provider(sms.api_key, sms.sender)


__all__ = [
    "AlphaSmsProvider",
    "Balance",
    "ConsoleProvider",
    "DeliveryStatus",
    "SendResult",
    "SmsError",
    "SmsPermanentError",
    "SmsProvider",
    "SmsTemporaryError",
    "get_provider",
    "provider_for_shard",
]
