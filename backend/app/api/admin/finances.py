"""Финансы: дашборд, операции, документы, чеки, способы оплаты, кассы, категории расходов.

Раздел — только суперюзер (ACCESS.md), кроме продажи без записи
(POST /finances/receipts): её проводит и администратор, как оплату визита
через POST /records/{id}/payment (loyalty-accounts.md, раздел 15).
"""

import io
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import Field
from sqlalchemy import Select, case, func, literal, select, union_all, update

from app.api.admin.certificates import CertificateSaleIn
from app.api.admin.deps import CurrentAuthor
from app.api.admin.inventory import ProductSaleIn
from app.api.admin.subscriptions import SubscriptionSaleIn
from app.api.schemas import ApiModel, Envelope, PersonRef, page_meta
from app.api.security import require_admin, require_superuser
from app.models.master import AccountKind, Client, ClientAccount
from app.models.shard import (
    SYSTEM_METHOD_TYPES,
    AuditAction,
    AuditLog,
    CashRegister,
    CommissionPayer,
    CommissionType,
    DiscountSource,
    DocumentContentType,
    DocumentStatus,
    DocumentType,
    ExpenseCategory,
    FinanceDocument,
    FinanceOperation,
    OperationStatus,
    OperationType,
    PaymentMethod,
    PaymentMethodType,
    ProductSaleMode,
    ProductUnit,
    Receipt,
    ReceiptCertificateLine,
    ReceiptProductLine,
    ReceiptSource,
    ReceiptStatus,
    ReceiptSubscriptionLine,
    Record,
    RecordService,
    RecordStatus,
)
from app.services import certificates as certificates_service
from app.services import product_sales as product_sales_service
from app.services import subscriptions as subscriptions_service
from app.services import visits as visits_service
from app.services.audit import diff_fields, write_audit
from app.services.text import uk_sort_key
from app.tenancy.deps import MasterSession, SalonId, TenantSession
from app.timeutils import SALON_TZ_NAME, LocalDatetime, to_local

# Фильтры «по співробітнику» (мастер записи) и «по локації» (локация кассы).
# Операции и чеки без записи под фильтр по мастеру не попадают.
MasterFilter = Annotated[uuid.UUID | None, Query(alias="masterId")]
LocationFilter = Annotated[str | None, Query()]


def _master_records(master_id: uuid.UUID) -> Select[tuple[uuid.UUID]]:
    return select(Record.id).where(Record.master_id == master_id)


def _location_registers(location: str) -> Select[tuple[uuid.UUID]]:
    return select(CashRegister.id).where(CashRegister.location == location)


OPERATION_TYPE_NAMES = {
    OperationType.INCOME: "Прихід",
    OperationType.EXPENSE: "Видаток",
    OperationType.TRANSFER: "Переказ",
}


def _operation_title(op: FinanceOperation) -> str:
    return f"Операція: {OPERATION_TYPE_NAMES.get(op.type, op.type.value)} {op.amount} ₴"


router = APIRouter(prefix="/finances", tags=["finances"], dependencies=[Depends(require_superuser)])
# Продажа без записи — администратору (раздел 15 спецификации лояльности)
sales_router = APIRouter(
    prefix="/finances", tags=["finances"], dependencies=[Depends(require_admin)]
)


# --- Дашборд ----------------------------------------------------------------


class DayAmount(ApiModel):
    date: str
    amount: Decimal


class CategoryAmount(ApiModel):
    category: str
    amount: Decimal


class PaymentSplitItem(ApiModel):
    method_type: PaymentMethodType
    amount: Decimal
    share: float


class TopService(ApiModel):
    name: str
    revenue: Decimal
    count: int


class DashboardOut(ApiModel):
    total_revenue: Decimal
    total_expenses: Decimal
    net_income: Decimal
    revenue_by_day: list[DayAmount]
    expenses_by_category: list[CategoryAmount]
    payment_split: list[PaymentSplitItem]
    top_services: list[TopService]


@router.get("/dashboard", response_model=Envelope[DashboardOut])
async def dashboard(
    tenant_session: TenantSession,
    date_from: Annotated[LocalDatetime, Query(alias="dateFrom")],
    date_to: Annotated[LocalDatetime, Query(alias="dateTo")],
    master_id: MasterFilter = None,
    location: LocationFilter = None,
) -> Envelope[DashboardOut]:
    ops_query = select(FinanceOperation).where(
        FinanceOperation.alive(),
        FinanceOperation.status == OperationStatus.COMPLETED,
        FinanceOperation.date >= date_from,
        FinanceOperation.date < date_to,
    )
    receipt_filters = [
        Receipt.status != ReceiptStatus.CANCELLED,
        Receipt.date >= date_from,
        Receipt.date < date_to,
    ]
    if master_id is not None:
        # Продажа товара в визите — не выручка мастера (product-sales.md, решение 9)
        ops_query = ops_query.where(
            FinanceOperation.record_id.in_(_master_records(master_id)),
            FinanceOperation.category.is_distinct_from("sales"),
        )
        receipt_filters.append(Receipt.record_id.in_(_master_records(master_id)))
    if location:
        ops_query = ops_query.where(
            FinanceOperation.cash_register_id.in_(_location_registers(location))
        )
        receipt_filters.append(Receipt.cash_register_id.in_(_location_registers(location)))
    completed_ops = ops_query.subquery()
    revenue, expenses = (
        await tenant_session.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (completed_ops.c.type == OperationType.INCOME, completed_ops.c.amount),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (completed_ops.c.type == OperationType.EXPENSE, completed_ops.c.amount),
                            else_=0,
                        )
                    ),
                    0,
                ),
            )
        )
    ).one()

    day_expr = func.date_trunc("day", func.timezone(SALON_TZ_NAME, completed_ops.c.date)).label(
        "day"
    )
    by_day = await tenant_session.execute(
        select(day_expr, func.sum(completed_ops.c.amount))
        .where(completed_ops.c.type == OperationType.INCOME)
        .group_by(day_expr)
        .order_by(day_expr)
    )
    by_category = await tenant_session.execute(
        select(
            func.coalesce(completed_ops.c.category, "прочее"),
            func.sum(completed_ops.c.amount),
        )
        .where(completed_ops.c.type == OperationType.EXPENSE)
        .group_by(completed_ops.c.category)
        .order_by(func.sum(completed_ops.c.amount).desc())
    )

    # Разбивка по типам оплат — из чеков (актуальные, не отменённые)
    from app.models.shard import ReceiptPayment

    split_rows = (
        await tenant_session.execute(
            select(PaymentMethod.type, func.sum(ReceiptPayment.amount))
            .join(ReceiptPayment, ReceiptPayment.payment_method_id == PaymentMethod.id)
            .join(Receipt, Receipt.id == ReceiptPayment.receipt_id)
            .where(*receipt_filters)
            .group_by(PaymentMethod.type)
        )
    ).all()
    split_total = sum((amount for _, amount in split_rows), Decimal(0))

    top_query = (
        select(RecordService.name, func.sum(RecordService.price), func.count())
        .join(Record, Record.id == RecordService.record_id)
        .where(
            Record.status == RecordStatus.COMPLETED,
            Record.start_at >= date_from,
            Record.start_at < date_to,
        )
    )
    if master_id is not None:
        top_query = top_query.where(Record.master_id == master_id)
    if location:
        # У записи нет кассы — берём записи, оплаченные через кассы этой локации
        top_query = top_query.where(
            Record.id.in_(
                select(Receipt.record_id).where(
                    Receipt.status != ReceiptStatus.CANCELLED,
                    Receipt.cash_register_id.in_(_location_registers(location)),
                )
            )
        )
    top = await tenant_session.execute(
        top_query.group_by(RecordService.name)
        .order_by(func.sum(RecordService.price).desc())
        .limit(10)
    )

    return Envelope(
        data=DashboardOut(
            total_revenue=revenue,
            total_expenses=expenses,
            net_income=revenue - expenses,
            revenue_by_day=[DayAmount(date=d.strftime("%Y-%m-%d"), amount=a) for d, a in by_day],
            expenses_by_category=[CategoryAmount(category=c, amount=a) for c, a in by_category],
            payment_split=[
                PaymentSplitItem(
                    method_type=t,
                    amount=a,
                    share=round(float(a / split_total), 4) if split_total else 0.0,
                )
                for t, a in split_rows
            ],
            top_services=[TopService(name=n, revenue=r, count=c) for n, r, c in top],
        )
    )


# --- Залишки на рахунках клієнтів ------------------------------------------


class ClientBalanceItem(ApiModel):
    client_id: uuid.UUID
    name: str
    phone: str
    is_active: bool
    balance: Decimal


class ClientBalancesOut(ApiModel):
    total_deposits: Decimal
    total_debts: Decimal
    depositors_count: int
    debtors_count: int
    items: list[ClientBalanceItem]


@router.get("/client-balances", response_model=Envelope[ClientBalancesOut])
async def client_balances(
    master_session: MasterSession,
    kind: Annotated[str | None, Query(pattern="^(debt|deposit)$")] = None,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=200)] = 50,
) -> Envelope[ClientBalancesOut]:
    """Особові рахунки по всей сети: суммы депозитов и долгов, список ненулевых балансов.

    Удалённые клиенты тоже входят: счёт при удалении клиента сохраняется.
    """
    money = ClientAccount.kind == AccountKind.MONEY
    deposits, debts, depositors, debtors = (
        await master_session.execute(
            select(
                func.coalesce(func.sum(ClientAccount.balance).filter(ClientAccount.balance > 0), 0),
                func.coalesce(
                    func.sum(-ClientAccount.balance).filter(ClientAccount.balance < 0), 0
                ),
                func.count().filter(ClientAccount.balance > 0),
                func.count().filter(ClientAccount.balance < 0),
            ).where(money)
        )
    ).one()

    query = (
        select(Client, ClientAccount.balance)
        .join(ClientAccount, ClientAccount.client_id == Client.id)
        .where(money, ClientAccount.balance != 0)
    )
    if kind == "debt":
        query = query.where(ClientAccount.balance < 0)
    elif kind == "deposit":
        query = query.where(ClientAccount.balance > 0)
    total = await master_session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await master_session.execute(
        query.order_by(func.abs(ClientAccount.balance).desc(), Client.first_name)
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    return Envelope(
        data=ClientBalancesOut(
            total_deposits=deposits,
            total_debts=debts,
            depositors_count=depositors,
            debtors_count=debtors,
            items=[
                ClientBalanceItem(
                    client_id=c.id,
                    name=c.full_name,
                    phone=c.phone,
                    is_active=c.is_active,
                    balance=balance,
                )
                for c, balance in rows.tuples()
            ],
        ),
        meta=page_meta(page, per_page, total or 0),
    )


# --- Операции ---------------------------------------------------------------


class OperationOut(ApiModel):
    id: uuid.UUID
    type: OperationType
    amount: Decimal
    category: str | None
    description: str | None
    date: datetime
    status: OperationStatus
    payment_method: PersonRef | None
    cash_register: PersonRef | None
    # transfer: cash_register — откуда, target_cash_register — куда
    target_cash_register: PersonRef | None
    client_id: uuid.UUID | None
    record_id: uuid.UUID | None
    receipt_id: uuid.UUID | None
    document_id: uuid.UUID | None
    # Импорт журнала Altegio: контрагент и № документа из файла, пакет импорта
    counterparty: str | None
    document_number: str | None
    import_batch_id: uuid.UUID | None
    author: PersonRef
    created_at: datetime


async def _refs(
    tenant_session, operations: list[FinanceOperation]
) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, str]]:
    method_ids = {o.payment_method_id for o in operations if o.payment_method_id}
    register_ids = {o.cash_register_id for o in operations if o.cash_register_id} | {
        o.target_cash_register_id for o in operations if o.target_cash_register_id
    }
    methods, registers = {}, {}
    if method_ids:
        for m in await tenant_session.scalars(
            select(PaymentMethod).where(PaymentMethod.id.in_(method_ids))
        ):
            methods[m.id] = m.name
    if register_ids:
        for r in await tenant_session.scalars(
            select(CashRegister).where(CashRegister.id.in_(register_ids))
        ):
            registers[r.id] = r.name
    return methods, registers


def _operation_out(op: FinanceOperation, methods: dict, registers: dict) -> OperationOut:
    return OperationOut(
        id=op.id,
        type=op.type,
        amount=op.amount,
        category=op.category,
        description=op.description,
        date=op.date,
        status=op.status,
        payment_method=(
            PersonRef(id=str(op.payment_method_id), name=methods.get(op.payment_method_id))
            if op.payment_method_id
            else None
        ),
        cash_register=(
            PersonRef(id=str(op.cash_register_id), name=registers.get(op.cash_register_id))
            if op.cash_register_id
            else None
        ),
        target_cash_register=(
            PersonRef(
                id=str(op.target_cash_register_id),
                name=registers.get(op.target_cash_register_id),
            )
            if op.target_cash_register_id
            else None
        ),
        client_id=op.client_id,
        record_id=op.record_id,
        receipt_id=op.receipt_id,
        document_id=op.document_id,
        counterparty=op.counterparty,
        document_number=op.document_number,
        import_batch_id=op.import_batch_id,
        author=PersonRef(id=str(op.author_id) if op.author_id else None, name=op.author_name),
        created_at=op.created_at,
    )


@router.get("/operations", response_model=Envelope[list[OperationOut]])
async def list_operations(
    tenant_session: TenantSession,
    op_type: Annotated[OperationType | None, Query(alias="type")] = None,
    category: str | None = None,
    cash_register_id: Annotated[uuid.UUID | None, Query(alias="cashRegisterId")] = None,
    payment_method_id: Annotated[uuid.UUID | None, Query(alias="paymentMethodId")] = None,
    date_from: Annotated[LocalDatetime | None, Query(alias="dateFrom")] = None,
    date_to: Annotated[LocalDatetime | None, Query(alias="dateTo")] = None,
    master_id: MasterFilter = None,
    location: LocationFilter = None,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=200)] = 50,
) -> Envelope[list[OperationOut]]:
    query = select(FinanceOperation).where(FinanceOperation.alive())
    if master_id is not None:
        query = query.where(FinanceOperation.record_id.in_(_master_records(master_id)))
    if location:
        located = _location_registers(location)
        query = query.where(
            FinanceOperation.cash_register_id.in_(located)
            | FinanceOperation.target_cash_register_id.in_(located)
        )
    if op_type is not None:
        query = query.where(FinanceOperation.type == op_type)
    if category:
        query = query.where(FinanceOperation.category == category)
    if cash_register_id is not None:
        # Перевод виден в обеих кассах
        query = query.where(
            (FinanceOperation.cash_register_id == cash_register_id)
            | (FinanceOperation.target_cash_register_id == cash_register_id)
        )
    if payment_method_id is not None:
        query = query.where(FinanceOperation.payment_method_id == payment_method_id)
    if date_from is not None:
        query = query.where(FinanceOperation.date >= date_from)
    if date_to is not None:
        query = query.where(FinanceOperation.date < date_to)

    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    operations = list(
        await tenant_session.scalars(
            query.order_by(FinanceOperation.date.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
    )
    methods, registers = await _refs(tenant_session, operations)
    return Envelope(
        data=[_operation_out(o, methods, registers) for o in operations],
        meta=page_meta(page, per_page, total or 0),
    )


class OperationCreateIn(ApiModel):
    type: OperationType
    amount: Decimal = Field(gt=0)
    category: str | None = None
    description: str | None = None
    date: LocalDatetime
    payment_method_id: uuid.UUID | None = None
    cash_register_id: uuid.UUID | None = None
    # Обязательна для transfer, для остальных типов запрещена
    target_cash_register_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None


async def _expense_category_name(tenant_session, name: str | None) -> str | None:
    """Категория расхода — только из справочника; возвращает каноническое написание."""
    if name is None or not name.strip():
        return None
    canonical = await tenant_session.scalar(
        select(ExpenseCategory.name).where(func.lower(ExpenseCategory.name) == name.strip().lower())
    )
    if canonical is None:
        raise HTTPException(422, f"Категорії витрат «{name.strip()}» немає в довіднику")
    return canonical


@router.post(
    "/operations", response_model=Envelope[OperationOut], status_code=status.HTTP_201_CREATED
)
async def create_operation(
    body: OperationCreateIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[OperationOut]:
    if body.type == OperationType.TRANSFER:
        if body.cash_register_id is None or body.target_cash_register_id is None:
            raise HTTPException(422, "Для переказу вкажіть касу-відправника і касу-отримувача")
        if body.cash_register_id == body.target_cash_register_id:
            raise HTTPException(422, "Каса-відправник і каса-отримувач мають відрізнятися")
        await _active_register(tenant_session, body.target_cash_register_id)
    elif body.target_cash_register_id is not None:
        raise HTTPException(422, "Каса-отримувач вказується лише для переказу")
    if body.cash_register_id is not None:
        await _active_register(tenant_session, body.cash_register_id)
    data = body.model_dump(by_alias=False)
    if body.type == OperationType.EXPENSE:
        data["category"] = await _expense_category_name(tenant_session, body.category)
    op = FinanceOperation(**data, author_id=author.id, author_name=author.name)
    tenant_session.add(op)
    await tenant_session.flush()
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=op.id,
        entity_name=_operation_title(op),
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    methods, registers = await _refs(tenant_session, [op])
    return Envelope(data=_operation_out(op, methods, registers))


class OperationPatchIn(ApiModel):
    amount: Decimal | None = Field(default=None, gt=0)
    category: str | None = None
    description: str | None = None
    date: LocalDatetime | None = None
    status: OperationStatus | None = None
    # Касса и способ оплаты; null — снять. У перевода обе кассы обязательны и различны.
    payment_method_id: uuid.UUID | None = None
    cash_register_id: uuid.UUID | None = None
    target_cash_register_id: uuid.UUID | None = None


# Ссылки операции в диффе журнала — названиями, а не id: их показывают «Зміни»
# и история операции. Ключи совпадают с полями OperationOut.
_REF_AUDIT_KEYS = {
    "cash_register_id": "cashRegister",
    "target_cash_register_id": "targetCashRegister",
    "payment_method_id": "paymentMethod",
}


async def _alive_operation(tenant_session, operation_id: uuid.UUID) -> FinanceOperation:
    op = await tenant_session.get(FinanceOperation, operation_id)
    if op is None or op.deleted_at is not None:
        raise HTTPException(404, "Операцію не знайдено")
    return op


async def _validate_operation_refs(tenant_session, op: FinanceOperation, updates: dict) -> None:
    """Касса и способ оплаты после правки; новые значения проверяются, старые — нет."""
    register_id = updates.get("cash_register_id", op.cash_register_id)
    target_id = updates.get("target_cash_register_id", op.target_cash_register_id)
    if op.type == OperationType.TRANSFER:
        if register_id is None or target_id is None:
            raise HTTPException(422, "Для переказу вкажіть касу-відправника і касу-отримувача")
        if register_id == target_id:
            raise HTTPException(422, "Каса-відправник і каса-отримувач мають відрізнятися")
    elif target_id is not None:
        raise HTTPException(422, "Каса-отримувач вказується лише для переказу")
    for field in ("cash_register_id", "target_cash_register_id"):
        value = updates.get(field)
        if value is not None and value != getattr(op, field):
            await _active_register(tenant_session, value)
    method_id = updates.get("payment_method_id")
    if (
        method_id is not None
        and method_id != op.payment_method_id
        and await tenant_session.get(PaymentMethod, method_id) is None
    ):
        raise HTTPException(422, "Спосіб оплати не знайдено")


async def _ref_changes(
    tenant_session, op: FinanceOperation, refs: dict[str, uuid.UUID | None]
) -> dict[str, list[str | None]]:
    """Дифф кассы/способа оплаты названиями: {"cashRegister": [было, стало]}."""
    ids = {getattr(op, f) for f in refs} | set(refs.values())
    ids.discard(None)
    names: dict[uuid.UUID, str] = {}
    if ids:
        for model in (CashRegister, PaymentMethod):
            for ref in await tenant_session.scalars(select(model).where(model.id.in_(ids))):
                names[ref.id] = ref.name
    return {
        _REF_AUDIT_KEYS[field]: [
            names.get(old) if (old := getattr(op, field)) else None,
            names.get(new) if new else None,
        ]
        for field, new in refs.items()
    }


@router.patch("/operations/{operation_id}", response_model=Envelope[OperationOut])
async def patch_operation(
    operation_id: uuid.UUID,
    body: OperationPatchIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[OperationOut]:
    op = await _alive_operation(tenant_session, operation_id)
    updates = body.model_dump(exclude_unset=True, by_alias=False)
    if op.type == OperationType.EXPENSE and "category" in updates:
        updates["category"] = await _expense_category_name(tenant_session, updates["category"])
    await _validate_operation_refs(tenant_session, op, updates)

    plain = {k: v for k, v in updates.items() if k not in _REF_AUDIT_KEYS}
    refs = {k: v for k, v in updates.items() if k in _REF_AUDIT_KEYS and v != getattr(op, k)}
    changes = diff_fields(op, plain) | await _ref_changes(tenant_session, op, refs)
    for field, value in updates.items():
        setattr(op, field, value)
    if changes:
        write_audit(
            tenant_session,
            entity="finance",
            entity_id=op.id,
            entity_name=_operation_title(op),
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    methods, registers = await _refs(tenant_session, [op])
    return Envelope(data=_operation_out(op, methods, registers))


@router.delete("/operations/{operation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_operation(
    operation_id: uuid.UUID,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> None:
    """Мягкое удаление: операция уходит из списков, балансов касс, дашборда и выгрузок.

    Связанный чек (оплата визита, продажа) не меняется — его сумма и статус
    остаются прежними; отменить чек целиком — POST /receipts/{id}/cancel.
    """
    op = await _alive_operation(tenant_session, operation_id)
    op.deleted_at = datetime.now(UTC)
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=op.id,
        entity_name=_operation_title(op),
        action=AuditAction.DELETED,
        author_id=author.id,
        author_name=author.name,
    )


class OperationHistoryItem(ApiModel):
    """Шаг истории операции: кто и когда, и какой операция стала после шага."""

    id: str
    at: datetime
    action: AuditAction
    author: PersonRef
    type: OperationType
    amount: Decimal
    cash_register: str | None
    # Только перевод: касса-получатель
    target_cash_register: str | None
    # Дифф шага {"поле": [было, стало]}; у создания и удаления — null
    changes: dict[str, Any] | None


@router.get(
    "/operations/{operation_id}/history",
    response_model=Envelope[list[OperationHistoryItem]],
)
async def operation_history(
    operation_id: uuid.UUID,
    tenant_session: TenantSession,
) -> Envelope[list[OperationHistoryItem]]:
    """История операции из audit_log, новые шаги сверху; есть и у удалённой операции.

    Состояние после каждого шага восстанавливается от текущего назад по диффам:
    сумма и кассы меняются только через PATCH, а он пишет их в журнал.
    У операций из чека и импорта Altegio своей записи о создании нет —
    создание подставляется из самой операции.
    """
    op = await tenant_session.get(FinanceOperation, operation_id)
    if op is None:
        raise HTTPException(404, "Операцію не знайдено")
    rows = list(
        await tenant_session.scalars(
            select(AuditLog)
            .where(AuditLog.entity == "finance", AuditLog.entity_id == str(op.id))
            .order_by(AuditLog.created_at.desc(), AuditLog.id)
        )
    )
    _, registers = await _refs(tenant_session, [op])
    state: dict[str, Any] = {
        "amount": op.amount,
        "cashRegister": registers.get(op.cash_register_id) if op.cash_register_id else None,
        "targetCashRegister": (
            registers.get(op.target_cash_register_id) if op.target_cash_register_id else None
        ),
    }

    def step(
        id_: str,
        at: datetime,
        action: AuditAction,
        author: PersonRef,
        changes: dict[str, Any] | None,
    ) -> OperationHistoryItem:
        return OperationHistoryItem(
            id=id_,
            at=at,
            action=action,
            author=author,
            type=op.type,
            amount=Decimal(str(state["amount"])),
            cash_register=state["cashRegister"],
            target_cash_register=state["targetCashRegister"],
            changes=changes,
        )

    items: list[OperationHistoryItem] = []
    for row in rows:
        author = PersonRef(id=str(row.author_id) if row.author_id else None, name=row.author_name)
        items.append(step(str(row.id), row.created_at, row.action, author, row.details))
        # Шаг назад: состояние до этой правки
        for key, change in (row.details or {}).items():
            if key in state and isinstance(change, list) and len(change) == 2:
                state[key] = change[0]
    if not any(r.action == AuditAction.CREATED for r in rows):
        author = PersonRef(id=str(op.author_id) if op.author_id else None, name=op.author_name)
        items.append(step(f"created-{op.id}", op.created_at, AuditAction.CREATED, author, None))
    return Envelope(data=items)


# --- Документы --------------------------------------------------------------


class DocumentOut(ApiModel):
    id: uuid.UUID
    type: DocumentType
    number: str
    date: datetime
    amount: Decimal
    content_type: DocumentContentType
    counterparty: str | None
    comment: str | None
    status: DocumentStatus
    author: PersonRef
    created_at: datetime


def _document_out(d: FinanceDocument) -> DocumentOut:
    return DocumentOut(
        id=d.id,
        type=d.type,
        number=d.number,
        date=d.date,
        amount=d.amount,
        content_type=d.content_type,
        counterparty=d.counterparty,
        comment=d.comment,
        status=d.status,
        author=PersonRef(id=str(d.author_id) if d.author_id else None, name=d.author_name),
        created_at=d.created_at,
    )


@router.get("/documents", response_model=Envelope[list[DocumentOut]])
async def list_documents(
    tenant_session: TenantSession,
    doc_type: Annotated[DocumentType | None, Query(alias="type")] = None,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    date_from: Annotated[LocalDatetime | None, Query(alias="dateFrom")] = None,
    date_to: Annotated[LocalDatetime | None, Query(alias="dateTo")] = None,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=200)] = 50,
) -> Envelope[list[DocumentOut]]:
    query = select(FinanceDocument)
    if doc_type is not None:
        query = query.where(FinanceDocument.type == doc_type)
    if doc_status is not None:
        query = query.where(FinanceDocument.status == doc_status)
    if date_from is not None:
        query = query.where(FinanceDocument.date >= date_from)
    if date_to is not None:
        query = query.where(FinanceDocument.date < date_to)

    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    docs = await tenant_session.scalars(
        query.order_by(FinanceDocument.date.desc()).offset((page - 1) * per_page).limit(per_page)
    )
    return Envelope(
        data=[_document_out(d) for d in docs], meta=page_meta(page, per_page, total or 0)
    )


class DocumentCreateIn(ApiModel):
    type: DocumentType
    number: str = Field(min_length=1, max_length=64)
    date: LocalDatetime
    amount: Decimal = Field(ge=0)
    content_type: DocumentContentType = DocumentContentType.SERVICES
    counterparty: str | None = None
    comment: str | None = None
    status: DocumentStatus = DocumentStatus.DRAFT


@router.post(
    "/documents", response_model=Envelope[DocumentOut], status_code=status.HTTP_201_CREATED
)
async def create_document(
    body: DocumentCreateIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[DocumentOut]:
    exists = await tenant_session.scalar(
        select(FinanceDocument).where(FinanceDocument.number == body.number)
    )
    if exists is not None:
        raise HTTPException(409, "Документ з таким номером уже існує")
    doc = FinanceDocument(
        **body.model_dump(by_alias=False), author_id=author.id, author_name=author.name
    )
    tenant_session.add(doc)
    await tenant_session.flush()
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=doc.id,
        entity_name=f"Документ № {doc.number}",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    return Envelope(data=_document_out(doc))


class DocumentPatchIn(ApiModel):
    date: LocalDatetime | None = None
    amount: Decimal | None = Field(default=None, ge=0)
    content_type: DocumentContentType | None = None
    counterparty: str | None = None
    comment: str | None = None
    status: DocumentStatus | None = None


@router.patch("/documents/{document_id}", response_model=Envelope[DocumentOut])
async def patch_document(
    document_id: uuid.UUID,
    body: DocumentPatchIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[DocumentOut]:
    doc = await tenant_session.get(FinanceDocument, document_id)
    if doc is None:
        raise HTTPException(404, "Документ не знайдено")
    if doc.status == DocumentStatus.CANCELLED:
        raise HTTPException(409, "Скасований документ не можна змінювати")
    updates = body.model_dump(exclude_unset=True, by_alias=False)
    changes = diff_fields(doc, updates)
    for field, value in updates.items():
        setattr(doc, field, value)
    if changes:
        write_audit(
            tenant_session,
            entity="finance",
            entity_id=doc.id,
            entity_name=f"Документ № {doc.number}",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(data=_document_out(doc))


# --- Чеки -------------------------------------------------------------------


class ReceiptPaymentOut(ApiModel):
    method: PersonRef
    method_type: PaymentMethodType | None = None
    amount: Decimal


class ReceiptProductLineOut(ApiModel):
    id: uuid.UUID
    product_id: uuid.UUID
    name: str
    sku: str
    unit: ProductUnit
    mode: ProductSaleMode
    quantity: Decimal
    base_quantity: Decimal
    unit_price: Decimal
    # До скидки и после неё
    amount: Decimal
    paid_amount: Decimal


class ReceiptSubscriptionLineOut(ApiModel):
    id: uuid.UUID
    type_id: uuid.UUID
    name: str
    # Цена типа и сумма после скидки
    amount: Decimal
    paid_amount: Decimal
    # null — выпуск не прошёл (чек без абонемента не записывается, поле — на всякий случай)
    subscription_id: uuid.UUID | None


class ReceiptOut(ApiModel):
    id: uuid.UUID
    number: str
    date: datetime
    # null — чек целиком оплачен со счёта клиента или кешбэком
    cash_register: PersonRef | None
    client: PersonRef | None
    record_id: uuid.UUID | None
    # «Продано» до бонусных услуг и скидки; amount — итог к оплате
    subtotal: Decimal
    discount_amount: Decimal
    discount_source: DiscountSource
    loyalty_card_id: uuid.UUID | None
    amount: Decimal
    # Товары в amount и строки товаров
    products_amount: Decimal
    products: list[ReceiptProductLineOut]
    # Проданные абонементы (subscriptions.md, раздел 5)
    subscriptions: list[ReceiptSubscriptionLineOut]
    payments: list[ReceiptPaymentOut]
    status: ReceiptStatus
    source: ReceiptSource
    author: PersonRef


async def _receipt_out(tenant_session, receipt: Receipt) -> ReceiptOut:
    register = (
        await tenant_session.get(CashRegister, receipt.cash_register_id)
        if receipt.cash_register_id
        else None
    )
    payments = []
    for p in receipt.payments:
        method = await tenant_session.get(PaymentMethod, p.payment_method_id)
        payments.append(
            ReceiptPaymentOut(
                method=PersonRef(id=str(p.payment_method_id), name=method.name if method else None),
                method_type=method.type if method else None,
                amount=p.amount,
            )
        )
    products = await tenant_session.scalars(
        select(ReceiptProductLine)
        .where(ReceiptProductLine.receipt_id == receipt.id)
        .order_by(ReceiptProductLine.name, ReceiptProductLine.mode)
    )
    sold_subscriptions = await tenant_session.scalars(
        select(ReceiptSubscriptionLine)
        .where(ReceiptSubscriptionLine.receipt_id == receipt.id)
        .order_by(ReceiptSubscriptionLine.created_at, ReceiptSubscriptionLine.name)
    )
    return ReceiptOut(
        id=receipt.id,
        number=receipt.number,
        date=receipt.date,
        cash_register=(
            PersonRef(id=str(receipt.cash_register_id), name=register.name if register else None)
            if receipt.cash_register_id
            else None
        ),
        client=(
            PersonRef(
                id=str(receipt.client_id) if receipt.client_id else None,
                name=receipt.client_name,
            )
            if receipt.client_id or receipt.client_name
            else None
        ),
        record_id=receipt.record_id,
        subtotal=receipt.subtotal if receipt.subtotal is not None else receipt.amount,
        discount_amount=receipt.discount_amount,
        discount_source=receipt.discount_source,
        loyalty_card_id=receipt.loyalty_card_id,
        amount=receipt.amount,
        products_amount=receipt.products_amount,
        products=[
            ReceiptProductLineOut(
                id=line.id,
                product_id=line.product_id,
                name=line.name,
                sku=line.sku,
                unit=line.unit,
                mode=line.mode,
                quantity=line.quantity,
                base_quantity=line.base_quantity,
                unit_price=line.unit_price,
                amount=line.amount,
                paid_amount=line.paid_amount,
            )
            for line in products
        ],
        subscriptions=[
            ReceiptSubscriptionLineOut.model_validate(line) for line in sold_subscriptions
        ],
        payments=payments,
        status=receipt.status,
        source=receipt.source,
        author=PersonRef(
            id=str(receipt.author_id) if receipt.author_id else None,
            name=receipt.author_name,
        ),
    )


@router.get("/receipts", response_model=Envelope[list[ReceiptOut]])
async def list_receipts(
    tenant_session: TenantSession,
    receipt_status: Annotated[ReceiptStatus | None, Query(alias="status")] = None,
    date_from: Annotated[LocalDatetime | None, Query(alias="dateFrom")] = None,
    date_to: Annotated[LocalDatetime | None, Query(alias="dateTo")] = None,
    master_id: MasterFilter = None,
    location: LocationFilter = None,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=200)] = 50,
) -> Envelope[list[ReceiptOut]]:
    query = select(Receipt)
    if master_id is not None:
        query = query.where(Receipt.record_id.in_(_master_records(master_id)))
    if location:
        query = query.where(Receipt.cash_register_id.in_(_location_registers(location)))
    if receipt_status is not None:
        query = query.where(Receipt.status == receipt_status)
    if date_from is not None:
        query = query.where(Receipt.date >= date_from)
    if date_to is not None:
        query = query.where(Receipt.date < date_to)

    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    receipts = await tenant_session.scalars(
        query.order_by(Receipt.date.desc()).offset((page - 1) * per_page).limit(per_page)
    )
    return Envelope(
        data=[await _receipt_out(tenant_session, r) for r in receipts],
        meta=page_meta(page, per_page, total or 0),
    )


class ReceiptPaymentIn(ApiModel):
    payment_method_id: uuid.UUID
    amount: Decimal = Field(gt=0)
    # Для способа «Сертифікат» — код сертификата
    certificate_code: str | None = Field(default=None, max_length=32)


class ReceiptCreateIn(ApiModel):
    client_id: uuid.UUID | None = None
    client_name: str | None = None
    # Чек оплаты визита: запись должна быть завершена и не оплачена, сумма
    # оплат — равна сумме записи; клиент берётся из записи
    record_id: uuid.UUID | None = None
    payments: list[ReceiptPaymentIn] = Field(default_factory=list)
    source: ReceiptSource = ReceiptSource.WEB
    date: LocalDatetime | None = None
    # Продажа: «Продано» до скидки — сервер применит наибольшую скидку клиента/карты,
    # части оплаты = итог. Без subtotal и товаров — сумма чека = сумма частей, без скидки.
    # Форма чека показывает товары; поле сохранено для совместимости API
    subtotal: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    # Итог из предпросмотра (GET /finances/receipts/checkout или /records/{id}/checkout)
    expected_total: Decimal | None = None
    # Только для оплаты визита (recordId)
    bonus_record_service_ids: list[uuid.UUID] = Field(default_factory=list)
    # Продажа сертификатов в том же чеке (certificates.md, раздел 4)
    certificates: list[CertificateSaleIn] = Field(default_factory=list, max_length=20)
    # Товары со склада (product-sales.md, раздел 4): цена только из карточки
    products: list[ProductSaleIn] = Field(
        default_factory=list, max_length=product_sales_service.MAX_LINES
    )
    # Абонементы (subscriptions.md, раздел 5): нужен клиент — clientId или запись
    subscriptions: list[SubscriptionSaleIn] = Field(
        default_factory=list, max_length=subscriptions_service.MAX_SALES
    )


@sales_router.post(
    "/receipts", response_model=Envelope[ReceiptOut], status_code=status.HTTP_201_CREATED
)
async def create_receipt(
    body: ReceiptCreateIn,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)] = None,
) -> Envelope[ReceiptOut]:
    """Чек: продажа без записи или (с recordId) оплата визита. Операции — на каждую оплату.

    Способы — как у оплаты визита, включая «Особовий рахунок» (нужен clientId).
    Повтор с тем же Idempotency-Key возвращает тот же чек.
    """
    payments = [
        visits_service.PaymentPart(
            payment_method_id=p.payment_method_id,
            amount=p.amount,
            certificate_code=p.certificate_code,
        )
        for p in body.payments
    ]
    certificate_sales = [c.to_sale() for c in body.certificates]
    products = [p.to_sale() for p in body.products]
    subscription_sales = [s.to_sale() for s in body.subscriptions]
    try:
        if body.record_id is not None:
            record = await tenant_session.get(Record, body.record_id)
            if record is None:
                raise HTTPException(404, "Запис не знайдено")
            receipt = await visits_service.pay_record(
                tenant_session,
                master_session,
                salon_id=salon_id,
                record=record,
                payments=payments,
                author_id=author.id,
                author_name=author.name,
                date=body.date,
                source=body.source,
                idempotency_key=idempotency_key,
                bonus_record_service_ids=body.bonus_record_service_ids,
                expected_total=body.expected_total,
                certificate_sales=certificate_sales,
                products=products,
                subscription_sales=subscription_sales,
            )
        else:
            if not body.payments and not body.subtotal and not products:
                raise HTTPException(422, "Порожній чек")
            receipt = await visits_service.sell(
                tenant_session,
                master_session,
                salon_id=salon_id,
                payments=payments,
                source=body.source,
                date=body.date or datetime.now().astimezone(),
                author_id=author.id,
                author_name=author.name,
                client_id=body.client_id,
                client_name=body.client_name,
                idempotency_key=idempotency_key,
                subtotal=body.subtotal,
                expected_total=body.expected_total,
                certificate_sales=certificate_sales,
                products=products,
                subscription_sales=subscription_sales,
            )
    except product_sales_service.ProductSaleError as exc:
        raise HTTPException(exc.status_code, str(exc))
    except visits_service.StaleCheckout as exc:
        raise HTTPException(409, str(exc))
    except visits_service.InvalidSale as exc:
        raise HTTPException(422, str(exc))
    except visits_service.PaymentError as exc:
        raise HTTPException(409 if body.record_id else 422, str(exc))
    return Envelope(data=await _receipt_out(tenant_session, receipt))


@router.post("/receipts/{receipt_id}/cancel", response_model=Envelope[ReceiptOut])
async def cancel_receipt(
    receipt_id: uuid.UUID,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[ReceiptOut]:
    """Отмена чека: чек и связанные операции — cancelled; запись чека снова не оплачена.

    Чек продажи сертификатов отменяется, только пока ими не расплачивались
    (certificates.md, раздел 6); сертификаты аннулирует воркер вместе со сторно.
    Так же чек продажи абонементов — только пока по ним не было списаний
    (subscriptions.md, раздел 5, п. 6); абонементы отменяет воркер (операции cancel).
    Проданные товары возвращаются на склад обратными движениями, в том числе удалённые.

    Чек читается FOR UPDATE: параллельная отмена ждёт и видит «уже скасовано». Порядок
    блокировок как при оплате: запись, затем товары в порядке id.
    """
    receipt = await tenant_session.scalar(
        select(Receipt)
        .where(Receipt.id == receipt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if receipt is None:
        raise HTTPException(404, "Чек не знайдено")
    if receipt.status == ReceiptStatus.CANCELLED:
        raise HTTPException(409, "Чек уже скасовано")
    sold = [
        c
        for c in await tenant_session.scalars(
            select(ReceiptCertificateLine.certificate_id).where(
                ReceiptCertificateLine.receipt_id == receipt_id
            )
        )
        if c is not None
    ]
    redeemed = bool(sold) and await master_session.run_sync(
        lambda s: certificates_service.was_redeemed(s, sold)
    )
    if redeemed:
        raise HTTPException(
            409, "Сертифікатом із цього чека вже розраховувались — скасувати чек не можна"
        )
    # Абонементы чека покупки — только без использований (subscriptions.md, раздел 5, п. 6)
    sold_subscriptions = [
        s
        for s in await tenant_session.scalars(
            select(ReceiptSubscriptionLine.subscription_id).where(
                ReceiptSubscriptionLine.receipt_id == receipt_id
            )
        )
        if s is not None
    ]
    used = bool(sold_subscriptions) and await master_session.run_sync(
        lambda s: subscriptions_service.was_used(s, sold_subscriptions)
    )
    if used:
        raise HTTPException(409, "Абонементом вже користувалися — скасувати чек не можна")

    receipt.status = ReceiptStatus.CANCELLED
    operations = await tenant_session.scalars(
        select(FinanceOperation).where(FinanceOperation.receipt_id == receipt_id)
    )
    for op in operations:
        op.status = OperationStatus.CANCELLED
    await visits_service.unpay_record_for_receipt(
        tenant_session,
        salon_id=salon_id,
        receipt=receipt,
        author_id=author.id,
        author_name=author.name,
    )
    await product_sales_service.return_lines(
        tenant_session, receipt=receipt, author_id=author.id, author_name=author.name
    )
    # Деньги со счёта клиента вернёт воркер — сторно в Master по событию
    visits_service.emit_receipt_cancelled(
        tenant_session,
        salon_id=salon_id,
        receipt=receipt,
        author_id=author.id,
        author_name=author.name,
    )

    write_audit(
        tenant_session,
        entity="finance",
        entity_id=receipt.id,
        entity_name=f"Чек № {receipt.number}",
        action=AuditAction.UPDATED,
        author_id=author.id,
        author_name=author.name,
        details={"status": ["paid", "cancelled"]},
    )
    return Envelope(data=await _receipt_out(tenant_session, receipt))


# --- Способы оплаты ---------------------------------------------------------


class PaymentMethodOut(ApiModel):
    id: uuid.UUID
    name: str
    type: PaymentMethodType
    cash_register_id: uuid.UUID | None
    commission_type: CommissionType
    commission_value: Decimal
    commission_payer: CommissionPayer
    available_online: bool
    allow_partial_payment: bool
    allow_tips: bool
    sort_order: int
    is_active: bool
    # «Особовий рахунок», «Кешбек» и «Сертифікат»: без кассы, не редактируются
    is_system: bool


@router.get("/payment-methods", response_model=Envelope[list[PaymentMethodOut]])
async def list_payment_methods(
    tenant_session: TenantSession,
) -> Envelope[list[PaymentMethodOut]]:
    methods = await tenant_session.scalars(
        select(PaymentMethod).order_by(PaymentMethod.sort_order, PaymentMethod.name)
    )
    return Envelope(data=[PaymentMethodOut.model_validate(m) for m in methods])


class PaymentMethodCreateIn(ApiModel):
    name: str = Field(min_length=1, max_length=128)
    type: PaymentMethodType
    cash_register_id: uuid.UUID | None = None
    commission_type: CommissionType = CommissionType.NONE
    commission_value: Decimal = Decimal(0)
    commission_payer: CommissionPayer = CommissionPayer.SALON
    available_online: bool = False
    allow_partial_payment: bool = True
    allow_tips: bool = False
    sort_order: int = 0
    is_active: bool = True


@router.post(
    "/payment-methods",
    response_model=Envelope[PaymentMethodOut],
    status_code=status.HTTP_201_CREATED,
)
async def create_payment_method(
    body: PaymentMethodCreateIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[PaymentMethodOut]:
    if body.type in SYSTEM_METHOD_TYPES:
        raise HTTPException(422, "Системний спосіб оплати вже є в салоні")
    if body.cash_register_id is not None:
        await _active_register(tenant_session, body.cash_register_id)
    method = PaymentMethod(**body.model_dump(by_alias=False))
    tenant_session.add(method)
    await tenant_session.flush()
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=method.id,
        entity_name=f"Спосіб оплати «{method.name}»",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    return Envelope(data=PaymentMethodOut.model_validate(method))


class PaymentMethodPatchIn(ApiModel):
    name: str | None = None
    type: PaymentMethodType | None = None
    cash_register_id: uuid.UUID | None = None
    commission_type: CommissionType | None = None
    commission_value: Decimal | None = None
    commission_payer: CommissionPayer | None = None
    available_online: bool | None = None
    allow_partial_payment: bool | None = None
    allow_tips: bool | None = None
    sort_order: int | None = None
    is_active: bool | None = None


@router.patch("/payment-methods/{method_id}", response_model=Envelope[PaymentMethodOut])
async def patch_payment_method(
    method_id: uuid.UUID,
    body: PaymentMethodPatchIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[PaymentMethodOut]:
    method = await tenant_session.get(PaymentMethod, method_id)
    if method is None:
        raise HTTPException(404, "Спосіб оплати не знайдено")
    if method.is_system:
        raise HTTPException(409, "Системний спосіб оплати не редагується")
    updates = body.model_dump(exclude_unset=True, by_alias=False)
    if updates.get("type") in SYSTEM_METHOD_TYPES:
        raise HTTPException(422, "Системний спосіб оплати вже є в салоні")
    if updates.get("cash_register_id") and updates["cash_register_id"] != method.cash_register_id:
        await _active_register(tenant_session, updates["cash_register_id"])
    changes = diff_fields(method, updates)
    for field, value in updates.items():
        setattr(method, field, value)
    if changes:
        write_audit(
            tenant_session,
            entity="finance",
            entity_id=method.id,
            entity_name=f"Спосіб оплати «{method.name}»",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(data=PaymentMethodOut.model_validate(method))


# --- Кассы ------------------------------------------------------------------


async def _active_register(tenant_session, register_id: uuid.UUID) -> CashRegister:
    """Касса для новой операции или способа оплаты: существует и не выключена."""
    register = await tenant_session.get(CashRegister, register_id)
    if register is None:
        raise HTTPException(422, "Касу не знайдено")
    if not register.is_active:
        raise HTTPException(422, f"Каса «{register.name}» вимкнена")
    return register


class CashRegisterOut(ApiModel):
    id: uuid.UUID
    name: str
    location: str | None
    balance: Decimal
    is_active: bool


def _register_movements():
    """Движения по кассам (register_id, delta, date) из проведённых операций.

    Приход +, расход −; перевод — минус у отправителя и плюс у получателя.
    Перевод без получателя (старые данные) баланс не меняет. date — для баланса
    на момент (импорт и экспорт журнала Altegio, altegio-finances.md).
    """
    completed = FinanceOperation.alive() & (FinanceOperation.status == OperationStatus.COMPLETED)
    own = select(
        FinanceOperation.cash_register_id.label("register_id"),
        case(
            (FinanceOperation.type == OperationType.INCOME, FinanceOperation.amount),
            (FinanceOperation.type == OperationType.EXPENSE, -FinanceOperation.amount),
            (
                (FinanceOperation.type == OperationType.TRANSFER)
                & FinanceOperation.target_cash_register_id.is_not(None),
                -FinanceOperation.amount,
            ),
            else_=literal(Decimal(0)),
        ).label("delta"),
        FinanceOperation.date.label("date"),
    ).where(completed, FinanceOperation.cash_register_id.is_not(None))
    incoming = select(
        FinanceOperation.target_cash_register_id.label("register_id"),
        FinanceOperation.amount.label("delta"),
        FinanceOperation.date.label("date"),
    ).where(
        completed,
        FinanceOperation.type == OperationType.TRANSFER,
        FinanceOperation.target_cash_register_id.is_not(None),
    )
    return union_all(own, incoming).subquery("movements")


@router.get("/cash-registers", response_model=Envelope[list[CashRegisterOut]])
async def list_cash_registers(
    tenant_session: TenantSession,
) -> Envelope[list[CashRegisterOut]]:
    movements = _register_movements()
    rows = await tenant_session.execute(
        select(CashRegister, func.coalesce(func.sum(movements.c.delta), 0))
        .outerjoin(movements, movements.c.register_id == CashRegister.id)
        .group_by(CashRegister.id)
        .order_by(CashRegister.name)
    )
    return Envelope(
        data=[
            CashRegisterOut(
                id=r.id,
                name=r.name,
                location=r.location,
                balance=balance,
                is_active=r.is_active,
            )
            for r, balance in rows
        ]
    )


class CashRegisterCreateIn(ApiModel):
    name: str = Field(min_length=1, max_length=128)
    location: str | None = None
    is_active: bool = True


@router.post(
    "/cash-registers",
    response_model=Envelope[CashRegisterOut],
    status_code=status.HTTP_201_CREATED,
)
async def create_cash_register(
    body: CashRegisterCreateIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[CashRegisterOut]:
    register = CashRegister(**body.model_dump(by_alias=False))
    tenant_session.add(register)
    await tenant_session.flush()
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=register.id,
        entity_name=f"Каса «{register.name}»",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    return Envelope(
        data=CashRegisterOut(
            id=register.id,
            name=register.name,
            location=register.location,
            balance=Decimal(0),
            is_active=register.is_active,
        )
    )


class CashRegisterPatchIn(ApiModel):
    """Баланс не редактируется — только операциями. Удаления нет — isActive=false."""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    location: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None


async def _register_balance(tenant_session, register_id: uuid.UUID) -> Decimal:
    movements = _register_movements()
    balance = await tenant_session.scalar(
        select(func.coalesce(func.sum(movements.c.delta), 0)).where(
            movements.c.register_id == register_id
        )
    )
    return Decimal(balance or 0)


@router.patch("/cash-registers/{register_id}", response_model=Envelope[CashRegisterOut])
async def patch_cash_register(
    register_id: uuid.UUID,
    body: CashRegisterPatchIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[CashRegisterOut]:
    register = await tenant_session.get(CashRegister, register_id)
    if register is None:
        raise HTTPException(404, "Касу не знайдено")
    updates = body.model_dump(exclude_unset=True, by_alias=False)
    for required in ("name", "is_active"):
        if required in updates and updates[required] is None:
            raise HTTPException(422, f"Поле {required} не можна очистити")
    if "location" in updates and updates["location"] is not None:
        updates["location"] = updates["location"].strip() or None
    changes = diff_fields(register, updates)
    for field, value in updates.items():
        setattr(register, field, value)
    if changes:
        write_audit(
            tenant_session,
            entity="finance",
            entity_id=register.id,
            entity_name=f"Каса «{register.name}»",
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(
        data=CashRegisterOut(
            id=register.id,
            name=register.name,
            location=register.location,
            balance=await _register_balance(tenant_session, register.id),
            is_active=register.is_active,
        )
    )


# --- Категории расходов ------------------------------------------------------


class ExpenseCategoryOut(ApiModel):
    id: uuid.UUID
    name: str


class ExpenseCategoryIn(ApiModel):
    name: str = Field(min_length=1, max_length=255)


def _expense_category_title(category: ExpenseCategory) -> str:
    return f"Категорія витрат «{category.name}»"


async def _expense_category_name_free(
    tenant_session, name: str, exclude_id: uuid.UUID | None = None
) -> None:
    query = select(ExpenseCategory.id).where(func.lower(ExpenseCategory.name) == name.lower())
    if exclude_id is not None:
        query = query.where(ExpenseCategory.id != exclude_id)
    if await tenant_session.scalar(query) is not None:
        raise HTTPException(409, "Категорія з такою назвою вже існує")


def _clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(422, "Назва категорії обов'язкова")
    return name


@router.get("/expense-categories", response_model=Envelope[list[ExpenseCategoryOut]])
async def list_expense_categories(
    tenant_session: TenantSession,
) -> Envelope[list[ExpenseCategoryOut]]:
    categories = sorted(
        await tenant_session.scalars(select(ExpenseCategory)), key=lambda c: uk_sort_key(c.name)
    )
    return Envelope(data=[ExpenseCategoryOut(id=c.id, name=c.name) for c in categories])


@router.post(
    "/expense-categories",
    response_model=Envelope[ExpenseCategoryOut],
    status_code=status.HTTP_201_CREATED,
)
async def create_expense_category(
    body: ExpenseCategoryIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[ExpenseCategoryOut]:
    name = _clean_name(body.name)
    await _expense_category_name_free(tenant_session, name)
    category = ExpenseCategory(name=name)
    tenant_session.add(category)
    await tenant_session.flush()
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=category.id,
        entity_name=_expense_category_title(category),
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    return Envelope(data=ExpenseCategoryOut(id=category.id, name=category.name))


@router.patch("/expense-categories/{category_id}", response_model=Envelope[ExpenseCategoryOut])
async def rename_expense_category(
    category_id: uuid.UUID,
    body: ExpenseCategoryIn,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[ExpenseCategoryOut]:
    """Переименование переписывает категорию в уже проведённых расходах."""
    category = await tenant_session.get(ExpenseCategory, category_id)
    if category is None:
        raise HTTPException(404, "Категорію не знайдено")
    name = _clean_name(body.name)
    await _expense_category_name_free(tenant_session, name, exclude_id=category.id)
    old = category.name
    if old != name:
        await tenant_session.execute(
            update(FinanceOperation)
            .where(
                FinanceOperation.type == OperationType.EXPENSE,
                FinanceOperation.category == old,
            )
            .values(category=name)
        )
        category.name = name
        write_audit(
            tenant_session,
            entity="finance",
            entity_id=category.id,
            entity_name=_expense_category_title(category),
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details={"name": [old, name]},
        )
    return Envelope(data=ExpenseCategoryOut(id=category.id, name=category.name))


@router.delete("/expense-categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_expense_category(
    category_id: uuid.UUID,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> None:
    """Удаление убирает категорию из списка; проведённые расходы сохраняют её название."""
    category = await tenant_session.get(ExpenseCategory, category_id)
    if category is None:
        raise HTTPException(404, "Категорію не знайдено")
    await tenant_session.delete(category)
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=category.id,
        entity_name=_expense_category_title(category),
        action=AuditAction.DELETED,
        author_id=author.id,
        author_name=author.name,
    )


@router.get("/locations", response_model=Envelope[list[str]])
async def list_locations(tenant_session: TenantSession) -> Envelope[list[str]]:
    """Локации активных касс — для фильтра «Локація»."""
    rows = await tenant_session.scalars(
        select(CashRegister.location)
        .where(
            CashRegister.is_active.is_(True),
            CashRegister.location.is_not(None),
            CashRegister.location != "",
        )
        .distinct()
        .order_by(CashRegister.location)
    )
    return Envelope(data=[r for r in rows if r])


# --- Экспорт ----------------------------------------------------------------


@router.get("/export")
async def export_operations(
    tenant_session: TenantSession,
    date_from: Annotated[LocalDatetime, Query(alias="dateFrom")],
    date_to: Annotated[LocalDatetime, Query(alias="dateTo")],
    master_id: MasterFilter = None,
    location: LocationFilter = None,
) -> StreamingResponse:
    """Excel-отчёт по операциям за период."""
    from openpyxl import Workbook

    query = select(FinanceOperation).where(
        FinanceOperation.alive(),
        FinanceOperation.date >= date_from,
        FinanceOperation.date < date_to,
    )
    if master_id is not None:
        query = query.where(FinanceOperation.record_id.in_(_master_records(master_id)))
    if location:
        query = query.where(FinanceOperation.cash_register_id.in_(_location_registers(location)))
    operations = list(await tenant_session.scalars(query.order_by(FinanceOperation.date)))
    methods, registers = await _refs(tenant_session, operations)

    def _register_label(op: FinanceOperation, registers: dict) -> str | None:
        source = registers.get(op.cash_register_id) if op.cash_register_id else None
        if op.target_cash_register_id is None:
            return source
        return f"{source or '—'} → {registers.get(op.target_cash_register_id)}"

    wb = Workbook()
    ws = wb.active
    ws.title = "Операції"
    ws.append(
        [
            "Дата",
            "Тип",
            "Сума",
            "Категорія",
            "Опис",
            "Спосіб оплати",
            "Каса",
            "Статус",
            "Автор",
        ]
    )
    for op in operations:
        ws.append(
            [
                to_local(op.date).strftime("%Y-%m-%d %H:%M"),
                OPERATION_TYPE_NAMES.get(op.type, op.type.value),
                float(op.amount),
                op.category,
                op.description,
                methods.get(op.payment_method_id) if op.payment_method_id else None,
                _register_label(op, registers),
                op.status.value,
                op.author_name,
            ]
        )

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="operations.xlsx"'},
    )
