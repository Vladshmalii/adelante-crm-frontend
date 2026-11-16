"""Импорт из внешних систем (Altegio): пакеты загрузок и ссылки на внешние ID.

Один загруженный файл — пакет (ImportBatch): по нему видно, кто и что загрузил,
и по нему же откатывается импорт журналов склада и финансов. ExternalRef —
соответствие «объект во внешней системе → наш объект», чтобы повторный импорт
того же файла не создавал дублей (backend/docs/altegio-import-base.md).
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import ShardBase, str_enum


class ImportSource(enum.StrEnum):
    ALTEGIO = "altegio"


class ImportKind(enum.StrEnum):
    SERVICES = "services"
    INVENTORY = "inventory"
    FINANCES = "finances"


class ImportBatchStatus(enum.StrEnum):
    COMPLETED = "completed"
    ROLLED_BACK = "rolled_back"


class ImportBatch(ShardBase):
    __tablename__ = "import_batches"
    __table_args__ = (Index("ix_import_batches_kind_created_at", "kind", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source: Mapped[ImportSource] = mapped_column(str_enum(ImportSource, 16))
    kind: Mapped[ImportKind] = mapped_column(str_enum(ImportKind, 32))
    file_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[ImportBatchStatus] = mapped_column(
        str_enum(ImportBatchStatus, 16), default=ImportBatchStatus.COMPLETED
    )
    # Счётчики задачи ({"created": 10, ...}) и ошибки строк файла
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    errors: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # Диапазон дат журнала (склад, финансы)
    period_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    author_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    author_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rolled_back_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    rolled_back_by_name: Mapped[str | None] = mapped_column(String(255))


class ExternalRef(ShardBase):
    """Внешний ID → наш объект. FK на объект нет: сущности разные, мастер — в Master DB.

    entity: service, service_category, master, product, stock_movement,
    cash_register, finance_operation. external_id — ID во внешней системе или
    ключ строки журнала (хеш), см. спеки задач.
    """

    __tablename__ = "external_refs"
    __table_args__ = (Index("ix_external_refs_entity_internal_id", "entity", "internal_id"),)

    source: Mapped[ImportSource] = mapped_column(str_enum(ImportSource, 16), primary_key=True)
    entity: Mapped[str] = mapped_column(String(32), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    internal_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    import_batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("import_batches.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
