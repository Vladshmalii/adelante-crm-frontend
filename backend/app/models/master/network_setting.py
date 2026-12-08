"""Настройки уровня сети (key → value), общие для всех салонов.

Сейчас: telegram_bot — токен и имя единого бота сети (backend/docs/telegram-bot.md).
"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MasterBase


class NetworkSetting(MasterBase):
    __tablename__ = "network_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
