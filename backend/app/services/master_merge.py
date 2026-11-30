"""Склейка мастеров: один человек — два профиля (например, после импорта из Altegio,
где у мастера свой профиль в каждом филиале). docs/multi-branch-masters.md.

Всё, что ссылается на source, переносится на target; source деактивируется с
merged_into_id. FK между базами нет, атомарности тоже — поэтому порядок:

1. шарды салонов source (по одному, каждый — своя транзакция);
2. Master DB (привязки к салонам, анкета, Telegram, вход) — последним.

Сбой на шаге 1 — повторный запуск дочищает: в обработанных шардах source уже нет,
а в Master DB source ещё привязан к своим салонам.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.master import (
    AccountTransaction,
    Master,
    MasterTravelOverride,
    master_salons,
)
from app.models.shard import (
    AuditAction,
    ExternalRef,
    Record,
    Review,
    StaffProfile,
    StaffShift,
    service_masters,
)
from app.services.audit import write_audit
from app.tenancy.registry import EngineRegistry

# Поля анкеты, которые переносятся с source, если у target они пустые
PERSON_FIELDS = (
    "middle_name",
    "last_name",
    "phone",
    "additional_phone",
    "gender",
    "birth_date",
    "avatar_url",
    "address",
    "emergency_contact_name",
    "emergency_contact_phone",
)


class MergeError(Exception):
    pass


@dataclass
class MergeResult:
    salons: list[uuid.UUID] = field(default_factory=list)
    records: int = 0


async def _merge_shard(
    session: AsyncSession, source: uuid.UUID, target: uuid.UUID, target_name: str
) -> int:
    records = await session.execute(
        update(Record)
        .where(Record.master_id == source)
        .values(master_id=target, master_name=target_name)
    )
    await session.execute(
        update(Record).where(Record.created_by == source).values(created_by=target)
    )
    await session.execute(update(Review).where(Review.master_id == source).values(master_id=target))
    await session.execute(
        update(service_masters)
        .where(service_masters.c.master_id == source)
        .values(master_id=target)
    )
    await session.execute(
        update(StaffShift).where(StaffShift.staff_id == source).values(staff_id=target)
    )
    await session.execute(
        update(StaffProfile).where(StaffProfile.master_id == source).values(master_id=target)
    )
    await session.execute(
        update(ExternalRef)
        .where(ExternalRef.entity == "master", ExternalRef.internal_id == source)
        .values(internal_id=target)
    )
    return records.rowcount or 0  # type: ignore[attr-defined]


async def merge_masters(
    *,
    registry: EngineRegistry,
    master_session: AsyncSession,
    source_id: uuid.UUID,
    target_id: uuid.UUID,
    allowed_salons: list[uuid.UUID],
    author_id: uuid.UUID | None,
    author_name: str | None,
) -> MergeResult:
    if source_id == target_id:
        raise MergeError("Оберіть двох різних майстрів")
    source = await master_session.get(Master, source_id)
    target = await master_session.get(Master, target_id)
    if source is None or target is None or not target.is_active or source.merged_into_id:
        raise MergeError("Майстра не знайдено")

    source_salons = set(
        await master_session.scalars(
            select(master_salons.c.salon_id).where(master_salons.c.master_id == source_id)
        )
    )
    target_salons = set(
        await master_session.scalars(
            select(master_salons.c.salon_id).where(master_salons.c.master_id == target_id)
        )
    )
    if not source_salons <= set(allowed_salons) or not target_salons & set(allowed_salons):
        raise MergeError("Майстра не знайдено")
    if both := source_salons & target_salons:
        # Два профиля в одном салоне — пересечение записей и смен решается вручную
        raise MergeError(
            f"Обидва профілі працюють в одному салоні ({len(both)}) — об'єднайте вручну"
        )

    result = MergeResult(salons=sorted(source_salons))
    for salon_id in result.salons:
        factory = await registry.get_sessionmaker(salon_id)
        async with factory() as session, session.begin():
            result.records += await _merge_shard(session, source_id, target_id, target.full_name)
            write_audit(
                session,
                entity="staff",
                entity_id=target_id,
                entity_name=target.full_name,
                action=AuditAction.UPDATED,
                author_id=author_id,
                author_name=author_name,
                details={"mergedFrom": [str(source_id), source.full_name]},
            )

    # Master DB: привязки, переопределения дороги, операции счетов, анкета и вход
    rows = await master_session.execute(
        select(master_salons.c.salon_id, master_salons.c.is_active).where(
            master_salons.c.master_id == source_id
        )
    )
    is_active: dict[uuid.UUID, bool] = {salon: active for salon, active in rows.all()}
    await master_session.execute(
        delete(master_salons).where(master_salons.c.master_id == source_id)
    )
    if is_active:
        await master_session.execute(
            master_salons.insert(),
            [
                {"master_id": target_id, "salon_id": salon_id, "is_active": active}
                for salon_id, active in is_active.items()
            ],
        )
    await master_session.execute(
        delete(MasterTravelOverride).where(MasterTravelOverride.master_id == source_id)
    )
    await master_session.execute(
        update(AccountTransaction)
        .where(AccountTransaction.staff_id == source_id)
        .values(staff_id=target_id)
    )

    for name in PERSON_FIELDS:
        if getattr(target, name) in (None, "") and getattr(source, name) not in (None, ""):
            setattr(target, name, getattr(source, name))
    moved = {
        name: getattr(source, name)
        for name in ("email", "password_hash", "telegram_user_id")
        if getattr(target, name) is None and getattr(source, name) is not None
    }
    # Уникальные поля: сначала освободить у source
    source.email = None
    source.telegram_user_id = None
    source.password_hash = None
    source.is_active = False
    source.deleted_at = datetime.now(UTC)
    source.merged_into_id = target_id
    await master_session.flush()
    for name, value in moved.items():
        setattr(target, name, value)
    await master_session.flush()
    return result
