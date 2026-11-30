"""Сеть филиалов (docs/multi-branch-masters.md): дорога между салонами, мастера в
нескольких салонах, блоки занятости других филиалов в журнале.

Права: настройки дороги, переопределения мастера и склейка — суперюзер; добавить
мастера другого филиала в свой салон — администратор (как создание сотрудника);
блоки и «мастер по всем филиалам» — все, у кого есть доступ к салону.
"""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.deps import CurrentAuthor
from app.api.errors import ApiError
from app.api.schemas import ApiModel, Envelope
from app.api.security import AdminUser, CurrentUser, SuperUser, forbidden, require_salon_access
from app.models.master import (
    DEFAULT_TRAVEL_MINUTES,
    Master,
    MasterTravelOverride,
    Salon,
    SalonStatus,
    SalonTravelTime,
    master_salons,
    ordered_pair,
)
from app.models.shard import AuditAction, StaffProfile, StaffStatus
from app.services.audit import write_audit
from app.services.network import branch_label, master_branches
from app.services.shifts import today_local
from app.tenancy.deps import MasterSession, SalonId, TenantSession

router = APIRouter(
    prefix="/network", tags=["network"], dependencies=[Depends(require_salon_access)]
)

MinutesField = Field(ge=0, le=240)


async def _salons(
    master_session: AsyncSession, ids: list[uuid.UUID], *, exclude: uuid.UUID | None = None
) -> list[Salon]:
    query = (
        select(Salon)
        .where(Salon.id.in_(ids), Salon.status == SalonStatus.ACTIVE)
        .order_by(Salon.name)
    )
    if exclude is not None:
        query = query.where(Salon.id != exclude)
    return list(await master_session.scalars(query))


# --- Филиалы ----------------------------------------------------------------------


class BranchOut(ApiModel):
    id: uuid.UUID
    name: str
    slug: str
    # Короткая подпись («місто») из «Інформація про салон»; пусто — название
    label: str


@router.get("/branches", response_model=Envelope[list[BranchOut]])
async def list_branches(
    request: Request, user: CurrentUser, master_session: MasterSession
) -> Envelope[list[BranchOut]]:
    """Салоны, доступные пользователю (для переключения и подписей)."""
    registry = request.app.state.engine_registry
    result = []
    for salon in await _salons(master_session, user.salon_ids):
        factory = await registry.get_sessionmaker(salon.id)
        async with factory() as session:
            label = await branch_label(session, salon.name)
        result.append(BranchOut(id=salon.id, name=salon.name, slug=salon.slug, label=label))
    return Envelope(data=result)


# --- Время на дорогу -----------------------------------------------------------------


class TravelTimeOut(ApiModel):
    salon_id: uuid.UUID
    salon_name: str
    minutes: int
    # true — настройки для пары нет, действует значение по умолчанию
    is_default: bool


class TravelTimeIn(ApiModel):
    salon_id: uuid.UUID
    # null — сбросить к значению по умолчанию
    minutes: int | None = MinutesField


class TravelTimesIn(ApiModel):
    items: list[TravelTimeIn]


async def _travel_out(
    master_session: AsyncSession, salon_id: uuid.UUID, user_salons: list[uuid.UUID]
) -> list[TravelTimeOut]:
    others = await _salons(master_session, user_salons, exclude=salon_id)
    stored = {
        (row.salon_a_id, row.salon_b_id): row.minutes
        for row in await master_session.scalars(select(SalonTravelTime))
    }
    result = []
    for other in others:
        minutes = stored.get(ordered_pair(salon_id, other.id))
        result.append(
            TravelTimeOut(
                salon_id=other.id,
                salon_name=other.name,
                minutes=DEFAULT_TRAVEL_MINUTES if minutes is None else minutes,
                is_default=minutes is None,
            )
        )
    return result


@router.get("/travel-times", response_model=Envelope[list[TravelTimeOut]])
async def get_travel_times(
    user: AdminUser, salon_id: SalonId, master_session: MasterSession
) -> Envelope[list[TravelTimeOut]]:
    """Дорога от текущего салона до остальных доступных салонов."""
    return Envelope(data=await _travel_out(master_session, salon_id, user.salon_ids))


@router.put("/travel-times", response_model=Envelope[list[TravelTimeOut]])
async def put_travel_times(
    body: TravelTimesIn,
    user: SuperUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[list[TravelTimeOut]]:
    allowed = {s.id for s in await _salons(master_session, user.salon_ids, exclude=salon_id)}
    changes: dict[str, list] = {}
    for item in body.items:
        if item.salon_id not in allowed:
            raise HTTPException(422, "Салон недоступний")
        a, b = ordered_pair(salon_id, item.salon_id)
        row = await master_session.get(SalonTravelTime, (a, b))
        old = row.minutes if row else None
        if item.minutes is None:
            if row is not None:
                await master_session.delete(row)
        elif row is None:
            master_session.add(SalonTravelTime(salon_a_id=a, salon_b_id=b, minutes=item.minutes))
        else:
            row.minutes = item.minutes
        if old != item.minutes:
            changes[str(item.salon_id)] = [old, item.minutes]
    await master_session.flush()
    if changes:
        write_audit(
            tenant_session,
            entity="settings",
            entity_id="travel_times",
            entity_name="Час на дорогу між філіями",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(data=await _travel_out(master_session, salon_id, user.salon_ids))


class MasterTravelOut(ApiModel):
    salon_id: uuid.UUID
    salon_name: str
    # Своё время мастера; null — действует настройка пары салонов
    minutes: int | None
    salon_minutes: int


class MasterTravelIn(ApiModel):
    items: list[TravelTimeIn]


async def _master_in_salon(
    master_session: AsyncSession, master_id: uuid.UUID, salon_id: uuid.UUID
) -> Master:
    master = await master_session.scalar(
        select(Master)
        .join(master_salons, master_salons.c.master_id == Master.id)
        .where(Master.id == master_id, master_salons.c.salon_id == salon_id)
    )
    if master is None:
        raise HTTPException(404, "Майстра не знайдено в цьому салоні")
    return master


async def _master_travel_out(
    master_session: AsyncSession, master_id: uuid.UUID, salon_id: uuid.UUID
) -> list[MasterTravelOut]:
    branches = await master_branches(master_session, master_id, exclude=salon_id)
    stored = {
        (row.salon_a_id, row.salon_b_id): row.minutes
        for row in await master_session.scalars(
            select(MasterTravelOverride).where(MasterTravelOverride.master_id == master_id)
        )
    }
    pairs = {
        (row.salon_a_id, row.salon_b_id): row.minutes
        for row in await master_session.scalars(select(SalonTravelTime))
    }
    return [
        MasterTravelOut(
            salon_id=b.salon_id,
            salon_name=b.name,
            minutes=stored.get(ordered_pair(salon_id, b.salon_id)),
            salon_minutes=pairs.get(ordered_pair(salon_id, b.salon_id), DEFAULT_TRAVEL_MINUTES),
        )
        for b in branches
    ]


@router.get("/masters/{master_id}/travel", response_model=Envelope[list[MasterTravelOut]])
async def get_master_travel(
    master_id: uuid.UUID, _user: AdminUser, salon_id: SalonId, master_session: MasterSession
) -> Envelope[list[MasterTravelOut]]:
    """Дорога мастера от текущего салона до других его филиалов."""
    await _master_in_salon(master_session, master_id, salon_id)
    return Envelope(data=await _master_travel_out(master_session, master_id, salon_id))


@router.put("/masters/{master_id}/travel", response_model=Envelope[list[MasterTravelOut]])
async def put_master_travel(
    master_id: uuid.UUID,
    body: MasterTravelIn,
    _user: SuperUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[list[MasterTravelOut]]:
    master = await _master_in_salon(master_session, master_id, salon_id)
    allowed = {b.salon_id for b in await master_branches(master_session, master_id)}
    changes: dict[str, list] = {}
    for item in body.items:
        if item.salon_id not in allowed or item.salon_id == salon_id:
            raise HTTPException(422, "Майстер не працює в цьому салоні")
        a, b = ordered_pair(salon_id, item.salon_id)
        row = await master_session.get(MasterTravelOverride, (master_id, a, b))
        old = row.minutes if row else None
        if item.minutes is None:
            if row is not None:
                await master_session.delete(row)
        elif row is None:
            master_session.add(
                MasterTravelOverride(
                    master_id=master_id, salon_a_id=a, salon_b_id=b, minutes=item.minutes
                )
            )
        else:
            row.minutes = item.minutes
        if old != item.minutes:
            changes[f"travel:{item.salon_id}"] = [old, item.minutes]
    await master_session.flush()
    if changes:
        write_audit(
            tenant_session,
            entity="staff",
            entity_id=master_id,
            entity_name=master.full_name,
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(data=await _master_travel_out(master_session, master_id, salon_id))


# --- Мастер другого филиала в своём салоне ----------------------------------------------


class CandidateOut(ApiModel):
    id: uuid.UUID
    name: str
    phone: str | None
    # Филиалы, где мастер уже работает
    salons: list[str]


@router.get("/masters/candidates", response_model=Envelope[list[CandidateOut]])
async def master_candidates(
    user: AdminUser,
    salon_id: SalonId,
    master_session: MasterSession,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> Envelope[list[CandidateOut]]:
    """Мастера других доступных салонов, которых ещё нет в текущем."""
    here = select(master_salons.c.master_id).where(master_salons.c.salon_id == salon_id)
    others = [s.id for s in await _salons(master_session, user.salon_ids, exclude=salon_id)]
    query = (
        select(Master, Salon.name)
        .join(master_salons, master_salons.c.master_id == Master.id)
        .join(Salon, Salon.id == master_salons.c.salon_id)
        .where(
            Master.is_active.is_(True),
            master_salons.c.is_active.is_(True),
            master_salons.c.salon_id.in_(others),
            Master.id.not_in(here),
        )
        .order_by(Master.first_name, Master.last_name)
    )
    found: dict[uuid.UUID, CandidateOut] = {}
    for master, salon_name in (await master_session.execute(query)).all():
        if q and q.lower() not in f"{master.full_name} {master.phone or ''}".lower():
            continue
        item = found.setdefault(
            master.id,
            CandidateOut(id=master.id, name=master.full_name, phone=master.phone, salons=[]),
        )
        item.salons.append(salon_name)
    return Envelope(data=list(found.values()))


class AttachIn(ApiModel):
    position: str | None = Field(default=None, max_length=128)
    # Только суперюзер; не задан — как в другом филиале мастера
    commission_percent: Decimal | None = Field(default=None, ge=0, le=100)
    color: str | None = Field(default=None, max_length=16)


class AttachOut(ApiModel):
    id: uuid.UUID
    name: str


@router.post("/masters/{master_id}/attach", response_model=Envelope[AttachOut], status_code=201)
async def attach_master(
    master_id: uuid.UUID,
    body: AttachIn,
    request: Request,
    user: AdminUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[AttachOut]:
    """Мастер другого филиала начинает работать и в текущем салоне."""
    if body.commission_percent is not None and not user.is_superuser:
        raise forbidden("Зарплату й комісію змінює лише суперюзер")
    master = await master_session.get(Master, master_id)
    if master is None or not master.is_active:
        raise HTTPException(404, "Майстра не знайдено")
    branches = await master_branches(master_session, master_id)
    if not any(b.salon_id in user.salon_ids for b in branches):
        raise HTTPException(404, "Майстра не знайдено")
    exists = await master_session.scalar(
        select(master_salons.c.is_active).where(
            master_salons.c.master_id == master_id, master_salons.c.salon_id == salon_id
        )
    )
    if exists is not None:
        raise ApiError(409, "Майстер уже є в цьому салоні", code="already_attached")

    # Условия работы — как в первом доступном филиале мастера
    source: StaffProfile | None = None
    registry = request.app.state.engine_registry
    for branch in branches:
        factory = await registry.get_sessionmaker(branch.salon_id)
        async with factory() as session:
            source = await session.get(StaffProfile, master_id)
        if source is not None:
            break

    await master_session.execute(
        insert(master_salons).values(master_id=master_id, salon_id=salon_id)
    )
    # Профиль мог остаться от прошлой склейки/импорта — перезаписываем условия
    await tenant_session.execute(delete(StaffProfile).where(StaffProfile.master_id == master_id))
    tenant_session.add(
        StaffProfile(
            master_id=master_id,
            position=body.position or (source.position if source else None),
            specializations=list(source.specializations or []) if source else [],
            status=StaffStatus.ACTIVE,
            commission_percent=body.commission_percent
            if body.commission_percent is not None
            else (source.commission_percent if source else None),
            hire_date=today_local(),
            color=body.color or (source.color if source else None),
        )
    )
    write_audit(
        tenant_session,
        entity="staff",
        entity_id=master_id,
        entity_name=master.full_name,
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
        details={"attachedFrom": [None, [b.name for b in branches]]},
    )
    return Envelope(data=AttachOut(id=master.id, name=master.full_name))
