"""Bot API — service-to-service API для Telegram-бота.

Auth: X-API-Key. Бот не имеет доступа к БД и не является источником
авторизации: он передаёт telegram_user_id, а API сам решает, кем является
этот пользователь и что ему позволено.

Бот не создаёт записи (решение от 28.09.2026): клиентам он напоминает о
визитах и ведёт на сайт записи, мастерам — сообщает о новых, перенесённых и
отменённых записях и показывает записи на день; клиенту — «Мій баланс»
(особовий рахунок, карта лояльности, кешбэк и уровень, абонементы; только просмотр) и
«Нагадування» — свой канал напоминаний (backend/docs/sms-reminders.md).
"""

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.admin.subscriptions import service_names
from app.api.security import verify_bot_api_key
from app.config import Settings, get_settings
from app.models.master import (
    Administrator,
    Client,
    Master,
    ReminderChannel,
    Salon,
    SalonStatus,
    Subscription,
    SubscriptionStatus,
    SubscriptionUnitKind,
)
from app.models.shard import AuditAction, Record, RecordStatus
from app.services import ledger, loyalty, telegram_bot
from app.services.audit import write_audit
from app.services.phones import phone_prefilter, same_phone
from app.tenancy.deps import MasterSession
from app.tenancy.registry import EngineRegistry, SalonNotFound, SalonSuspended
from app.timeutils import day_bounds

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/bot",
    tags=["bot"],
    dependencies=[Depends(verify_bot_api_key)],
)


class IdentifyOut(BaseModel):
    role: str | None  # administrator | master | client | None (незнакомец)
    user_id: uuid.UUID | None
    name: str | None
    salon_ids: list[uuid.UUID] = []


@router.get("/identify", response_model=IdentifyOut)
async def identify(
    telegram_user_id: int,
    master_session: MasterSession,
) -> IdentifyOut:
    """Определяет, кто пишет боту, по telegram_user_id (только Master DB)."""
    admin = await master_session.scalar(
        select(Administrator).where(
            Administrator.telegram_user_id == telegram_user_id,
            Administrator.is_active.is_(True),
        )
    )
    if admin is not None:
        return IdentifyOut(
            role="administrator",
            user_id=admin.id,
            name=admin.full_name,
            salon_ids=[s.id for s in admin.active_salons],
        )

    master = await master_session.scalar(
        select(Master).where(
            Master.telegram_user_id == telegram_user_id, Master.is_active.is_(True)
        )
    )
    if master is not None:
        return IdentifyOut(
            role="master",
            user_id=master.id,
            name=master.full_name,
            salon_ids=[s.id for s in master.active_salons],
        )

    client = await master_session.scalar(
        select(Client).where(
            Client.telegram_user_id == telegram_user_id, Client.is_active.is_(True)
        )
    )
    if client is not None:
        return IdentifyOut(role="client", user_id=client.id, name=client.full_name)

    return IdentifyOut(role=None, user_id=None, name=None)


class LinkTelegramRequest(BaseModel):
    phone: str
    telegram_user_id: int


@router.post("/link-telegram", response_model=IdentifyOut)
async def link_telegram(
    body: LinkTelegramRequest,
    master_session: MasterSession,
) -> IdentifyOut:
    """Привязывает Telegram по телефону из контакта (бот проверяет, что контакт свой).

    Привязываются все совпадения — администратор, мастер, клиент: мастер,
    который сам записывается как клиент, получает и уведомления мастера, и
    напоминания. Ответ — как у /identify (старшая роль).
    """
    models: list[type[Administrator | Master | Client]] = [Administrator, Master, Client]
    for model in models:
        candidates = cast(
            list[Administrator | Master | Client],
            list(
                await master_session.scalars(
                    select(model).where(
                        model.is_active.is_(True), phone_prefilter(model.phone, body.phone)
                    )
                )
            ),
        )
        for person in candidates:
            if not same_phone(person.phone, body.phone):
                continue
            if person.telegram_user_id not in (None, body.telegram_user_id):
                logger.info("%s %s уже привязан к другому Telegram", model.__name__, person.id)
                continue
            # Telegram-аккаунт мог быть привязан к другой записи этой таблицы
            try:
                async with master_session.begin_nested():
                    person.telegram_user_id = body.telegram_user_id
            except IntegrityError:
                logger.warning("Telegram %s уже привязан в %s", body.telegram_user_id, model)
    await master_session.flush()
    return await identify(body.telegram_user_id, master_session)


class LinkCodeRequest(BaseModel):
    code: str = Field(max_length=64)
    telegram_user_id: int


@router.post("/link-telegram-code", response_model=IdentifyOut)
async def link_telegram_code(
    body: LinkCodeRequest, request: Request, master_session: MasterSession
) -> IdentifyOut:
    """Привязка сотрудника по одноразовой ссылке из профиля CRM (start=link_<код>).

    Код одноразовый: используется сразу, повтор — 404. Этот Telegram, привязанный
    к другому сотруднику той же таблицы, от него отвязывается.
    """
    try:
        owner = await request.app.state.redis.getdel(telegram_bot.link_key(body.code))
    except RedisError:
        raise HTTPException(503, "Спробуйте пізніше") from None
    if not owner:
        raise HTTPException(404, "Посилання недійсне або прострочене")
    role, _, raw_id = str(owner).partition(":")
    person_id = uuid.UUID(raw_id)
    person: Administrator | Master | None
    previous: Administrator | Master | None
    if role == "administrator":
        person = await master_session.get(Administrator, person_id)
        previous = await master_session.scalar(
            select(Administrator).where(Administrator.telegram_user_id == body.telegram_user_id)
        )
    else:
        person = await master_session.get(Master, person_id)
        previous = await master_session.scalar(
            select(Master).where(Master.telegram_user_id == body.telegram_user_id)
        )
    if person is None or not person.is_active:
        raise HTTPException(404, "Обліковий запис недоступний")
    if previous is not None and previous.id != person.id:
        logger.info("Telegram перенесено з %s на %s (%s)", previous.id, person.id, role)
        previous.telegram_user_id = None
        await master_session.flush()
    person.telegram_user_id = body.telegram_user_id
    await master_session.flush()
    return await identify(body.telegram_user_id, master_session)


class BotConfigOut(BaseModel):
    token: str | None
    username: str | None


@router.get("/config", response_model=BotConfigOut)
async def bot_config(master_session: MasterSession) -> BotConfigOut:
    """Токен бота для процесса aiogram: из CRM, иначе из окружения (он сам себе fallback)."""
    config = await telegram_bot.effective(master_session)
    if config is None:
        return BotConfigOut(token=None, username=None)
    return BotConfigOut(token=config.token, username=config.username)


@router.post("/clients/link-telegram", response_model=IdentifyOut, deprecated=True)
async def link_client_telegram(
    body: LinkTelegramRequest,
    master_session: MasterSession,
) -> IdentifyOut:
    """Устарело: используйте POST /api/bot/link-telegram."""
    return await link_telegram(body, master_session)


class SalonLinkOut(BaseModel):
    id: uuid.UUID
    name: str
    booking_url: str


@router.get("/salons", response_model=list[SalonLinkOut])
async def list_salons(
    master_session: MasterSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[SalonLinkOut]:
    """Активные салоны со ссылками на сайт записи — бот ведёт туда клиентов."""
    salons = await master_session.scalars(
        select(Salon).where(Salon.status == SalonStatus.ACTIVE).order_by(Salon.name)
    )
    return [
        SalonLinkOut(id=s.id, name=s.name, booking_url=settings.booking_url(s.slug)) for s in salons
    ]


class MasterRecordOut(BaseModel):
    id: uuid.UUID
    start_at: datetime
    end_at: datetime
    status: RecordStatus
    # null — запись без клиента
    client_name: str | None
    client_phone: str | None
    visitor_name: str | None
    services: list[str]
    comment: str | None


class SalonRecordsOut(BaseModel):
    salon_id: uuid.UUID
    salon_name: str
    records: list[MasterRecordOut]


class MasterDayOut(BaseModel):
    date: date
    master_name: str
    salons: list[SalonRecordsOut]


@router.get("/masters/records", response_model=MasterDayOut)
async def master_records(
    telegram_user_id: int,
    day: date,
    master_session: MasterSession,
    request: Request,
) -> MasterDayOut:
    """Записи мастера на дату (по Киеву) во всех его салонах, кроме отменённых."""
    master = await master_session.scalar(
        select(Master).where(
            Master.telegram_user_id == telegram_user_id, Master.is_active.is_(True)
        )
    )
    if master is None:
        raise HTTPException(404, "Майстра не знайдено")

    registry: EngineRegistry = request.app.state.engine_registry
    start, end = day_bounds(day)
    salons: list[SalonRecordsOut] = []
    for salon in master.active_salons:
        try:
            factory = await registry.get_sessionmaker(salon.id)
        except (SalonNotFound, SalonSuspended):
            continue
        async with factory() as tenant_session:
            records = list(
                await tenant_session.scalars(
                    select(Record)
                    .where(
                        Record.master_id == master.id,
                        Record.start_at >= start,
                        Record.start_at < end,
                        Record.status != RecordStatus.CANCELLED,
                    )
                    .order_by(Record.start_at)
                )
            )
            salons.append(
                SalonRecordsOut(
                    salon_id=salon.id,
                    salon_name=salon.name,
                    records=[
                        MasterRecordOut(
                            id=r.id,
                            start_at=r.start_at,
                            end_at=r.end_at,
                            status=r.status,
                            client_name=r.client_name,
                            client_phone=r.client_phone,
                            visitor_name=r.visitor_name,
                            services=[s.name for s in r.services],
                            comment=r.comment,
                        )
                        for r in records
                    ],
                )
            )
    return MasterDayOut(date=day, master_name=master.full_name, salons=salons)


# --- Мій баланс (loyalty-accounts.md, раздел 11) ------------------------------


class LoyaltyCardInfo(BaseModel):
    number: str
    card_type: str
    cashback: Decimal
    level_name: str | None
    discount_percent: Decimal
    discount_fixed: Decimal


class SubscriptionServiceInfo(BaseModel):
    # null — название недоступно (услугу удалили, салон недоступен)
    name: str | None
    salon_name: str | None
    # Остаток на эту услугу; при общем балансе — общий остаток абонемента
    balance: int


class SubscriptionInfo(BaseModel):
    name: str
    status: SubscriptionStatus  # pending | active | frozen
    unit_kind: SubscriptionUnitKind  # visits | minutes
    # shared — общий остаток на все услуги; separate — у каждой услуги свой
    shared: bool
    balance: int
    services: list[SubscriptionServiceInfo]
    # «Діє до»; null — бессрочный или ещё не активирован (pending)
    expires_at: datetime | None
    # Заморожен до (авторазморозка); null — без лимита
    freeze_until: datetime | None


class ClientLoyaltyOut(BaseModel):
    client_name: str
    # Особовий рахунок: > 0 — депозит, < 0 — борг
    account_balance: Decimal
    card: LoyaltyCardInfo | None
    # Действующие абонементы (subscriptions.md, раздел 9): активные, ожидающие, замороженные
    subscriptions: list[SubscriptionInfo] = []


# Какие абонементы показывает бот
BOT_SUBSCRIPTION_STATUSES = (
    SubscriptionStatus.ACTIVE,
    SubscriptionStatus.PENDING,
    SubscriptionStatus.FROZEN,
)


async def _client_subscriptions(
    request: Request, master_session: MasterSession, client_id: uuid.UUID
) -> list[SubscriptionInfo]:
    items = list(
        await master_session.scalars(
            select(Subscription)
            .where(
                Subscription.client_id == client_id,
                Subscription.status.in_(BOT_SUBSCRIPTION_STATUSES),
            )
            .order_by(Subscription.created_at)
        )
    )
    pairs = {(s.salon_id, s.service_id) for item in items for s in item.services}
    names = await service_names(request, pairs) if pairs else {}
    salon_ids = {salon for salon, _ in pairs}
    salons = (
        dict(
            (
                await master_session.execute(
                    select(Salon.id, Salon.name).where(Salon.id.in_(salon_ids))
                )
            )
            .tuples()
            .all()
        )
        if salon_ids
        else {}
    )
    result = []
    for item in items:
        services = []
        for s in item.services:
            basket = next(b for b in item.balances if b.matches(s.salon_id, s.service_id))
            services.append(
                SubscriptionServiceInfo(
                    name=names.get((s.salon_id, s.service_id)),
                    salon_name=salons.get(s.salon_id),
                    balance=basket.balance,
                )
            )
        result.append(
            SubscriptionInfo(
                name=item.name,
                status=item.status,
                unit_kind=item.unit_kind,
                shared=all(b.service_id is None for b in item.balances),
                balance=sum(b.balance for b in item.balances),
                services=services,
                expires_at=item.expires_at,
                freeze_until=(
                    item.freeze_until if item.status == SubscriptionStatus.FROZEN else None
                ),
            )
        )
    return result


@router.get("/clients/by-telegram/{tg_user_id}/loyalty", response_model=ClientLoyaltyOut)
async def client_loyalty(
    tg_user_id: int, request: Request, master_session: MasterSession
) -> ClientLoyaltyOut:
    """Баланс счёта, карта, кешбэк, уровень и абонементы клиента — только просмотр.

    404 — клиента нет.
    """
    client = await master_session.scalar(
        select(Client).where(Client.telegram_user_id == tg_user_id, Client.is_active.is_(True))
    )
    if client is None:
        raise HTTPException(404, "Клієнта не знайдено")

    def build(session: Session) -> ClientLoyaltyOut:
        account = ledger.find_money_account(session, client.id)
        card = loyalty.active_card(session, client.id)
        info = None
        if card is not None:
            cashback = loyalty.cashback_account(session, card.id)
            level = loyalty.level_state(card).current
            info = LoyaltyCardInfo(
                number=card.number,
                card_type=card.card_type.name,
                cashback=cashback.balance if cashback else Decimal(0),
                level_name=level.name if level else None,
                discount_percent=level.discount_percent if level else Decimal(0),
                discount_fixed=level.discount_fixed if level else Decimal(0),
            )
        return ClientLoyaltyOut(
            client_name=client.full_name,
            account_balance=account.balance if account else Decimal(0),
            card=info,
        )

    out = await master_session.run_sync(build)
    out.subscriptions = await _client_subscriptions(request, master_session, client.id)
    return out


# --- Нагадування (sms-reminders.md, разделы 8–10) -----------------------------

BOT_AUTHOR = "клієнт (бот)"


class ClientRemindersOut(BaseModel):
    # auto бот показывает как Telegram (клиент в боте — значит, бот подключён)
    channel: ReminderChannel


class ClientRemindersIn(BaseModel):
    channel: ReminderChannel


async def _bot_client(master_session: MasterSession, tg_user_id: int) -> Client:
    client = await master_session.scalar(
        select(Client).where(Client.telegram_user_id == tg_user_id, Client.is_active.is_(True))
    )
    if client is None:
        raise HTTPException(404, "Клієнта не знайдено")
    return client


@router.get("/clients/by-telegram/{tg_user_id}/reminders", response_model=ClientRemindersOut)
async def client_reminders(tg_user_id: int, master_session: MasterSession) -> ClientRemindersOut:
    """Текущий канал напоминаний клиента. 404 — клиента с таким Telegram нет."""
    client = await _bot_client(master_session, tg_user_id)
    return ClientRemindersOut(channel=client.reminder_channel)


@router.put("/clients/by-telegram/{tg_user_id}/reminders", response_model=ClientRemindersOut)
async def set_client_reminders(
    tg_user_id: int,
    body: ClientRemindersIn,
    master_session: MasterSession,
    request: Request,
) -> ClientRemindersOut:
    """Клиент меняет свой канал — только свой: клиент определяется по telegram_user_id.

    В журнал изменений — с автором «клієнт (бот)» в каждом активном салоне, где у
    клиента есть записи (клиент общий для сети, у бота нет текущего салона).
    """
    client = await _bot_client(master_session, tg_user_id)
    old = client.reminder_channel
    if body.channel == old:
        return ClientRemindersOut(channel=old)
    client.reminder_channel = body.channel
    await master_session.flush()
    await _audit_bot_change(request, master_session, client, old, body.channel)
    return ClientRemindersOut(channel=body.channel)


async def _audit_bot_change(
    request: Request,
    master_session: MasterSession,
    client: Client,
    old: ReminderChannel,
    new: ReminderChannel,
) -> None:
    registry: EngineRegistry = request.app.state.engine_registry
    salon_ids = list(
        await master_session.scalars(select(Salon.id).where(Salon.status == SalonStatus.ACTIVE))
    )
    for salon_id in salon_ids:
        try:
            factory = await registry.get_sessionmaker(salon_id)
            async with factory() as tenant_session:
                has_records = await tenant_session.scalar(
                    select(Record.id).where(Record.client_id == client.id).limit(1)
                )
                if has_records is None:
                    continue
                write_audit(
                    tenant_session,
                    entity="client",
                    entity_id=client.id,
                    entity_name=client.full_name,
                    action=AuditAction.UPDATED,
                    author_name=BOT_AUTHOR,
                    details={"reminder_channel": [old.value, new.value]},
                )
                await tenant_session.commit()
        except (SalonNotFound, SalonSuspended, SQLAlchemyError, OSError):
            # Канал уже сменён; журнал недоступного салона — не повод отказать клиенту
            logger.warning("Салон %s: зміну каналу клієнта %s не записано", salon_id, client.id)
