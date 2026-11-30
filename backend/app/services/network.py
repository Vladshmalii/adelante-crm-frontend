"""Мастер в нескольких филиалах: занятость по сети и сетевой лок (docs/multi-branch-masters.md).

Филиал = салон = отдельная шард-БД, поэтому:

* занятость мастера в других филиалах читается из их шардов (по запросу на шард);
* лок, сериализующий записи одного мастера по всей сети, берётся в Master DB —
  advisory-локи действуют в пределах одной базы, шардовый лок другой шард не видит.

Правило: слот мастера в филиале A на [s; e) не пересекается с его записями в другом
филиале B, расширенными на дорогу: [start − t; end + t). t — переопределение мастера,
иначе настройка пары салонов, иначе DEFAULT_TRAVEL_MINUTES; t = 0, если у одной из
двух записей стоит travel_waived. В своём филиале записи стоят встык (дороги нет).
"""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from fastapi import Request
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.models.master import (
    DEFAULT_TRAVEL_MINUTES,
    Master,
    MasterTravelOverride,
    Salon,
    SalonStatus,
    SalonTravelTime,
    ServiceLink,
    master_salons,
    ordered_pair,
)
from app.models.shard import Record, RecordStatus
from app.services import salon_settings
from app.tenancy.registry import EngineRegistry, SalonNotFound, SalonSuspended
from app.timeutils import day_bounds

# Статусы, в которых запись занимает время мастера (как BUSY_STATUSES в records.py —
# дублируется, чтобы не тянуть цикл импортов records → network → records)
BUSY = (
    RecordStatus.SCHEDULED,
    RecordStatus.CONFIRMED,
    RecordStatus.ARRIVED,
    RecordStatus.COMPLETED,
)
logger = logging.getLogger(__name__)

# Ошибки чтения шарда другого филиала (недоступен, приостановлен, удалён)
BRANCH_ERRORS = (SQLAlchemyError, OSError, SalonNotFound, SalonSuspended)

# Дорога ограничена 240 мин (check в БД) — с таким запасом читаем соседние записи
MAX_TRAVEL = timedelta(minutes=240)


class BranchUnavailable(Exception):
    """Шард другого филиала мастера недоступен — занятость проверить нельзя."""

    def __init__(self, salon_id: uuid.UUID) -> None:
        super().__init__(str(salon_id))
        self.salon_id = salon_id


@dataclass(frozen=True)
class Branch:
    salon_id: uuid.UUID
    name: str
    slug: str


@dataclass(frozen=True)
class ForeignRecord:
    """Запись мастера в другом филиале и дорога между филиалами."""

    salon_id: uuid.UUID
    salon_name: str
    salon_label: str
    record_id: uuid.UUID
    master_id: uuid.UUID
    start_at: datetime
    end_at: datetime
    travel: timedelta
    travel_waived: bool

    def blocked(self, waived: bool = False) -> tuple[datetime, datetime]:
        """Интервал, закрытый для записи в своём филиале (с дорогой)."""
        travel = timedelta(0) if waived or self.travel_waived else self.travel
        return self.start_at - travel, self.end_at + travel

    def conflicts(self, start: datetime, end: datetime, waived: bool = False) -> bool:
        b_start, b_end = self.blocked(waived)
        return b_start < end and b_end > start


# --- Филиалы мастера и дорога ---------------------------------------------------


async def master_branches(
    master_session: AsyncSession, master_id: uuid.UUID, *, exclude: uuid.UUID | None = None
) -> list[Branch]:
    """Активные салоны, где мастер активно работает (кроме exclude)."""
    query = (
        select(Salon.id, Salon.name, Salon.slug)
        .join(master_salons, master_salons.c.salon_id == Salon.id)
        .join(Master, Master.id == master_salons.c.master_id)
        .where(
            master_salons.c.master_id == master_id,
            master_salons.c.is_active.is_(True),
            Master.is_active.is_(True),
            Salon.status == SalonStatus.ACTIVE,
        )
        .order_by(Salon.name)
    )
    if exclude is not None:
        query = query.where(Salon.id != exclude)
    return [Branch(salon_id=i, name=n, slug=s) for i, n, s in (await master_session.execute(query))]


async def travel_minutes(
    master_session: AsyncSession,
    master_id: uuid.UUID,
    salon_id: uuid.UUID,
    others: Iterable[uuid.UUID],
) -> dict[uuid.UUID, int]:
    """Минуты дороги от salon_id до каждого из others для мастера."""
    others = [o for o in others if o != salon_id]
    result = {other: DEFAULT_TRAVEL_MINUTES for other in others}
    if not others:
        return result
    pairs = {ordered_pair(salon_id, other): other for other in others}
    pair_filter = or_(
        *[(SalonTravelTime.salon_a_id == a) & (SalonTravelTime.salon_b_id == b) for a, b in pairs]
    )
    for a, b, minutes in await master_session.execute(
        select(
            SalonTravelTime.salon_a_id, SalonTravelTime.salon_b_id, SalonTravelTime.minutes
        ).where(pair_filter)
    ):
        result[pairs[(a, b)]] = minutes
    override_filter = or_(
        *[
            (MasterTravelOverride.salon_a_id == a) & (MasterTravelOverride.salon_b_id == b)
            for a, b in pairs
        ]
    )
    for a, b, minutes in await master_session.execute(
        select(
            MasterTravelOverride.salon_a_id,
            MasterTravelOverride.salon_b_id,
            MasterTravelOverride.minutes,
        ).where(MasterTravelOverride.master_id == master_id, override_filter)
    ):
        result[pairs[(a, b)]] = minutes
    return result


async def branch_label(session: AsyncSession, name: str) -> str:
    """Короткая подпись филиала («місто») из «Інформація про салон», иначе название."""
    info = await salon_settings.load_info(session)
    return info.short_label or name


# --- Записи мастера в других филиалах -------------------------------------------


@dataclass
class Network:
    """Контекст чтения сети: реестр шардов + Master DB + свой салон."""

    registry: EngineRegistry
    master_session: AsyncSession
    salon_id: uuid.UUID

    async def foreign_records(
        self,
        master_ids: Iterable[uuid.UUID],
        start: datetime,
        end: datetime,
        *,
        strict: bool = True,
    ) -> list[ForeignRecord]:
        """Записи мастеров в других филиалах, которые могут закрыть время в [start; end).

        strict — недоступный шард другого филиала: исключение BranchUnavailable
        (для проверки при сохранении); иначе филиал пропускается (журнал, слоты).
        """
        by_salon: dict[uuid.UUID, tuple[Branch, list[uuid.UUID]]] = {}
        for master_id in dict.fromkeys(master_ids):
            for branch in await master_branches(
                self.master_session, master_id, exclude=self.salon_id
            ):
                by_salon.setdefault(branch.salon_id, (branch, []))[1].append(master_id)
        if not by_salon:
            return []
        travel: dict[tuple[uuid.UUID, uuid.UUID], int] = {}
        for master_id in dict.fromkeys(m for _, ms in by_salon.values() for m in ms):
            minutes = await travel_minutes(
                self.master_session, master_id, self.salon_id, by_salon.keys()
            )
            for other, value in minutes.items():
                travel[(master_id, other)] = value

        async def read(branch: Branch, ids: list[uuid.UUID]) -> list[ForeignRecord]:
            try:
                factory = await self.registry.get_sessionmaker(branch.salon_id)
                async with factory() as session:
                    label = await branch_label(session, branch.name)
                    rows = await session.execute(
                        select(
                            Record.id,
                            Record.master_id,
                            Record.start_at,
                            Record.end_at,
                            Record.travel_waived,
                        ).where(
                            Record.master_id.in_(ids),
                            Record.status.in_(BUSY),
                            Record.start_at < end + MAX_TRAVEL,
                            Record.end_at > start - MAX_TRAVEL,
                        )
                    )
                    found = rows.all()
            except BRANCH_ERRORS as exc:
                if strict:
                    raise BranchUnavailable(branch.salon_id) from exc
                logger.warning("Філія %s недоступна", branch.salon_id, exc_info=True)
                return []
            return [
                ForeignRecord(
                    salon_id=branch.salon_id,
                    salon_name=branch.name,
                    salon_label=label,
                    record_id=record_id,
                    master_id=master_id,
                    start_at=r_start,
                    end_at=r_end,
                    travel=timedelta(minutes=travel[(master_id, branch.salon_id)]),
                    travel_waived=waived,
                )
                for record_id, master_id, r_start, r_end, waived in found
            ]

        chunks = await asyncio.gather(*(read(b, ids) for b, ids in by_salon.values()))
        records = [r for chunk in chunks for r in chunk]
        records.sort(key=lambda r: (r.start_at, r.salon_name))
        return records

    async def busy_for_days(
        self, master_id: uuid.UUID, first_day: date, last_day: date
    ) -> list[tuple[datetime, datetime]]:
        """Закрытые другими филиалами интервалы мастера на период (для слотов)."""
        start, _ = day_bounds(first_day)
        _, end = day_bounds(last_day)
        records = await self.foreign_records([master_id], start, end, strict=False)
        return [r.blocked() for r in records]

    async def conflicts(
        self,
        master_id: uuid.UUID,
        start: datetime,
        end: datetime,
        *,
        waived: bool = False,
    ) -> list[ForeignRecord]:
        """Записи в других филиалах, с которыми [start; end) пересекается с учётом дороги."""
        records = await self.foreign_records([master_id], start, end, strict=True)
        return [r for r in records if r.conflicts(start, end, waived)]


def network_from_request(
    request: Request, master_session: AsyncSession, salon_id: uuid.UUID
) -> Network:
    return Network(
        registry=request.app.state.engine_registry,
        master_session=master_session,
        salon_id=salon_id,
    )


# --- Сетевой лок по мастеру -------------------------------------------------------


def lock_key(master_id: uuid.UUID) -> int:
    """Signed int64 для pg_advisory_xact_lock — тот же, что у шардового лока."""
    digest = hashlib.sha256(master_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class NetworkLock:
    """Advisory-лок мастеров в Master DB на время запроса.

    Соединение открывается лениво — только когда запросу понадобился лок. Лок держится
    до закрытия (после коммита шард-сессии: зависимость шард-сессии зависит от этой,
    поэтому FastAPI закрывает её позже). Мастера блокируются одним вызовом в порядке
    ключей — без взаимных блокировок между запросами.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._conn: AsyncConnection | None = None
        self._keys: set[int] = set()

    async def lock(self, *master_ids: uuid.UUID | None) -> None:
        keys = sorted({lock_key(m) for m in master_ids if m is not None} - self._keys)
        if not keys:
            return
        if self._conn is None:
            self._conn = await self._engine.connect()
            await self._conn.begin()
        for key in keys:
            await self._conn.execute(select(func.pg_advisory_xact_lock(key)))
        self._keys.update(keys)

    async def release(self) -> None:
        if self._conn is not None:
            try:
                await self._conn.rollback()
            finally:
                await self._conn.close()
                self._conn = None
                self._keys.clear()


async def get_network_lock(request: Request) -> AsyncIterator[NetworkLock]:
    guard = NetworkLock(request.app.state.master_engine)
    try:
        yield guard
    finally:
        await guard.release()


# --- Связки услуг -------------------------------------------------------------------------


async def linked_services(master_session: AsyncSession, service_id: uuid.UUID) -> list[ServiceLink]:
    """Услуги других филиалов из группы service_id (без неё самой)."""
    group_id = await master_session.scalar(
        select(ServiceLink.group_id).where(ServiceLink.service_id == service_id)
    )
    if group_id is None:
        return []
    return list(
        await master_session.scalars(
            select(ServiceLink).where(
                ServiceLink.group_id == group_id, ServiceLink.service_id != service_id
            )
        )
    )


async def set_service_links(
    master_session: AsyncSession,
    *,
    salon_id: uuid.UUID,
    service_id: uuid.UUID,
    links: list[tuple[uuid.UUID, uuid.UUID]],
) -> None:
    """Группа услуги = она сама + links.

    Услуги из links уходят из прежних групп; бывшие участники группы, которых нет
    в links, отвязываются.
    """
    current = await master_session.scalar(
        select(ServiceLink.group_id).where(ServiceLink.service_id == service_id)
    )
    if current is not None:
        await master_session.execute(delete(ServiceLink).where(ServiceLink.group_id == current))
    linked_ids = [other_service for _, other_service in links]
    if linked_ids:
        await master_session.execute(
            delete(ServiceLink).where(ServiceLink.service_id.in_(linked_ids))
        )
    await master_session.flush()
    if not links:
        return
    group_id = uuid.uuid4()
    master_session.add(ServiceLink(service_id=service_id, salon_id=salon_id, group_id=group_id))
    for other_salon, other_service in links:
        master_session.add(
            ServiceLink(service_id=other_service, salon_id=other_salon, group_id=group_id)
        )
    await master_session.flush()
