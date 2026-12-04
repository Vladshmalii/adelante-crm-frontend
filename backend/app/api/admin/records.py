"""Записи: календарь и вкладка «Записи» на overview — один домен /records.

Права (ACCESS.md): мастер видит и меняет только свои записи, создаёт только
к себе и не может сменить мастера; оплату проводит только администратор.
"""

import uuid
from datetime import UTC, datetime
from datetime import date as date_type
from decimal import Decimal
from pathlib import Path as FsPath
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, UploadFile, status
from pydantic import Field
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.certificates import CertificateSaleIn
from app.api.admin.deps import CurrentAuthor, ensure_own_record
from app.api.admin.inventory import ProductSaleIn
from app.api.admin.services import CategoryRef
from app.api.admin.subscriptions import SubscriptionSaleIn, SubscriptionUseIn, uses_map
from app.api.errors import ApiError
from app.api.schemas import ApiModel, Envelope, PersonRef, page_meta
from app.api.security import AdminUser, CurrentUser, forbidden, require_salon_access
from app.config import get_settings
from app.models.master import Client
from app.models.shard import (
    AuditAction,
    AuditLog,
    DiscountSource,
    PaymentStatus,
    Record,
    RecordImportance,
    RecordService,
    RecordSource,
    RecordStatus,
    Service,
    ShiftKind,
    StaffProfile,
    StaffShift,
)
from app.services import product_sales
from app.services import records as records_service
from app.services import slots as slots_service
from app.services import visits as visits_service
from app.services.audit import diff_fields, write_audit
from app.services.network import network_from_request
from app.tenancy.deps import MasterSession, NetworkLockDep, SalonId, TenantSession
from app.timeutils import LocalDatetime, now_local, to_local

router = APIRouter(tags=["records"], dependencies=[Depends(require_salon_access)])


# --- Схемы ------------------------------------------------------------------


class RecordServiceOut(ApiModel):
    """Услуга в записи: снапшот названия/цены/длительности + текущие категория и цвет."""

    id: uuid.UUID
    name: str
    price: Decimal
    duration_minutes: int
    category: CategoryRef | None = None
    color: str | None = None
    # Строка записи (record_services.id) — для бонусных строк и оплаты абонементом
    record_service_id: uuid.UUID | None = None
    # Оплачена абонементом (subscriptions.md, раздел 6): списано единиц и стоимость
    # услуги для отчётов; null — нет
    subscription_id: uuid.UUID | None = None
    subscription_units: int | None = None
    subscription_unit_value: Decimal | None = None


class MasterRef(ApiModel):
    id: uuid.UUID
    name: str
    color: str | None = None


class ClientRef(ApiModel):
    id: uuid.UUID
    name: str
    phone: str


class RecordOut(ApiModel):
    id: uuid.UUID
    status: RecordStatus
    source: RecordSource
    payment_status: PaymentStatus
    importance: RecordImportance
    start_at: datetime
    end_at: datetime
    actual_start_at: datetime | None
    actual_end_at: datetime | None
    # null — запись «Без майстра»
    master: MasterRef | None
    # null — запись без клиента (в журнале — только услуги)
    client: ClientRef | None
    services: list[RecordServiceOut]
    price: Decimal
    total_amount: Decimal
    # Снапшот скидки на момент оплаты: источник — client / card_percent / card_fixed / none
    discount_amount: Decimal
    discount_source: DiscountSource
    visitor_name: str | None
    visitor_phone: str | None
    comment: str | None
    created_at: datetime
    created_by: PersonRef
    # Напоминание клиенту в Telegram за 30 минут: включено ли, когда ушло,
    # и привязан ли клиент к боту (без привязки напоминание не дойдёт)
    reminder_enabled: bool
    reminder_sent_at: datetime | None
    client_telegram_linked: bool
    # Запись мастера не помещается целиком в его смену этого дня (или смены нет).
    # Только для отображения: запись вне смены из админки разрешена
    outside_shift: bool
    # «Скоротити дорогу»: дорога до записей мастера в других філіях не учитывается
    travel_waived: bool


class HistoryItemOut(ApiModel):
    date: datetime
    author: str | None
    action: str
    details: dict | None


class PhotoOut(ApiModel):
    id: uuid.UUID
    url: str


class RecordDetailOut(RecordOut):
    internal_notes: str | None
    closed_by: PersonRef
    closed_at: datetime | None
    photos: list[PhotoOut]
    history: list[HistoryItemOut]


class _Refs:
    """Цвета мастеров и текущие категория/цвет услуг — для пачки записей."""

    def __init__(
        self,
        colors: dict[uuid.UUID, str | None],
        services: dict[uuid.UUID, Service],
        telegram_clients: set[uuid.UUID],
        shifts: dict[tuple[uuid.UUID, date_type], StaffShift],
    ) -> None:
        self.colors = colors
        self.services = services
        self.telegram_clients = telegram_clients
        self.shifts = shifts

    def outside_shift(self, record: Record) -> bool:
        if record.master_id is None:
            return False
        start, end = to_local(record.start_at), to_local(record.end_at)
        shift = self.shifts.get((record.master_id, start.date()))
        if shift is None or shift.kind != ShiftKind.SHIFT or end.date() != start.date():
            return True
        assert shift.start_time is not None and shift.end_time is not None
        return not (shift.start_time <= start.time() and end.time() <= shift.end_time)


async def _load_refs(
    tenant_session: AsyncSession, master_session: AsyncSession, records: list[Record]
) -> _Refs:
    master_ids = {r.master_id for r in records if r.master_id}
    service_ids = {s.service_id for r in records for s in r.services}
    colors: dict[uuid.UUID, str | None] = {}
    if master_ids:
        rows = await tenant_session.execute(
            select(StaffProfile.master_id, StaffProfile.color).where(
                StaffProfile.master_id.in_(master_ids)
            )
        )
        colors = {master_id: color for master_id, color in rows.all()}
    services: dict[uuid.UUID, Service] = {}
    if service_ids:
        services = {
            s.id: s
            for s in await tenant_session.scalars(
                select(Service).where(Service.id.in_(service_ids))
            )
        }
    client_ids = {r.client_id for r in records if r.client_id}
    telegram_clients: set[uuid.UUID] = set()
    if client_ids:
        telegram_clients = set(
            await master_session.scalars(
                select(Client.id).where(
                    Client.id.in_(client_ids), Client.telegram_user_id.is_not(None)
                )
            )
        )
    shifts: dict[tuple[uuid.UUID, date_type], StaffShift] = {}
    keys = {(r.master_id, to_local(r.start_at).date()) for r in records if r.master_id}
    if keys:
        for shift in await tenant_session.scalars(
            select(StaffShift).where(
                StaffShift.staff_id.in_({m for m, _ in keys}),
                StaffShift.date.in_({d for _, d in keys}),
            )
        ):
            shifts[(shift.staff_id, shift.date)] = shift
    return _Refs(colors, services, telegram_clients, shifts)


def _record_out(record: Record, refs: _Refs) -> RecordOut:
    services = []
    for item in record.services:
        current = refs.services.get(item.service_id)
        services.append(
            RecordServiceOut(
                id=item.service_id,
                name=item.name,
                price=item.price,
                duration_minutes=item.duration_minutes,
                category=(
                    CategoryRef(id=current.category.id, name=current.category.name)
                    if current
                    else None
                ),
                color=current.color if current else None,
                record_service_id=item.id,
                subscription_id=item.subscription_id,
                subscription_units=item.subscription_units,
                subscription_unit_value=item.subscription_unit_value,
            )
        )
    return RecordOut(
        id=record.id,
        status=record.status,
        source=record.source,
        payment_status=record.payment_status,
        importance=record.importance,
        start_at=record.start_at,
        end_at=record.end_at,
        actual_start_at=record.actual_start_at,
        actual_end_at=record.actual_end_at,
        master=(
            MasterRef(
                id=record.master_id,
                name=record.master_name or "—",
                color=refs.colors.get(record.master_id),
            )
            if record.master_id
            else None
        ),
        client=(
            ClientRef(
                id=record.client_id,
                name=record.client_name or "—",
                phone=record.client_phone or "",
            )
            if record.client_id
            else None
        ),
        services=services,
        price=record.price,
        total_amount=record.total_amount,
        discount_amount=record.discount_amount,
        discount_source=record.discount_source,
        visitor_name=record.visitor_name,
        visitor_phone=record.visitor_phone,
        comment=record.comment,
        created_at=record.created_at,
        created_by=PersonRef(
            id=str(record.created_by) if record.created_by else None,
            name=record.created_by_name,
        ),
        reminder_enabled=record.reminder_enabled,
        reminder_sent_at=record.reminder_sent_at,
        client_telegram_linked=record.client_id in refs.telegram_clients,
        outside_shift=refs.outside_shift(record),
        travel_waived=record.travel_waived,
    )


async def _one_out(
    tenant_session: AsyncSession, master_session: AsyncSession, record: Record
) -> RecordOut:
    await tenant_session.flush()
    await tenant_session.refresh(
        record, attribute_names=["services", "created_at", "reminder_enabled"]
    )
    return _record_out(record, await _load_refs(tenant_session, master_session, [record]))


# --- Список и создание ------------------------------------------------------


@router.get("/records", response_model=Envelope[list[RecordOut]])
async def list_records(
    user: CurrentUser,
    master_session: MasterSession,
    tenant_session: TenantSession,
    date_from: Annotated[LocalDatetime | None, Query(alias="dateFrom")] = None,
    date_to: Annotated[LocalDatetime | None, Query(alias="dateTo")] = None,
    created_from: Annotated[LocalDatetime | None, Query(alias="createdFrom")] = None,
    created_to: Annotated[LocalDatetime | None, Query(alias="createdTo")] = None,
    master_id: Annotated[uuid.UUID | None, Query(alias="masterId")] = None,
    without_master: Annotated[bool, Query(alias="withoutMaster")] = False,
    record_status: Annotated[RecordStatus | None, Query(alias="status")] = None,
    source: RecordSource | None = None,
    payment_status: Annotated[PaymentStatus | None, Query(alias="paymentStatus")] = None,
    client_query: Annotated[str | None, Query(alias="clientQuery")] = None,
    service_category_id: Annotated[uuid.UUID | None, Query(alias="serviceCategoryId")] = None,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=500)] = 50,
) -> Envelope[list[RecordOut]]:
    query = select(Record)
    if user.is_master:
        # Мастер видит только свои записи; очередь «Без майстра» ему недоступна
        if without_master or (master_id is not None and master_id != user.id):
            return Envelope(data=[], meta=page_meta(page, per_page, 0))
        master_id = user.id
    if date_from is not None:
        query = query.where(Record.start_at >= date_from)
    if date_to is not None:
        query = query.where(Record.start_at < date_to)
    if created_from is not None:
        query = query.where(Record.created_at >= created_from)
    if created_to is not None:
        query = query.where(Record.created_at < created_to)
    if without_master:
        query = query.where(Record.master_id.is_(None))
    elif master_id is not None:
        query = query.where(Record.master_id == master_id)
    if record_status is not None:
        query = query.where(Record.status == record_status)
    if source is not None:
        query = query.where(Record.source == source)
    if payment_status is not None:
        query = query.where(Record.payment_status == payment_status)
    if client_query:
        pattern = f"%{client_query}%"
        query = query.where(Record.client_name.ilike(pattern) | Record.client_phone.ilike(pattern))
    if service_category_id is not None:
        # Хотя бы одна услуга записи — из категории (категория — текущая у услуги)
        query = query.where(
            exists()
            .where(RecordService.record_id == Record.id)
            .where(
                Service.id == RecordService.service_id,
                Service.category_id == service_category_id,
            )
        )

    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    records = list(
        await tenant_session.scalars(
            query.order_by(Record.start_at).offset((page - 1) * per_page).limit(per_page)
        )
    )
    refs = await _load_refs(tenant_session, master_session, records)
    return Envelope(
        data=[_record_out(r, refs) for r in records],
        meta=page_meta(page, per_page, total or 0),
    )


class NewClientIn(ApiModel):
    name: str = Field(min_length=1, max_length=255)
    phone: str = Field(min_length=5, max_length=32)


class RecordCreateIn(ApiModel):
    # Ни clientId, ни newClient — запись без клиента
    client_id: uuid.UUID | None = None
    new_client: NewClientIn | None = None
    # Не указан — запись «Без майстра» (только администратор)
    master_id: uuid.UUID | None = None
    # Услуги по порядку выполнения; длительность и цена — сумма
    service_ids: list[uuid.UUID] = Field(min_length=1)
    start_at: LocalDatetime
    # Конец вручную (в тот же день); не задан — начало + сумма длительностей услуг
    end_at: LocalDatetime | None = None
    source: RecordSource = RecordSource.ADMIN
    importance: RecordImportance = RecordImportance.STANDARD
    comment: str | None = None
    visitor_name: str | None = None
    visitor_phone: str | None = None
    reminder_enabled: bool = True
    # «Скоротити дорогу» и подтверждение записи поверх занятости в другом филиале
    travel_waived: bool = False
    confirm_cross_branch: bool | None = None


def cross_branch_error(exc: records_service.RecordError) -> ApiError:
    """409 для конфликта с другим филиалом — фронт показывает диалог подтверждения."""
    if isinstance(exc, records_service.CrossBranchConflict):
        return ApiError(
            409,
            str(exc),
            code="cross_branch_conflict",
            details={"conflicts": records_service.conflict_details(exc.conflicts)},
        )
    assert isinstance(exc, records_service.CrossBranchUnavailable)
    return ApiError(
        409,
        str(exc),
        code="cross_branch_unavailable",
        details={"salonId": str(exc.salon_id)},
    )


@router.post("/records", response_model=Envelope[RecordOut], status_code=status.HTTP_201_CREATED)
async def create_record(
    body: RecordCreateIn,
    user: CurrentUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    request: Request,
    master_session: MasterSession,
    network_lock: NetworkLockDep,
    tenant_session: TenantSession,
) -> Envelope[RecordOut]:
    if body.source not in (RecordSource.ADMIN, RecordSource.PHONE, RecordSource.WALK_IN):
        raise HTTPException(422, "Недопустиме джерело для адмінки")

    master_id = body.master_id
    if user.is_master:
        if master_id is not None and master_id != user.id:
            raise forbidden("Майстер створює записи лише до себе")
        master_id = user.id

    try:
        client_id = body.client_id
        if client_id is None and body.new_client is not None:
            client = await records_service.get_or_create_client(
                master_session, name=body.new_client.name, phone=body.new_client.phone
            )
            client_id = client.id

        # Из админки проверка занятости слота не выполняется —
        # администратор может сознательно уплотнить расписание мастера
        record = await records_service.create_record(
            master_session=master_session,
            tenant_session=tenant_session,
            salon_id=salon_id,
            data=records_service.NewRecord(
                master_id=master_id,
                service_ids=body.service_ids,
                client_id=client_id,
                start_at=body.start_at,
                end_at=body.end_at,
                comment=body.comment,
                importance=body.importance,
                visitor_name=body.visitor_name,
                visitor_phone=body.visitor_phone,
                reminder_enabled=body.reminder_enabled,
                travel_waived=body.travel_waived,
                confirm_cross_branch=bool(body.confirm_cross_branch),
                created_by=author.id,
                created_by_name=author.name,
            ),
            source=body.source,
            network=network_from_request(request, master_session, salon_id),
            network_lock=network_lock,
        )
    except records_service.MasterUnavailable:
        raise HTTPException(422, "Майстра не знайдено, він неактивний або не працює в цьому салоні")
    except records_service.ClientInactive:
        raise HTTPException(422, "Клієнта не знайдено або деактивовано")
    except records_service.ServiceUnavailable:
        raise HTTPException(422, "Послугу не знайдено або вона неактивна")
    except records_service.MasterOnLeave as exc:
        raise HTTPException(409, str(exc))
    except records_service.InvalidEnd as exc:
        raise HTTPException(422, str(exc))
    except (records_service.CrossBranchConflict, records_service.CrossBranchUnavailable) as exc:
        raise cross_branch_error(exc)

    return Envelope(data=await _one_out(tenant_session, master_session, record))


# --- Детали, изменение, статусы --------------------------------------------


async def _get_record(tenant_session, record_id: uuid.UUID, user: CurrentUser) -> Record:
    record = await tenant_session.get(Record, record_id)
    if record is None:
        raise HTTPException(404, "Запис не знайдено")
    ensure_own_record(user, record)
    return record


@router.get("/records/{record_id}", response_model=Envelope[RecordDetailOut])
async def get_record(
    record_id: uuid.UUID,
    user: CurrentUser,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[RecordDetailOut]:
    record = await _get_record(tenant_session, record_id, user)
    history = await tenant_session.scalars(
        select(AuditLog)
        .where(AuditLog.entity == "record", AuditLog.entity_id == str(record_id))
        .order_by(AuditLog.created_at.desc())
    )
    base = _record_out(record, await _load_refs(tenant_session, master_session, [record]))
    return Envelope(
        data=RecordDetailOut(
            **base.model_dump(by_alias=False),
            internal_notes=record.internal_notes,
            closed_by=PersonRef(
                id=str(record.closed_by) if record.closed_by else None,
                name=record.closed_by_name,
            ),
            closed_at=record.closed_at,
            photos=[PhotoOut.model_validate(p) for p in record.photos],
            history=[
                HistoryItemOut(
                    date=h.created_at,
                    author=h.author_name,
                    action=h.action.value,
                    details=h.details,
                )
                for h in history
            ],
        )
    )


class RecordPatchIn(ApiModel):
    start_at: LocalDatetime | None = None
    # Конец вручную (растягивание карточки). Без него: при смене услуг — начало +
    # сумма услуг, при переносе только startAt — длительность сохраняется
    end_at: LocalDatetime | None = None
    # null — снять мастера (запись уходит в очередь «Без майстра»)
    master_id: uuid.UUID | None = None
    service_ids: list[uuid.UUID] | None = Field(default=None, min_length=1)
    importance: RecordImportance | None = None
    comment: str | None = None
    internal_notes: str | None = None
    visitor_name: str | None = None
    visitor_phone: str | None = None
    reminder_enabled: bool | None = None
    travel_waived: bool | None = None
    # Сохранить, даже если время пересекается с записями мастера в другом филиале
    confirm_cross_branch: bool | None = None
    # Привязать клиента к записи без клиента (сменить клиента записи нельзя)
    client_id: uuid.UUID | None = None
    new_client: NewClientIn | None = None


PLAIN_PATCH_FIELDS = (
    "importance",
    "comment",
    "internal_notes",
    "visitor_name",
    "visitor_phone",
    "reminder_enabled",
    "travel_waived",
)


@router.patch("/records/{record_id}", response_model=Envelope[RecordOut])
async def patch_record(
    record_id: uuid.UUID,
    body: RecordPatchIn,
    user: CurrentUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    request: Request,
    master_session: MasterSession,
    network_lock: NetworkLockDep,
    tenant_session: TenantSession,
) -> Envelope[RecordOut]:
    record = await _get_record(tenant_session, record_id, user)
    if record.status in (RecordStatus.COMPLETED, RecordStatus.CANCELLED):
        raise HTTPException(409, "Завершений або скасований запис не можна змінювати")

    changes: dict[str, list] = {}
    previous_master_id = record.master_id
    previous_start_at = record.start_at
    previous_end_at = record.end_at

    if "master_id" in body.model_fields_set and body.master_id != record.master_id:
        if user.is_master:
            raise forbidden("Майстер не може передати запис іншому майстру")
        new_name: str | None = None
        if body.master_id is not None:
            try:
                master = await records_service.validate_master(
                    master_session, body.master_id, salon_id
                )
            except records_service.MasterUnavailable:
                raise HTTPException(422, "Майстер недоступний")
            new_name = master.full_name
        changes["master"] = [record.master_name, new_name]
        record.master_id = body.master_id
        record.master_name = new_name

    if body.client_id is not None or body.new_client is not None:
        if record.client_id is not None:
            raise HTTPException(409, "Клієнта запису змінити не можна")
        try:
            if body.client_id is not None:
                client = await records_service.validate_client(master_session, body.client_id)
            else:
                assert body.new_client is not None
                client = await records_service.get_or_create_client(
                    master_session, name=body.new_client.name, phone=body.new_client.phone
                )
        except records_service.ClientInactive:
            raise HTTPException(422, "Клієнта не знайдено або деактивовано")
        changes["client"] = [None, client.full_name]
        record.client_id = client.id
        record.client_name = client.full_name
        record.client_phone = client.phone

    if body.start_at is not None and body.start_at != record.start_at:
        changes["startAt"] = [record.start_at.isoformat(), body.start_at.isoformat()]
        records_service.reschedule(record, body.start_at)
        # Перенос на будущее — напоминание уйдёт заново к новому времени
        if record.start_at > datetime.now(UTC):
            record.reminder_sent_at = None

    if body.service_ids is not None:
        current = [s.service_id for s in record.services]
        if list(dict.fromkeys(body.service_ids)) != current:
            try:
                services = await records_service.load_services(tenant_session, body.service_ids)
            except records_service.ServiceUnavailable:
                raise HTTPException(422, "Послугу не знайдено або вона неактивна")
            changes["services"] = [
                [s.name for s in record.services],
                [s.name for s in services],
            ]
            records_service.apply_services(record, services)

    if body.end_at is not None:
        try:
            records_service.validate_end(record.start_at, body.end_at)
        except records_service.InvalidEnd as exc:
            raise HTTPException(422, str(exc))
        if body.end_at != record.end_at:
            record.end_at = body.end_at
        if record.end_at != previous_end_at:
            changes["endAt"] = [previous_end_at.isoformat(), record.end_at.isoformat()]

    if record.master_id is not None and ("master" in changes or "startAt" in changes):
        try:
            await records_service.ensure_master_not_on_leave(
                tenant_session, record.master_id, record.start_at
            )
        except records_service.MasterOnLeave as exc:
            raise HTTPException(409, str(exc))

    plain = body.model_dump(include=set(PLAIN_PATCH_FIELDS), exclude_unset=True, by_alias=False)
    for flag, alias in (("reminder_enabled", "reminderEnabled"), ("travel_waived", "travelWaived")):
        if plain.get(flag, False) is None:
            raise HTTPException(422, f"Поле {alias} не можна очистити")
    changes.update(diff_fields(record, plain))
    for field, value in plain.items():
        setattr(record, field, value)

    # Время или мастер изменились (или дорогу снова учитывают) — проверка других филиалов
    timing_changed = bool({"master", "startAt", "endAt", "services"} & set(changes)) or (
        "travel_waived" in changes and not record.travel_waived
    )
    if (
        record.master_id is not None
        and record.status in records_service.BUSY_STATUSES
        and timing_changed
    ):
        await network_lock.lock(previous_master_id, record.master_id)
        try:
            overridden = await records_service.check_network(
                network_from_request(request, master_session, salon_id),
                network_lock,
                record.master_id,
                record.start_at,
                record.end_at,
                waived=record.travel_waived,
                confirmed=bool(body.confirm_cross_branch),
            )
        except (
            records_service.CrossBranchConflict,
            records_service.CrossBranchUnavailable,
        ) as exc:
            raise cross_branch_error(exc)
        if overridden:
            changes["crossBranchOverride"] = [
                None,
                records_service.conflict_details(overridden),
            ]

    if changes:
        write_audit(
            tenant_session,
            entity="record",
            entity_id=record.id,
            entity_name=records_service.record_title(record),
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
        if "master" in changes:
            change = "reassigned"
        elif "startAt" in changes or "services" in changes:
            change = "rescheduled"
        else:
            change = "updated"
        records_service.emit_record_updated(
            tenant_session,
            salon_id=salon_id,
            record=record,
            change=change,
            actor_id=author.id,
            previous_master_id=previous_master_id if "master" in changes else None,
            previous_start_at=previous_start_at if "startAt" in changes else None,
            extra={"changes": list(changes)},
        )

    return Envelope(data=await _one_out(tenant_session, master_session, record))


class StatusIn(ApiModel):
    status: RecordStatus
    # Восстановление отменённой записи поверх занятости мастера в другом филиале
    confirm_cross_branch: bool | None = None


@router.post("/records/{record_id}/status", response_model=Envelope[RecordOut])
async def set_status(
    record_id: uuid.UUID,
    body: StatusIn,
    user: CurrentUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    request: Request,
    master_session: MasterSession,
    network_lock: NetworkLockDep,
    tenant_session: TenantSession,
) -> Envelope[RecordOut]:
    if body.status == RecordStatus.COMPLETED:
        raise HTTPException(422, "Завершення — через POST /records/{id}/complete")
    record = await _get_record(tenant_session, record_id, user)
    if record.status == RecordStatus.COMPLETED:
        raise HTTPException(409, "Запис уже завершено")
    if record.status == body.status:
        return Envelope(data=await _one_out(tenant_session, master_session, record))

    # Отменённая (или «не прийшов») запись снова занимает время — проверка других филиалов
    if (
        record.master_id is not None
        and record.status not in records_service.BUSY_STATUSES
        and body.status in records_service.BUSY_STATUSES
    ):
        try:
            overridden = await records_service.check_network(
                network_from_request(request, master_session, salon_id),
                network_lock,
                record.master_id,
                record.start_at,
                record.end_at,
                waived=record.travel_waived,
                confirmed=bool(body.confirm_cross_branch),
            )
        except (
            records_service.CrossBranchConflict,
            records_service.CrossBranchUnavailable,
        ) as exc:
            raise cross_branch_error(exc)
    else:
        overridden = []

    old = record.status
    record.status = body.status
    if body.status == RecordStatus.ARRIVED:
        record.actual_start_at = datetime.now(UTC)

    write_audit(
        tenant_session,
        entity="record",
        entity_id=record.id,
        entity_name=records_service.record_title(record),
        action=AuditAction.UPDATED,
        author_id=author.id,
        author_name=author.name,
        details={
            "status": [old.value, body.status.value],
            **(
                {"crossBranchOverride": [None, records_service.conflict_details(overridden)]}
                if overridden
                else {}
            ),
        },
    )
    records_service.emit_record_updated(
        tenant_session,
        salon_id=salon_id,
        record=record,
        change="cancelled" if body.status == RecordStatus.CANCELLED else "status",
        actor_id=author.id,
        extra={"previous_status": old.value},
    )
    return Envelope(data=await _one_out(tenant_session, master_session, record))


class CompleteIn(ApiModel):
    notes: str | None = None
    photo_urls: list[str] = Field(default_factory=list)


@router.post("/records/{record_id}/complete", response_model=Envelope[RecordOut])
async def complete_record(
    record_id: uuid.UUID,
    body: CompleteIn,
    user: CurrentUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[RecordOut]:
    """Завершение визита — без оплаты: запись получает completed + unpaid."""
    record = await _get_record(tenant_session, record_id, user)
    try:
        await visits_service.complete_record(
            tenant_session,
            salon_id=salon_id,
            record=record,
            notes=body.notes,
            photo_urls=body.photo_urls,
            author_id=author.id,
            author_name=author.name,
        )
    except visits_service.CompletionError as exc:
        raise HTTPException(409, str(exc))
    return Envelope(data=await _one_out(tenant_session, master_session, record))


class PaymentIn(ApiModel):
    payment_method_id: uuid.UUID
    amount: Decimal = Field(gt=0)
    # Для способа «Сертифікат» — код сертификата
    certificate_code: str | None = Field(default=None, max_length=32)


class RecordPaymentIn(ApiModel):
    # Сумма оплат = итог к оплате (сервер считает скидку и бонусные услуги): частичной
    # оплаты нет, недоплата — частью «Особовий рахунок». Итог 0 — частей может не быть
    payments: list[PaymentIn] = Field(default_factory=list)
    # Строки записи (record_services.id), которые списываются как бонусные услуги
    bonus_record_service_ids: list[uuid.UUID] = Field(default_factory=list)
    # Итог из GET /records/{id}/checkout: при расхождении — 409, предпросмотр устарел
    expected_total: Decimal | None = None
    # Продажа сертификатов в том же чеке (certificates.md, раздел 4)
    certificates: list[CertificateSaleIn] = Field(default_factory=list, max_length=20)
    # Продажа товаров со склада в том же чеке (product-sales.md, раздел 4)
    products: list[ProductSaleIn] = Field(default_factory=list, max_length=product_sales.MAX_LINES)
    # Продажа абонементов клиенту записи (subscriptions.md, раздел 5): по позиции на абонемент
    subscriptions: list[SubscriptionSaleIn] = Field(default_factory=list, max_length=20)
    # Строки услуг, оплачиваемые абонементами клиента (subscriptions.md, раздел 6)
    subscription_uses: list[SubscriptionUseIn] = Field(default_factory=list, max_length=100)


class ReceiptRef(ApiModel):
    id: uuid.UUID
    number: str
    amount: Decimal


class RecordPaymentOut(ApiModel):
    record: RecordOut
    receipt: ReceiptRef


@router.post("/records/{record_id}/payment", response_model=Envelope[RecordPaymentOut])
async def pay_record(
    record_id: uuid.UUID,
    body: RecordPaymentIn,
    user: AdminUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)] = None,
) -> Envelope[RecordPaymentOut]:
    """Оплата завершённого визита: чек с recordId на полную сумму (администратор).

    Часть «Особовий рахунок» списывается со счёта клиента, при нехватке — в долг.
    Повтор с тем же Idempotency-Key возвращает тот же чек.
    """
    record = await _get_record(tenant_session, record_id, user)
    try:
        receipt = await visits_service.pay_record(
            tenant_session,
            master_session,
            salon_id=salon_id,
            record=record,
            payments=[
                visits_service.PaymentPart(
                    payment_method_id=p.payment_method_id,
                    amount=p.amount,
                    certificate_code=p.certificate_code,
                )
                for p in body.payments
            ],
            author_id=author.id,
            author_name=author.name,
            idempotency_key=idempotency_key,
            bonus_record_service_ids=body.bonus_record_service_ids,
            expected_total=body.expected_total,
            certificate_sales=[c.to_sale() for c in body.certificates],
            products=[p.to_sale() for p in body.products],
            subscription_sales=[s.to_sale() for s in body.subscriptions],
            subscription_uses=uses_map(body.subscription_uses),
        )
    except product_sales.ProductSaleError as exc:
        raise HTTPException(exc.status_code, str(exc))
    except visits_service.InvalidSale as exc:
        raise HTTPException(422, str(exc))
    except visits_service.PaymentError as exc:
        raise HTTPException(409, str(exc))
    return Envelope(
        data=RecordPaymentOut(
            record=await _one_out(tenant_session, master_session, record),
            receipt=ReceiptRef(id=receipt.id, number=receipt.number, amount=receipt.amount),
        )
    )


# --- Слоты и загрузки -------------------------------------------------------


class SlotOut(ApiModel):
    start_at: datetime
    label: str


@router.get("/masters/{master_id}/slots", response_model=Envelope[list[SlotOut]])
async def master_slots(
    master_id: uuid.UUID,
    day: Annotated[date_type, Query(alias="date")],
    user: CurrentUser,
    request: Request,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
    service_ids: Annotated[list[uuid.UUID], Query(alias="serviceIds", min_length=1)],
) -> Envelope[list[SlotOut]]:
    """Свободное время мастера на дату под набор услуг (длительность — сумма)."""
    if user.is_master and master_id != user.id:
        raise forbidden()
    try:
        services = await records_service.load_services(tenant_session, service_ids)
    except records_service.ServiceUnavailable:
        raise HTTPException(422, "Послугу не знайдено або вона неактивна")
    slots = await slots_service.free_slots(
        tenant_session,
        master_id=master_id,
        day=day,
        duration=records_service.total_duration(services),
        not_before=now_local() if day == now_local().date() else None,
        network=network_from_request(request, master_session, salon_id),
    )
    return Envelope(data=[SlotOut(start_at=s.start_at, label=s.label) for s in slots])


class UploadOut(ApiModel):
    id: uuid.UUID
    url: str


ALLOWED_UPLOAD_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@router.post("/uploads", response_model=Envelope[UploadOut], status_code=status.HTTP_201_CREATED)
async def upload_file(file: UploadFile, salon_id: SalonId) -> Envelope[UploadOut]:
    ext = ALLOWED_UPLOAD_TYPES.get(file.content_type or "")
    if ext is None:
        raise HTTPException(422, "Допустимі лише зображення: JPEG, PNG, WebP")
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Файл більший за 10 МБ")

    file_id = uuid.uuid4()
    directory = FsPath(get_settings().upload_dir) / str(salon_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{file_id}{ext}").write_bytes(content)
    return Envelope(data=UploadOut(id=file_id, url=f"/uploads/{salon_id}/{file_id}{ext}"))
