"""Пакеты импорта и внешние ссылки (altegio-import-base.md, раздел 3)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.shard import (
    ExternalRef,
    ImportBatch,
    ImportBatchStatus,
    ImportKind,
    ImportSource,
)

# author — CurrentAuthor (id, name); Any, чтобы сервис не зависел от слоя API


async def start_batch(
    session: AsyncSession,
    *,
    kind: ImportKind,
    file_name: str | None,
    author: Any,
    source: ImportSource = ImportSource.ALTEGIO,
) -> ImportBatch:
    batch = ImportBatch(
        source=source,
        kind=kind,
        file_name=(file_name or "file")[:255],
        status=ImportBatchStatus.COMPLETED,
        stats={},
        errors=[],
        author_id=author.id,
        author_name=author.name,
    )
    session.add(batch)
    await session.flush()
    return batch


async def finish_batch(
    session: AsyncSession,
    batch: ImportBatch,
    *,
    stats: dict[str, Any],
    errors: list[str],
    period_from: datetime | None = None,
    period_to: datetime | None = None,
) -> None:
    batch.stats = stats
    batch.errors = errors
    batch.period_from = period_from
    batch.period_to = period_to
    await session.flush()


async def lock_batch(session: AsyncSession, batch_id: uuid.UUID, kind: ImportKind) -> ImportBatch:
    """Пакет для отката: чужой kind — 404, уже откачен — 409."""
    batch = await session.scalar(
        select(ImportBatch).where(ImportBatch.id == batch_id).with_for_update()
    )
    if batch is None or batch.kind != kind:
        raise HTTPException(404, "Імпорт не знайдено")
    if batch.status == ImportBatchStatus.ROLLED_BACK:
        raise HTTPException(409, "Імпорт уже відкочено")
    return batch


def mark_rolled_back(batch: ImportBatch, author: Any) -> None:
    batch.status = ImportBatchStatus.ROLLED_BACK
    batch.rolled_back_at = datetime.now(UTC)
    batch.rolled_back_by_id = author.id
    batch.rolled_back_by_name = author.name


async def get_ref(
    session: AsyncSession,
    entity: str,
    external_id: str,
    source: ImportSource = ImportSource.ALTEGIO,
) -> uuid.UUID | None:
    return await session.scalar(
        select(ExternalRef.internal_id).where(
            ExternalRef.source == source,
            ExternalRef.entity == entity,
            ExternalRef.external_id == external_id,
        )
    )


async def get_refs(
    session: AsyncSession, entity: str, source: ImportSource = ImportSource.ALTEGIO
) -> dict[str, uuid.UUID]:
    rows = await session.execute(
        select(ExternalRef.external_id, ExternalRef.internal_id).where(
            ExternalRef.source == source, ExternalRef.entity == entity
        )
    )
    return {external_id: internal_id for external_id, internal_id in rows.all()}


async def put_ref(
    session: AsyncSession,
    entity: str,
    external_id: str,
    internal_id: uuid.UUID,
    batch: ImportBatch | None,
    source: ImportSource = ImportSource.ALTEGIO,
) -> None:
    """Upsert ссылки: повторный импорт переписывает internal_id и пакет."""
    batch_id = batch.id if batch is not None else None
    stmt = insert(ExternalRef).values(
        source=source.value,
        entity=entity,
        external_id=external_id,
        internal_id=internal_id,
        import_batch_id=batch_id,
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[ExternalRef.source, ExternalRef.entity, ExternalRef.external_id],
            set_={
                "internal_id": internal_id,
                "import_batch_id": batch_id,
                "updated_at": datetime.now(UTC),
            },
        )
    )


async def delete_ref(
    session: AsyncSession,
    entity: str,
    external_id: str,
    source: ImportSource = ImportSource.ALTEGIO,
) -> None:
    await session.execute(
        delete(ExternalRef).where(
            ExternalRef.source == source,
            ExternalRef.entity == entity,
            ExternalRef.external_id == external_id,
        )
    )


async def drop_refs(session: AsyncSession, batch: ImportBatch) -> None:
    """Откат: ссылки, созданные или переписанные пакетом, удаляются."""
    await session.execute(delete(ExternalRef).where(ExternalRef.import_batch_id == batch.id))
