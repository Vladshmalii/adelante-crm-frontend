"""Сеть филиалов: время на дорогу между салонами и связки услуг.

Мастер работает в нескольких салонах (master_salons); занятость в одном салоне
закрывает время в другом с запасом на дорогу (docs/multi-branch-masters.md).
Пара салонов хранится упорядоченно (salon_a_id < salon_b_id) — дорога симметрична.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, SmallInteger, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MasterBase

# Нет настройки для пары — столько минут на дорогу
DEFAULT_TRAVEL_MINUTES = 15


class SalonTravelTime(MasterBase):
    __tablename__ = "salon_travel_times"
    __table_args__ = (
        CheckConstraint("salon_a_id < salon_b_id", name="ordered_pair"),
        CheckConstraint("minutes >= 0 AND minutes <= 240", name="minutes_range"),
    )

    salon_a_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salons.id"), primary_key=True)
    salon_b_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salons.id"), primary_key=True)
    minutes: Mapped[int] = mapped_column(SmallInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MasterTravelOverride(MasterBase):
    """Своё время на дорогу у мастера для пары салонов (важнее настройки пары)."""

    __tablename__ = "master_travel_overrides"
    __table_args__ = (
        CheckConstraint("salon_a_id < salon_b_id", name="ordered_pair"),
        CheckConstraint("minutes >= 0 AND minutes <= 240", name="minutes_range"),
    )

    master_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("masters.id"), primary_key=True)
    salon_a_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salons.id"), primary_key=True)
    salon_b_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salons.id"), primary_key=True)
    minutes: Mapped[int] = mapped_column(SmallInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ServiceLink(MasterBase):
    """Услуга салона в группе «одна и та же услуга в разных филиалах».

    service_id ссылается на шард салона (FK между базами нет). В группе не больше
    одной услуги на салон — unique (group_id, salon_id).
    """

    __tablename__ = "service_links"
    __table_args__ = (Index("ix_service_links_group_salon", "group_id", "salon_id", unique=True),)

    service_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    salon_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salons.id"))
    group_id: Mapped[uuid.UUID] = mapped_column(Uuid)


def ordered_pair(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """Пара салонов в порядке хранения (сравнение как в Postgres — по байтам UUID)."""
    return (a, b) if a.bytes < b.bytes else (b, a)
