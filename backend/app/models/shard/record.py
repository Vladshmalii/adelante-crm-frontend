import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import ShardBase, str_enum


class RecordStatus(enum.StrEnum):
    SCHEDULED = "scheduled"
    CONFIRMED = "confirmed"
    ARRIVED = "arrived"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"


class RecordSource(enum.StrEnum):
    ADMIN = "admin"
    BOOKING = "booking"
    BOT = "bot"
    PHONE = "phone"
    WALK_IN = "walk_in"


class PaymentStatus(enum.StrEnum):
    UNPAID = "unpaid"
    PARTIAL = "partial"
    PAID = "paid"


class DiscountSource(enum.StrEnum):
    """Источник применённой скидки: одна, наибольшая в гривнах (loyalty-accounts.md, раздел 6)."""

    NONE = "none"
    CLIENT = "client"  # личная скидка клиента (Client.discount_percent)
    CARD_PERCENT = "card_percent"  # % уровня карты
    CARD_FIXED = "card_fixed"  # фиксированная скидка уровня карты


class RecordImportance(enum.StrEnum):
    STANDARD = "standard"
    IMPORTANT = "important"
    SPECIAL = "special"


class Record(ShardBase):
    """Запись клиента к мастеру.

    Услуг в записи может быть несколько (record_services, по порядку): их
    выполняет подряд один мастер, end_at/price/total_amount — суммы по
    услугам.

    master_id = NULL — запись «Без майстра» (очередь), мастера назначают позже.
    Завершить и оплатить такую запись нельзя.

    master_id / client_id ссылаются на Master DB (FK между базами невозможен —
    валидация в сервис-слое). Снапшот-поля копируются при создании, чтобы
    история читалась без cross-DB JOIN.

    Уникального индекса на (master_id, start_at) сознательно НЕТ: из админки
    допустимы две записи на одно время; занятость слота для публичного сайта
    проверяется в сервис-слое под advisory lock.
    """

    __tablename__ = "records"
    __table_args__ = (
        Index("ix_records_master_start", "master_id", "start_at"),
        Index("ix_records_reminder_scan", "start_at", "reminder_sent_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # NULL — запись без клиента (услуга без имени: «просто послуга» в журнале)
    client_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    master_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Фактическое время визита (аудит на вкладке «Записи»)
    actual_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actual_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[RecordStatus] = mapped_column(
        str_enum(RecordStatus, 16), default=RecordStatus.SCHEDULED
    )
    source: Mapped[RecordSource] = mapped_column(str_enum(RecordSource, 16))
    payment_status: Mapped[PaymentStatus] = mapped_column(
        str_enum(PaymentStatus, 16), default=PaymentStatus.UNPAID
    )
    importance: Mapped[RecordImportance] = mapped_column(
        str_enum(RecordImportance, 16),
        default=RecordImportance.STANDARD,
    )

    # Снапшот цены на момент записи: price — базовая цена услуги,
    # total_amount — итог со скидками (при создании равны; при оплате —
    # price − бонусные услуги − скидка, при отмене чека — снова price)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal(0))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal(0))
    # Снапшот скидки визита и карты лояльности (Master DB) на момент оплаты
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal(0), server_default="0"
    )
    discount_source: Mapped[DiscountSource] = mapped_column(
        str_enum(DiscountSource, 16), default=DiscountSource.NONE, server_default="none"
    )
    loyalty_card_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    # Денормализованный снапшот из Master DB на момент создания
    client_name: Mapped[str | None] = mapped_column(String(255))
    client_phone: Mapped[str | None] = mapped_column(String(32))
    master_name: Mapped[str | None] = mapped_column(String(255))

    # «Запись для другого человека» (форма календаря)
    visitor_name: Mapped[str | None] = mapped_column(String(255))
    visitor_phone: Mapped[str | None] = mapped_column(String(32))

    comment: Mapped[str | None] = mapped_column(String(2000))
    # «Скоротити дорогу»: время на дорогу между этой записью и записями мастера
    # в других филиалах не учитывается (docs/multi-branch-masters.md)
    travel_waived: Mapped[bool] = mapped_column(default=False, server_default="false")
    internal_notes: Mapped[str | None] = mapped_column(String(4000))

    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_by_name: Mapped[str | None] = mapped_column(String(255))
    closed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    closed_by_name: Mapped[str | None] = mapped_column(String(255))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Одноразовый токен для отзыва — выдаётся клиенту при завершении визита
    review_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)

    # Напоминание клиенту в Telegram за 30 минут; можно выключить для записи.
    # reminder_sent_at сбрасывается при переносе записи на будущее время
    reminder_enabled: Mapped[bool] = mapped_column(default=True, server_default="true")
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    photos: Mapped[list["RecordPhoto"]] = relationship(
        back_populates="record", cascade="all, delete-orphan", lazy="selectin"
    )
    services: Mapped[list["RecordService"]] = relationship(
        back_populates="record",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="RecordService.position",
    )

    @property
    def label(self) -> str:
        """Кто или что в записи: имя клиента, а у записи без клиента — её услуги."""
        if self.client_name:
            return self.client_name
        return ", ".join(s.name for s in self.services) or "Запис"


class RecordService(ShardBase):
    """Услуга в записи — снапшот названия, цены и длительности на момент записи."""

    __tablename__ = "record_services"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), index=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"), index=True)
    position: Mapped[int] = mapped_column(default=0)
    name: Mapped[str] = mapped_column(String(255))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    duration_minutes: Mapped[int]
    # Строка списана как бонусная услуга карты лояльности (цена 0 в итоге)
    is_bonus: Mapped[bool] = mapped_column(default=False, server_default="false")
    # Строка оплачена абонементом (subscriptions.md, раздел 6): в итоге 0 ₴. Абонемент —
    # в Master DB (без FK); списано единиц (1 или длительность на момент оплаты) и
    # стоимость для отчётов = round(unit_value × списано, 2) (решение 10)
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    subscription_units: Mapped[int | None]
    subscription_unit_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    record: Mapped[Record] = relationship(back_populates="services")


class RecordPhoto(ShardBase):
    """Фото визита — загружаются в модалке завершения, видны в истории клиента."""

    __tablename__ = "record_photos"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    record_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("records.id"), index=True)
    url: Mapped[str] = mapped_column(String(1024))
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    record: Mapped[Record] = relationship(back_populates="photos")
