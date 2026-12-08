"""Налаштування салону: інформація про салон, графік роботи салону, нагадування клієнтам, SMS.

Права (ACCESS.md): администратор и суперюзер; мастеру — 403.
Эти же данные (кроме юридического названия) отдаёт публичный сайт записи:
GET /api/booking/{slug}/salon.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.deps import CurrentAuthor
from app.api.booking.salons import invalidate_salons_cache
from app.api.schemas import ApiModel, Envelope
from app.api.security import require_admin
from app.config import get_settings
from app.models.master import Salon
from app.models.shard import AuditAction
from app.notifications.sms import AlphaSmsProvider, SmsError
from app.services import salon_settings
from app.services import shifts as shifts_service
from app.services.audit import write_audit
from app.tenancy.deps import MasterSession, SalonId, TenantSession

router = APIRouter(prefix="/settings", tags=["settings"], dependencies=[Depends(require_admin)])


# --- Інформація про салон -------------------------------------------------------


class SalonInfoOut(ApiModel):
    name: str
    legal_name: str | None
    short_label: str | None
    city: str | None
    address: str | None
    phone: str | None
    email: str | None
    website: str | None
    instagram: str | None
    facebook: str | None
    opened_on: date | None
    description: str | None


class SalonInfoPatchIn(ApiModel):
    """Передаются только изменённые поля; null — очистить (кроме name)."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    legal_name: str | None = Field(default=None, max_length=255)
    short_label: str | None = Field(default=None, max_length=32)
    city: str | None = Field(default=None, max_length=128)
    address: str | None = Field(default=None, max_length=500)
    phone: str | None = Field(default=None, max_length=32)
    # Проверяется как email после обрезки пробелов (пустая строка — очистить)
    email: str | None = Field(default=None, max_length=255)
    website: str | None = Field(default=None, max_length=255)
    instagram: str | None = Field(default=None, max_length=255)
    facebook: str | None = Field(default=None, max_length=255)
    opened_on: date | None = None
    description: str | None = Field(default=None, max_length=2000)


async def _salon(master_session: AsyncSession, salon_id: uuid.UUID) -> Salon:
    salon = await master_session.get(Salon, salon_id)
    if salon is None:
        raise HTTPException(404, "Салон не знайдено")
    return salon


def _info_out(salon: Salon, info: salon_settings.SalonInfo) -> SalonInfoOut:
    return SalonInfoOut(name=salon.name, **info.model_dump())


@router.get("/salon", response_model=Envelope[SalonInfoOut])
async def get_salon_info(
    salon_id: SalonId, master_session: MasterSession, tenant_session: TenantSession
) -> Envelope[SalonInfoOut]:
    salon = await _salon(master_session, salon_id)
    return Envelope(data=_info_out(salon, await salon_settings.load_info(tenant_session)))


def _clean(value: Any) -> Any:
    """Пустая строка — то же, что null."""
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


@router.patch("/salon", response_model=Envelope[SalonInfoOut])
async def patch_salon_info(
    body: SalonInfoPatchIn,
    request: Request,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[SalonInfoOut]:
    salon = await _salon(master_session, salon_id)
    updates = {k: _clean(v) for k, v in body.model_dump(exclude_unset=True).items()}
    changes: dict[str, list[Any]] = {}

    if "name" in updates:
        if not updates["name"]:
            raise HTTPException(422, "Назва салону обов'язкова")
        if updates["name"] != salon.name:
            changes["name"] = [salon.name, updates["name"]]
            salon.name = updates.pop("name")
            # Название — в публичном списке салонов; master_session коммитится до ответа,
            # гонку с повторным кэшированием старого имени закрывает короткий TTL
            await invalidate_salons_cache(request.app.state.redis)
        else:
            updates.pop("name")

    info = await salon_settings.load_info(tenant_session)
    current = info.model_dump(mode="json")
    try:
        merged = salon_settings.SalonInfo.model_validate({**current, **updates})
    except ValidationError as exc:
        fields = ", ".join(str(e["loc"][0]) for e in exc.errors())
        raise HTTPException(422, f"Некоректні поля: {fields}") from None
    new = merged.model_dump(mode="json")
    changes.update({k: [current[k], new[k]] for k in new if current[k] != new[k]})
    if changes:
        await salon_settings.save_info(tenant_session, merged)
        # Адрес, телефон, подпись филиала — в публичном списке салонов (/booking)
        await invalidate_salons_cache(request.app.state.redis)
        write_audit(
            tenant_session,
            entity="settings",
            entity_id="salon_info",
            entity_name="Інформація про салон",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(data=_info_out(salon, merged))


# --- Графік роботи салону --------------------------------------------------------


class SalonScheduleOut(ApiModel):
    # false — график ещё не заполняли (все дни — выходные)
    configured: bool
    week: dict[str, salon_settings.SalonDay]


class SalonScheduleIn(ApiModel):
    week: dict[str, salon_settings.SalonDay]


def _schedule_out(week: dict[str, salon_settings.SalonDay] | None) -> SalonScheduleOut:
    if week is None:
        return SalonScheduleOut(
            configured=False,
            week={day: salon_settings.SalonDay() for day in salon_settings.WEEKDAYS},
        )
    return SalonScheduleOut(configured=True, week=week)


@router.get("/schedule", response_model=Envelope[SalonScheduleOut])
async def get_salon_schedule(tenant_session: TenantSession) -> Envelope[SalonScheduleOut]:
    return Envelope(data=_schedule_out(await salon_settings.load_schedule(tenant_session)))


class ShiftConflictRecordOut(ApiModel):
    id: uuid.UUID
    start_at: datetime
    end_at: datetime
    client_name: str


class ShiftConflictOut(ApiModel):
    staff_id: uuid.UUID
    staff_name: str | None
    date: date
    records: list[ShiftConflictRecordOut]


class ShiftTrimOut(ApiModel):
    # Будущие смены, подогнанные под новые часы салона
    trimmed: int
    # Смены, от которых ничего не осталось (или салон в этот день закрыт)
    removed: int
    # Смены, которые не изменены: на обрезаемое время есть записи — перенести
    # записи и поправить смену вручную
    conflicts: list[ShiftConflictOut]


class SalonSchedulePutOut(SalonScheduleOut):
    shifts: ShiftTrimOut


@router.put("/schedule", response_model=Envelope[SalonSchedulePutOut])
async def put_salon_schedule(
    body: SalonScheduleIn,
    request: Request,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[SalonSchedulePutOut]:
    """Весь график целиком: все семь дней недели.

    Будущие смены сотрудников обрезаются по новым часам, кроме смен, у которых
    на обрезаемое время есть записи (backend/docs/shifts.md).
    """
    unknown = set(body.week) - set(salon_settings.WEEKDAYS)
    missing = set(salon_settings.WEEKDAYS) - set(body.week)
    if unknown or missing:
        raise HTTPException(422, "Потрібні всі дні тижня: " + ", ".join(salon_settings.WEEKDAYS))
    old = await salon_settings.load_schedule(tenant_session)
    await salon_settings.save_schedule(tenant_session, body.week)
    # Часы работы — в карточке салона на /booking
    await invalidate_salons_cache(request.app.state.redis)
    changes = {
        day: [
            _day_text(old[day]) if old else None,
            _day_text(body.week[day]),
        ]
        for day in salon_settings.WEEKDAYS
        if old is None or old[day] != body.week[day]
    }
    if changes:
        write_audit(
            tenant_session,
            entity="settings",
            entity_id="salon_schedule",
            entity_name="Графік роботи салону",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )

    staff = await shifts_service.active_staff(master_session, tenant_session, salon_id)
    log = shifts_service.ChangeLog()
    report = await shifts_service.trim_to_salon_hours(
        tenant_session,
        salon_week=body.week,
        names={p.id: p.name for p in staff},
        author=shifts_service.Author(author.id, author.name),
        log=log,
    )
    shifts_service.emit_shift_changes(
        tenant_session,
        salon_id=salon_id,
        log=log,
        masters=shifts_service.master_ids(staff),
        actor_id=author.id,
    )
    return Envelope(
        data=SalonSchedulePutOut(
            **_schedule_out(body.week).model_dump(),
            shifts=ShiftTrimOut(
                trimmed=report.trimmed,
                removed=report.removed,
                conflicts=[ShiftConflictOut.model_validate(c) for c in report.conflicts],
            ),
        )
    )


def _day_text(day: salon_settings.SalonDay) -> str:
    if not day.is_work_day or day.start is None or day.end is None:
        return "вихідний"
    return f"{day.start:%H:%M}–{day.end:%H:%M}"


# --- Нагадування клієнтам (backend/docs/sms-reminders.md, раздел 4) ---------------


class NotificationSettingsOut(ApiModel):
    reminder_lead_minutes: int


class NotificationSettingsPatchIn(ApiModel):
    reminder_lead_minutes: int = Field(
        ge=salon_settings.REMINDER_LEAD_MIN, le=salon_settings.REMINDER_LEAD_MAX
    )


@router.get("/notifications", response_model=Envelope[NotificationSettingsOut])
async def get_notification_settings(
    tenant_session: TenantSession,
) -> Envelope[NotificationSettingsOut]:
    current = await salon_settings.load_notifications(tenant_session)
    return Envelope(data=NotificationSettingsOut(**current.model_dump()))


@router.patch("/notifications", response_model=Envelope[NotificationSettingsOut])
async def patch_notification_settings(
    body: NotificationSettingsPatchIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[NotificationSettingsOut]:
    """Действует на ещё не отправленные напоминания (сканер читает значение каждый тик)."""
    current = await salon_settings.load_notifications(tenant_session)
    new = salon_settings.NotificationSettings(reminder_lead_minutes=body.reminder_lead_minutes)
    if new != current:
        await salon_settings.save_notifications(tenant_session, new)
        write_audit(
            tenant_session,
            entity="settings",
            entity_id="notifications",
            entity_name="Нагадування клієнтам",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details={
                "reminder_lead_minutes": [
                    current.reminder_lead_minutes,
                    new.reminder_lead_minutes,
                ]
            },
        )
    return Envelope(data=NotificationSettingsOut(**new.model_dump()))


# --- SMS: свой кабинет AlphaSMS салона ------------------------------------------


class SmsSettingsOut(ApiModel):
    # Ключ наружу не отдаётся — только признак и маска (последние 4 символа)
    api_key_set: bool
    api_key_mask: str | None
    sender: str | None
    # Альфа-имя, с которым уйдут SMS, если своё не задано (ADELANTE_SMS_SENDER)
    default_sender: str


class SmsSettingsPatchIn(ApiModel):
    """Передаются только изменённые поля; null или пустая строка — очистить."""

    api_key: str | None = Field(default=None, max_length=128)
    sender: str | None = Field(default=None, max_length=11)


class SmsCheckIn(ApiModel):
    # Не задан — проверяется сохранённый ключ
    api_key: str | None = Field(default=None, max_length=128)


class SmsCheckOut(ApiModel):
    balance: Decimal
    currency: str


def _sms_out(value: salon_settings.SmsSettings) -> SmsSettingsOut:
    return SmsSettingsOut(
        api_key_set=bool(value.api_key),
        api_key_mask=salon_settings.mask_secret(value.api_key),
        sender=value.sender,
        default_sender=get_settings().sms_sender,
    )


@router.get("/sms", response_model=Envelope[SmsSettingsOut])
async def get_sms_settings(tenant_session: TenantSession) -> Envelope[SmsSettingsOut]:
    return Envelope(data=_sms_out(await salon_settings.load_sms(tenant_session)))


@router.patch("/sms", response_model=Envelope[SmsSettingsOut])
async def patch_sms_settings(
    body: SmsSettingsPatchIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[SmsSettingsOut]:
    """Действует на следующие отправки и опрос статусов (воркер читает при каждой)."""
    current = await salon_settings.load_sms(tenant_session)
    updates = {k: _clean(v) for k, v in body.model_dump(exclude_unset=True).items()}
    new = current.model_copy(update=updates)
    if new != current:
        await salon_settings.save_sms(tenant_session, new)
        details: dict[str, list[Any]] = {}
        if new.api_key != current.api_key:
            details["api_key"] = [
                salon_settings.mask_secret(current.api_key),
                salon_settings.mask_secret(new.api_key),
            ]
        if new.sender != current.sender:
            details["sender"] = [current.sender, new.sender]
        write_audit(
            tenant_session,
            entity="settings",
            entity_id="sms",
            entity_name="SMS (AlphaSMS)",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=details,
        )
    return Envelope(data=_sms_out(new))


@router.post("/sms/check", response_model=Envelope[SmsCheckOut])
async def check_sms_settings(
    body: SmsCheckIn, tenant_session: TenantSession
) -> Envelope[SmsCheckOut]:
    """Проверка ключа: запрос баланса кабинета AlphaSMS, без отправки SMS."""
    api_key = _clean(body.api_key) or (await salon_settings.load_sms(tenant_session)).api_key
    if not api_key:
        raise HTTPException(422, "API-ключ AlphaSMS не задано")
    provider = AlphaSmsProvider(
        api_key, get_settings().sms_sender, api_url=get_settings().alphasms_api_url
    )
    try:
        balance = await run_in_threadpool(provider.balance)
    except SmsError as exc:
        raise HTTPException(422, str(exc)) from None
    return Envelope(data=SmsCheckOut(balance=balance.amount, currency=balance.currency))
