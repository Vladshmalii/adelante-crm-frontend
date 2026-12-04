"""Booking API — публичный сайт записи. Без аутентификации.

Салон определяется slug'ом в path (клиент не управляет заголовками).

Флоу сайта: услуга (GET /services) → мастер (GET /masters?service_id=, можно
«будь-який майстер») → день (GET /availability) → время (GET /slots) →
запись (POST /records). В записи с сайта одна услуга.

Идемпотентность создания записи — заголовок Idempotency-Key + Redis SETNX:
повтор с тем же ключом возвращает ту же запись, а не дубль/лишний 409.
Антиспам — лимит записей в час на IP и на телефон.
"""

import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.master import Master, Salon, SalonStatus, master_salons
from app.models.shard import (
    Record,
    RecordSource,
    RecordStatus,
    Review,
    Service,
    ServiceStatus,
    StaffProfile,
    StaffStatus,
    service_masters,
)
from app.notifications.outbox import REVIEW_CREATED, add_outbox_event
from app.services import records as records_service
from app.services import salon_settings
from app.services import slots as slots_service
from app.services.network import (
    BRANCH_ERRORS,
    Network,
    linked_services,
    master_branches,
    network_from_request,
)
from app.services.text import uk_sort_key
from app.tenancy.deps import MasterSession, NetworkLockDep, SalonIdBySlug, TenantSessionBySlug
from app.timeutils import SALON_TZ_NAME, LocalDatetime, now_local, to_local

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/booking/{salon_slug}", tags=["booking"])

IDEMPOTENCY_TTL = 600
RATE_WINDOW = 3600
# Сколько дней вперёд открыта запись
BOOKING_HORIZON_DAYS = 30


# --- Салон и каталог ----------------------------------------------------------


class SalonDayOut(BaseModel):
    is_work_day: bool
    start: time | None
    end: time | None


class SalonOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str
    # «місто» / «район» — короткая подпись филиала
    short_label: str | None = None
    city: str | None = None
    address: str | None = None
    phone: str | None = None
    email: str | None = None
    website: str | None = None
    instagram: str | None = None
    facebook: str | None = None
    description: str | None = None
    # Графік роботи салону по дням недели (monday…sunday); null — не заполнен
    schedule: dict[str, SalonDayOut] | None = None


@router.get("/salon", response_model=SalonOut)
async def get_salon(
    salon_id: SalonIdBySlug, master_session: MasterSession, tenant_session: TenantSessionBySlug
) -> SalonOut:
    """Карточка салона для сайта записи: контакты и график (без юридического названия)."""
    salon = await master_session.get(Salon, salon_id)
    if salon is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Салон не знайдено")
    info = await salon_settings.load_info(tenant_session)
    week = await salon_settings.load_schedule(tenant_session)
    return SalonOut(
        id=salon.id,
        name=salon.name,
        slug=salon.slug,
        timezone=SALON_TZ_NAME,
        **info.model_dump(exclude={"legal_name", "opened_on"}),
        schedule=(
            {
                day: SalonDayOut(is_work_day=d.is_work_day, start=d.start, end=d.end)
                for day, d in week.items()
            }
            if week is not None
            else None
        ),
    )


class ServiceOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    category_id: uuid.UUID
    category_name: str
    color: str | None
    price: Decimal
    duration_minutes: int
    # Фото услуги (/uploads/... на домене API); первое — обложка
    photo_urls: list[str] = []


@router.get("/services", response_model=list[ServiceOut])
async def list_services(tenant_session: TenantSessionBySlug) -> list[ServiceOut]:
    """Активные услуги, которые выполняет хотя бы один мастер.

    Порядок: по названию категории (украинский алфавит, «Інше» — последней),
    внутри — по названию услуги.
    """
    services = await tenant_session.scalars(
        select(Service).where(
            Service.status == ServiceStatus.ACTIVE,
            Service.id.in_(select(service_masters.c.service_id)),
        )
    )
    ordered = sorted(
        services,
        key=lambda s: (
            s.category.is_system,
            uk_sort_key(s.category.name),
            uk_sort_key(s.name),
        ),
    )
    return [
        ServiceOut(
            id=s.id,
            name=s.name,
            description=s.description,
            category_id=s.category_id,
            category_name=s.category.name,
            color=s.color,
            price=s.price,
            duration_minutes=s.duration_minutes,
            photo_urls=s.photo_urls or [],
        )
        for s in ordered
    ]


async def _get_service(tenant_session: AsyncSession, service_id: uuid.UUID) -> Service:
    service = await tenant_session.get(Service, service_id)
    if service is None or service.status != ServiceStatus.ACTIVE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Послугу не знайдено")
    return service


async def _capable_masters(
    master_session: AsyncSession,
    tenant_session: AsyncSession,
    salon_id: uuid.UUID,
    service_id: uuid.UUID,
) -> list[Master]:
    """Мастера салона, которые выполняют услугу и сейчас работают (не уволены)."""
    linked: set[uuid.UUID] = set(
        await tenant_session.scalars(
            select(service_masters.c.master_id).where(service_masters.c.service_id == service_id)
        )
    )
    if not linked:
        return []
    fired = set(
        await tenant_session.scalars(
            select(StaffProfile.master_id).where(
                StaffProfile.master_id.in_(linked), StaffProfile.status == StaffStatus.FIRED
            )
        )
    )
    masters = await master_session.scalars(
        select(Master)
        .join(master_salons, master_salons.c.master_id == Master.id)
        .where(
            Master.id.in_(linked - fired),
            Master.is_active.is_(True),
            master_salons.c.salon_id == salon_id,
            master_salons.c.is_active.is_(True),
        )
        .order_by(Master.first_name, Master.last_name)
    )
    return list(masters)


class MasterOut(BaseModel):
    id: uuid.UUID
    name: str
    avatar_url: str | None
    specializations: list[str]


@router.get("/masters", response_model=list[MasterOut])
async def list_masters(
    salon_id: SalonIdBySlug,
    master_session: MasterSession,
    tenant_session: TenantSessionBySlug,
    service_id: uuid.UUID,
) -> list[MasterOut]:
    await _get_service(tenant_session, service_id)
    masters = await _capable_masters(master_session, tenant_session, salon_id, service_id)
    profiles = {
        p.master_id: p
        for p in await tenant_session.scalars(
            select(StaffProfile).where(StaffProfile.master_id.in_([m.id for m in masters]))
        )
    }
    return [
        MasterOut(
            id=m.id,
            name=m.full_name,
            avatar_url=m.avatar_url,
            specializations=(profiles[m.id].specializations or []) if m.id in profiles else [],
        )
        for m in masters
    ]


async def _masters_for(
    master_session: AsyncSession,
    tenant_session: AsyncSession,
    salon_id: uuid.UUID,
    service_id: uuid.UUID,
    master_id: uuid.UUID | None,
) -> list[Master]:
    """Выбранный мастер или все подходящие («будь-який майстер»)."""
    masters = await _capable_masters(master_session, tenant_session, salon_id, service_id)
    if master_id is None:
        return masters
    chosen = [m for m in masters if m.id == master_id]
    if not chosen:
        raise HTTPException(422, "Майстер не виконує цю послугу")
    return chosen


def _booking_window() -> tuple[date, date]:
    today = now_local().date()
    return today, today + timedelta(days=BOOKING_HORIZON_DAYS)


# --- Свободное время ----------------------------------------------------------


class SlotOut(BaseModel):
    start_at: datetime
    label: str
    # Мастера, свободные в это время (для «будь-який майстер» — несколько)
    master_ids: list[uuid.UUID]


@router.get("/slots", response_model=list[SlotOut])
async def list_slots(
    request: Request,
    salon_id: SalonIdBySlug,
    master_session: MasterSession,
    tenant_session: TenantSessionBySlug,
    service_id: uuid.UUID,
    day: Annotated[date, Query(alias="date")],
    master_id: uuid.UUID | None = None,
) -> list[SlotOut]:
    service = await _get_service(tenant_session, service_id)
    first, last = _booking_window()
    if not first <= day <= last:
        return []
    masters = await _masters_for(master_session, tenant_session, salon_id, service_id, master_id)
    network = network_from_request(request, master_session, salon_id)

    by_time: dict[datetime, SlotOut] = {}
    for master in masters:
        for slot in await slots_service.free_slots(
            tenant_session,
            master_id=master.id,
            day=day,
            duration=timedelta(minutes=service.duration_minutes),
            not_before=datetime.now(UTC),
            network=network,
        ):
            item = by_time.setdefault(
                slot.start_at, SlotOut(start_at=slot.start_at, label=slot.label, master_ids=[])
            )
            item.master_ids.append(master.id)
    return [by_time[t] for t in sorted(by_time)]


class AvailabilityOut(BaseModel):
    # Дни (киевские даты), где есть хотя бы один свободный слот
    dates: list[date]


@router.get("/availability", response_model=AvailabilityOut)
async def availability(
    request: Request,
    salon_id: SalonIdBySlug,
    master_session: MasterSession,
    tenant_session: TenantSessionBySlug,
    service_id: uuid.UUID,
    month: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$", description="YYYY-MM")],
    master_id: uuid.UUID | None = None,
) -> AvailabilityOut:
    service = await _get_service(tenant_session, service_id)
    year, mon = map(int, month.split("-"))
    if not 1 <= mon <= 12:
        raise HTTPException(422, "Невірний місяць")
    month_start = date(year, mon, 1)
    month_end = (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    window_first, window_last = _booking_window()
    first, last = max(month_start, window_first), min(month_end, window_last)
    if first > last:
        return AvailabilityOut(dates=[])

    masters = await _masters_for(master_session, tenant_session, salon_id, service_id, master_id)
    network = network_from_request(request, master_session, salon_id)
    days: set[date] = set()
    for master in masters:
        days |= await slots_service.free_days(
            tenant_session,
            master_id=master.id,
            first_day=first,
            last_day=last,
            duration=timedelta(minutes=service.duration_minutes),
            not_before=datetime.now(UTC),
            network=network,
        )
    return AvailabilityOut(dates=sorted(days))


# --- Создание записи ----------------------------------------------------------


class BookingCreate(BaseModel):
    # Не указан — «будь-який майстер»: первый свободный из подходящих
    master_id: uuid.UUID | None = None
    service_id: uuid.UUID
    start_at: LocalDatetime
    client_name: str = Field(min_length=1, max_length=255)
    client_phone: str = Field(min_length=5, max_length=32)
    comment: str | None = Field(default=None, max_length=2000)


class BookingOut(BaseModel):
    record_id: uuid.UUID
    start_at: datetime
    end_at: datetime
    master_id: uuid.UUID
    master_name: str
    service_name: str
    price: Decimal


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def _check_rate_limit(request: Request, salon_id: uuid.UUID, phone: str) -> None:
    settings = get_settings()
    redis = request.app.state.redis
    limits = {
        f"rl:booking:{salon_id}:ip:{_client_ip(request)}": settings.booking_rate_limit_per_ip,
        f"rl:booking:{salon_id}:phone:{phone}": settings.booking_rate_limit_per_phone,
    }
    try:
        for key, limit in limits.items():
            count = await redis.incr(key)
            if count == 1:
                await redis.expire(key, RATE_WINDOW)
            if count > limit:
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS, "Забагато записів, спробуйте пізніше"
                )
    except RedisError:
        # Redis недоступен — лучше пропустить запись, чем отказать клиенту
        return


@router.post("/records", response_model=BookingOut, status_code=status.HTTP_201_CREATED)
async def create_booking(
    salon_slug: str,
    body: BookingCreate,
    salon_id: SalonIdBySlug,
    network_lock: NetworkLockDep,
    tenant_session: TenantSessionBySlug,
    request: Request,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> BookingOut:
    redis = request.app.state.redis
    idem_redis_key = f"idem:{salon_id}:{idempotency_key}" if idempotency_key else None

    # Повторный сабмит с тем же ключом → отдать первый результат
    if idem_redis_key:
        with contextlib.suppress(RedisError):
            cached = await redis.get(idem_redis_key)
            if cached:
                return BookingOut.model_validate_json(cached)

    _, last_day = _booking_window()
    if body.start_at <= datetime.now(UTC) or to_local(body.start_at).date() > last_day:
        raise HTTPException(422, "Оберіть час у межах доступного періоду")
    await _check_rate_limit(request, salon_id, body.client_phone)
    service = await _get_service(tenant_session, body.service_id)
    duration = timedelta(minutes=service.duration_minutes)

    # Master-сессия открывается вручную: клиент создаётся (и коммитится) в
    # Master DB до записи в шард
    master_sessionmaker = request.app.state.master_sessionmaker
    async with master_sessionmaker() as master_session:
        try:
            candidates = await _masters_for(
                master_session, tenant_session, salon_id, body.service_id, body.master_id
            )
            candidates = [
                m
                for m in candidates
                if await slots_service.fits_schedule(
                    tenant_session,
                    master_id=m.id,
                    start_at=body.start_at,
                    end_at=body.start_at + duration,
                )
            ]
            if not candidates:
                raise HTTPException(status.HTTP_409_CONFLICT, "Цей час недоступний")

            client = await records_service.get_or_create_client(
                master_session, name=body.client_name, phone=body.client_phone
            )
            if client.no_online_booking:
                raise records_service.ClientInactive(str(client.id))

            record: Record | None = None
            for master in candidates:
                try:
                    record = await records_service.create_record(
                        master_session=master_session,
                        tenant_session=tenant_session,
                        salon_id=salon_id,
                        data=records_service.NewRecord(
                            master_id=master.id,
                            service_ids=[service.id],
                            client_id=client.id,
                            start_at=body.start_at,
                            comment=body.comment,
                        ),
                        source=RecordSource.BOOKING,
                        check_slot=True,
                        network=network_from_request(request, master_session, salon_id),
                        network_lock=network_lock,
                    )
                    break
                except records_service.SlotTaken:
                    continue
            if record is None:
                raise HTTPException(status.HTTP_409_CONFLICT, "Цей час уже зайнятий")
            await master_session.commit()
        except HTTPException:
            await master_session.rollback()
            raise
        except records_service.MasterUnavailable:
            await master_session.rollback()
            raise HTTPException(422, "Майстер недоступний")
        except records_service.ServiceUnavailable:
            await master_session.rollback()
            raise HTTPException(422, "Послуга недоступна")
        except records_service.ClientInactive:
            await master_session.rollback()
            raise HTTPException(422, "Онлайн-запис для цього клієнта недоступний")
        except records_service.CrossBranchUnavailable:
            # Не проверить занятость мастера в другом филиале — лучше не записать
            await master_session.rollback()
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Запис тимчасово недоступний, спробуйте пізніше",
            )
        except Exception:
            await master_session.rollback()
            raise

    assert record.master_id is not None and record.master_name is not None
    result = BookingOut(
        record_id=record.id,
        start_at=record.start_at,
        end_at=record.end_at,
        master_id=record.master_id,
        master_name=record.master_name,
        service_name=service.name,
        price=record.total_amount,
    )
    if idem_redis_key:
        with contextlib.suppress(RedisError):
            await redis.set(idem_redis_key, result.model_dump_json(), nx=True, ex=IDEMPOTENCY_TTL)
    return result


# --- Отзывы -------------------------------------------------------------------


class ReviewContextOut(BaseModel):
    """Что показать на форме отзыва: к кому и когда был визит."""

    salon_name: str
    master_name: str
    services: list[str]
    visit_at: datetime


@router.get("/reviews/{token}", response_model=ReviewContextOut)
async def review_context(
    token: uuid.UUID,
    salon_id: SalonIdBySlug,
    master_session: MasterSession,
    tenant_session: TenantSessionBySlug,
) -> ReviewContextOut:
    """Данные визита по токену из ссылки; использованный или чужой токен — 404."""
    record = await tenant_session.scalar(select(Record).where(Record.review_token == token))
    if record is None or record.status != RecordStatus.COMPLETED or record.master_name is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Посилання недійсне")
    salon = await master_session.get(Salon, salon_id)
    return ReviewContextOut(
        salon_name=salon.name if salon else "",
        master_name=record.master_name,
        services=[s.name for s in record.services],
        visit_at=record.start_at,
    )


class ReviewCreate(BaseModel):
    token: uuid.UUID
    rating: int = Field(ge=1, le=5)
    text: str | None = Field(default=None, max_length=4000)


class ReviewCreatedOut(BaseModel):
    review_id: uuid.UUID


@router.post("/reviews", response_model=ReviewCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_review(
    salon_slug: str,
    body: ReviewCreate,
    salon_id: SalonIdBySlug,
    tenant_session: TenantSessionBySlug,
) -> ReviewCreatedOut:
    """Отзыв по одноразовому review_token из уведомления о завершённом визите."""
    record = await tenant_session.scalar(select(Record).where(Record.review_token == body.token))
    if (
        record is None
        or record.status != RecordStatus.COMPLETED
        or record.master_id is None
        or record.master_name is None
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Посилання недійсне")

    review = Review(
        record_id=record.id,
        client_id=record.client_id,
        master_id=record.master_id,
        client_name=record.client_name,
        master_name=record.master_name,
        rating=body.rating,
        text=body.text,
    )
    tenant_session.add(review)
    record.review_token = None  # токен одноразовый
    await tenant_session.flush()

    add_outbox_event(
        tenant_session,
        event_type=REVIEW_CREATED,
        salon_id=salon_id,
        payload={
            "review_id": str(review.id),
            "record_id": str(record.id),
            "rating": body.rating,
            "client_name": record.client_name,
            "master_id": str(record.master_id),
            "master_name": record.master_name,
        },
    )
    return ReviewCreatedOut(review_id=review.id)


# --- Мастер в нескольких филиалах -----------------------------------------------------
# Клиент выбрал филиал, услугу и мастера. Если мастер работает и в другом филиале,
# где есть связанная услуга (service_links), — показать свободное время и там
# (docs/multi-branch-masters.md). Запись — обычный POST /records выбранного филиала.


class NetworkSalonOut(BaseModel):
    slug: str
    name: str
    short_label: str | None
    address: str | None


class NetworkSlotsOut(BaseModel):
    salon: NetworkSalonOut
    # Текущий филиал (из адреса страницы)
    current: bool
    # Услуга и цена того филиала
    service_id: uuid.UUID
    service_name: str
    price: Decimal
    duration_minutes: int
    slots: list[SlotOut]


class NetworkAvailabilityOut(BaseModel):
    salon_slug: str
    current: bool
    dates: list[date]


@dataclass
class _Option:
    salon_id: uuid.UUID
    salon: NetworkSalonOut
    current: bool
    service: Service


async def _network_options(
    request: Request,
    master_session: AsyncSession,
    tenant_session: AsyncSession,
    salon_id: uuid.UUID,
    service: Service,
    master_id: uuid.UUID,
) -> list[tuple[_Option, AsyncSession | None]]:
    """Текущий филиал + другие филиалы мастера со связанной услугой, которую он делает."""
    await _masters_for(master_session, tenant_session, salon_id, service.id, master_id)
    registry = request.app.state.engine_registry
    salons = {
        s.id: s
        for s in await master_session.scalars(
            select(Salon).where(Salon.status == SalonStatus.ACTIVE)
        )
    }

    async def describe(session: AsyncSession, sid: uuid.UUID) -> NetworkSalonOut:
        info = await salon_settings.load_info(session)
        return NetworkSalonOut(
            slug=salons[sid].slug,
            name=salons[sid].name,
            short_label=info.short_label,
            address=info.address,
        )

    result: list[tuple[_Option, AsyncSession | None]] = [
        (
            _Option(
                salon_id=salon_id,
                salon=await describe(tenant_session, salon_id),
                current=True,
                service=service,
            ),
            tenant_session,
        )
    ]
    branches = {b.salon_id for b in await master_branches(master_session, master_id)}
    for link in await linked_services(master_session, service.id):
        if link.salon_id not in branches or link.salon_id not in salons:
            continue
        try:
            factory = await registry.get_sessionmaker(link.salon_id)
            async with factory() as session:
                other = await session.get(Service, link.service_id)
                if other is None or other.status != ServiceStatus.ACTIVE:
                    continue
                capable = await _capable_masters(master_session, session, link.salon_id, other.id)
                if master_id not in {m.id for m in capable}:
                    continue
                result.append(
                    (
                        _Option(
                            salon_id=link.salon_id,
                            salon=await describe(session, link.salon_id),
                            current=False,
                            service=other,
                        ),
                        None,
                    )
                )
        except BRANCH_ERRORS:
            logger.warning("Філія %s недоступна", link.salon_id, exc_info=True)
    return result


async def _in_branch_session(
    request: Request, option: _Option, session: AsyncSession | None
) -> AsyncIterator[AsyncSession]:
    if session is not None:
        yield session
        return
    factory = await request.app.state.engine_registry.get_sessionmaker(option.salon_id)
    async with factory() as own:
        yield own


@router.get("/network-slots", response_model=list[NetworkSlotsOut])
async def network_slots(
    request: Request,
    salon_id: SalonIdBySlug,
    master_session: MasterSession,
    tenant_session: TenantSessionBySlug,
    service_id: uuid.UUID,
    master_id: uuid.UUID,
    day: Annotated[date, Query(alias="date")],
) -> list[NetworkSlotsOut]:
    """Свободное время мастера на дату в этом и других его филиалах (со связанной услугой)."""
    service = await _get_service(tenant_session, service_id)
    first, last = _booking_window()
    options = await _network_options(
        request, master_session, tenant_session, salon_id, service, master_id
    )
    result = []
    for option, session in options:
        slots: list[SlotOut] = []
        if first <= day <= last:
            async for branch_session in _in_branch_session(request, option, session):
                found = await slots_service.free_slots(
                    branch_session,
                    master_id=master_id,
                    day=day,
                    duration=timedelta(minutes=option.service.duration_minutes),
                    not_before=datetime.now(UTC),
                    network=Network(
                        registry=request.app.state.engine_registry,
                        master_session=master_session,
                        salon_id=option.salon_id,
                    ),
                )
                slots = [
                    SlotOut(start_at=s.start_at, label=s.label, master_ids=[master_id])
                    for s in found
                ]
        result.append(
            NetworkSlotsOut(
                salon=option.salon,
                current=option.current,
                service_id=option.service.id,
                service_name=option.service.name,
                price=option.service.price,
                duration_minutes=option.service.duration_minutes,
                slots=slots,
            )
        )
    return result


@router.get("/network-availability", response_model=list[NetworkAvailabilityOut])
async def network_availability(
    request: Request,
    salon_id: SalonIdBySlug,
    master_session: MasterSession,
    tenant_session: TenantSessionBySlug,
    service_id: uuid.UUID,
    master_id: uuid.UUID,
    month: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$", description="YYYY-MM")],
) -> list[NetworkAvailabilityOut]:
    """Дни со свободным временем мастера по филиалам (календарь «будь-яка філія»)."""
    service = await _get_service(tenant_session, service_id)
    year, mon = map(int, month.split("-"))
    if not 1 <= mon <= 12:
        raise HTTPException(422, "Невірний місяць")
    month_start = date(year, mon, 1)
    month_end = (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    window_first, window_last = _booking_window()
    first, last = max(month_start, window_first), min(month_end, window_last)
    options = await _network_options(
        request, master_session, tenant_session, salon_id, service, master_id
    )
    result = []
    for option, session in options:
        days: set[date] = set()
        if first <= last:
            async for branch_session in _in_branch_session(request, option, session):
                days = await slots_service.free_days(
                    branch_session,
                    master_id=master_id,
                    first_day=first,
                    last_day=last,
                    duration=timedelta(minutes=option.service.duration_minutes),
                    not_before=datetime.now(UTC),
                    network=Network(
                        registry=request.app.state.engine_registry,
                        master_session=master_session,
                        salon_id=option.salon_id,
                    ),
                )
        result.append(
            NetworkAvailabilityOut(
                salon_slug=option.salon.slug, current=option.current, dates=sorted(days)
            )
        )
    return result
