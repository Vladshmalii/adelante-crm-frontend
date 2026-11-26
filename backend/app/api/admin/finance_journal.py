"""Журнал финансовых операций: импорт из Altegio и экспорт в его формате.

backend/docs/altegio-finances.md. Импортированные строки — обычные FinanceOperation
с import_batch_id: входят в балансы касс (_register_movements) и дашборд, пакет
откатывается целиком. Раздел «Фінанси» — только суперюзер.
"""

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import Field, ValidationError
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.deps import CurrentAuthor
from app.api.admin.finances import _register_movements
from app.api.schemas import ApiModel, Envelope
from app.api.security import require_superuser
from app.models.master import Client
from app.models.shard import (
    AuditAction,
    CashRegister,
    ExpenseCategory,
    ExternalRef,
    FinanceDocument,
    FinanceOperation,
    ImportKind,
    ImportSource,
    OperationStatus,
    OperationType,
    Receipt,
    ReceiptProductLine,
    RecordService,
)
from app.services import imports
from app.services.audit import write_audit
from app.services.finance_journal import (
    ADJUSTMENT_CATEGORY,
    ADJUSTMENT_DESCRIPTION,
    COLUMNS,
    TRANSFER,
    Journal,
    Unit,
    decode_description,
    encode_description,
    income_category,
    parse_journal,
    purpose_of,
)
from app.services.spreadsheet import SpreadsheetError, read_table, xlsx_response
from app.tenancy.deps import MasterSession, TenantSession
from app.timeutils import LocalDatetime, to_local

router = APIRouter(prefix="/finances", tags=["finances"], dependencies=[Depends(require_superuser)])

REF_REGISTER = "cash_register"
REF_OPERATION = "finance_operation"
MINUTE = timedelta(minutes=1)


# --- Схемы --------------------------------------------------------------------------


class RegisterMatchOut(ApiModel):
    register_id: uuid.UUID
    name: str


class FinanceJournalRegisterOut(ApiModel):
    name: str
    rows: int
    match: RegisterMatchOut | None
    file_opening: Decimal | None
    file_closing: Decimal | None
    current_opening: Decimal
    adjustment: Decimal
    chain_errors: int
    # Строки Excel, на которых цепочка остатков рвётся
    chain_error_rows: list[int]
    has_own_operations_in_period: bool
    # Остаток на начало по файлу меньше нуля — выравнивается как есть, окно предупреждает
    negative_opening: bool


class FinanceJournalPurposeOut(ApiModel):
    name: str
    type: OperationType
    category: str
    rows: int
    amount: Decimal
    new_category: bool = False


class FinanceJournalPreviewOut(ApiModel):
    period_from: datetime | None
    period_to: datetime | None
    registers: list[FinanceJournalRegisterOut]
    purposes: list[FinanceJournalPurposeOut]
    transfers: int
    # Операций будет создано (без дублей и строк с ошибками), включая переводы
    operations: int
    duplicates: int
    errors: list[str]
    # Баланс каждой кассы салона на начало периода файла — для пересчёта выравнивания,
    # когда в окне выбирают другую кассу
    opening_balances: dict[str, Decimal]


class JournalImportOptions(ApiModel):
    # Название кассы файла → наша касса; null — создать кассу с этим названием
    registers: dict[str, uuid.UUID | None] = Field(default_factory=dict)
    align_balances: bool = True


class FinanceJournalImportOut(ApiModel):
    batch_id: uuid.UUID
    operations: int
    transfers: int
    duplicates: int
    created_registers: int
    created_categories: int
    adjustments: int
    errors: list[str]


# --- Анализ файла против салона -----------------------------------------------------


@dataclass
class Plan:
    journal: Journal
    period_from: datetime | None
    period_to: datetime | None
    # Касса файла → наша касса (None — будет создана)
    matches: dict[str, CashRegister | None]
    opening: dict[uuid.UUID, Decimal]
    duplicate_units: set[int] = field(default_factory=set)
    own_in_period: set[uuid.UUID] = field(default_factory=set)
    expense_categories: dict[str, str] = field(default_factory=dict)  # lower → название

    def is_duplicate(self, unit: Unit) -> bool:
        return id(unit) in self.duplicate_units

    @property
    def new_units(self) -> list[Unit]:
        return [u for u in self.journal.units if not self.is_duplicate(u)]

    @property
    def duplicates(self) -> int:
        return sum(len(u.rows) for u in self.journal.units if self.is_duplicate(u))

    def current_opening(self, name: str) -> Decimal:
        register = self.matches.get(name)
        return self.opening.get(register.id, Decimal(0)) if register else Decimal(0)

    def adjustment(self, name: str) -> Decimal:
        opening = self.journal.registers[name].opening
        if opening is None:
            return Decimal(0)
        return opening - self.current_opening(name)

    def unit_category(self, unit: Unit) -> str:
        row = unit.first
        if row.amount > 0:
            return income_category(row.purpose)
        return self.expense_categories.get(row.purpose.lower(), row.purpose)

    def new_expense_categories(self) -> list[str]:
        """Назначения расходов без категории в справочнике (по новым операциям)."""
        names: dict[str, str] = {}
        for unit in self.new_units:
            row = unit.first
            if unit.transfer or row.amount > 0:
                continue
            if row.purpose.lower() not in self.expense_categories:
                names.setdefault(row.purpose.lower(), row.purpose)
        return list(names.values())


async def _read_journal(file: UploadFile) -> tuple[Journal, str]:
    try:
        journal = parse_journal(read_table(await file.read()))
    except SpreadsheetError as e:
        raise HTTPException(422, str(e)) from None
    if not journal.rows:
        raise HTTPException(422, "У файлі немає операцій")
    return journal, file.filename or "journal.xlsx"


async def _match_registers(
    session: AsyncSession, journal: Journal, mapping: dict[str, uuid.UUID | None] | None
) -> dict[str, CashRegister | None]:
    """Касса файла → наша: карта из окна, потом ссылка, потом название без учёта регистра."""
    registers = {r.id: r for r in await session.scalars(select(CashRegister))}
    by_name = {r.name.strip().lower(): r for r in registers.values()}
    refs = await imports.get_refs(session, REF_REGISTER)
    matches: dict[str, CashRegister | None] = {}
    for name in journal.registers:
        if mapping is not None and name in mapping:
            chosen = mapping[name]
            if chosen is not None and chosen not in registers:
                raise HTTPException(422, f"Касу для «{name}» не знайдено")
            matches[name] = registers[chosen] if chosen is not None else None
            continue
        ref = refs.get(name)
        matches[name] = registers.get(ref) if ref else None
        if matches[name] is None:
            matches[name] = by_name.get(name.strip().lower())
    return matches


async def _opening_balances(session: AsyncSession, moment: datetime) -> dict[uuid.UUID, Decimal]:
    """Балансы касс на момент: операции строго раньше (по _register_movements)."""
    movements = _register_movements()
    rows = await session.execute(
        select(movements.c.register_id, func.coalesce(func.sum(movements.c.delta), 0))
        .where(movements.c.date < moment)
        .group_by(movements.c.register_id)
    )
    return {register_id: Decimal(total) for register_id, total in rows.tuples()}


def _minute(value: datetime) -> datetime:
    return value.replace(second=0, microsecond=0)


async def _plan(
    session: AsyncSession, journal: Journal, mapping: dict[str, uuid.UUID | None] | None
) -> Plan:
    period_from, period_to = journal.period
    assert period_from is not None and period_to is not None
    plan = Plan(
        journal=journal,
        period_from=period_from,
        period_to=period_to,
        matches=await _match_registers(session, journal, mapping),
        opening=await _opening_balances(session, period_from),
    )
    plan.expense_categories = {
        c.name.lower(): c.name for c in await session.scalars(select(ExpenseCategory))
    }

    # 1. Строки, уже импортированные раньше: ключ в external_refs
    keys = [r.key for u in journal.units for r in u.rows]
    known: dict[str, uuid.UUID] = {}
    for chunk in range(0, len(keys), 5000):
        rows = await session.execute(
            select(ExternalRef.external_id, ExternalRef.internal_id).where(
                ExternalRef.source == ImportSource.ALTEGIO,
                ExternalRef.entity == REF_OPERATION,
                ExternalRef.external_id.in_(keys[chunk : chunk + 5000]),
            )
        )
        known.update((key, op_id) for key, op_id in rows.tuples())
    consumed: set[uuid.UUID] = set()
    for unit in journal.units:
        ids = [known[r.key] for r in unit.rows if r.key in known]
        if ids:
            plan.duplicate_units.add(id(unit))
            consumed.update(ids)

    # 2. Наши операции в периоде: совпадение по кассе, минуте, сумме и знаку — «вже є»
    register_ids = {r.id for r in plan.matches.values() if r is not None}
    legs: dict[tuple[uuid.UUID, datetime, Decimal], list[uuid.UUID]] = defaultdict(list)
    in_period: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    if register_ids:
        ops = await session.scalars(
            select(FinanceOperation).where(
                FinanceOperation.alive(),
                FinanceOperation.status == OperationStatus.COMPLETED,
                FinanceOperation.date >= _minute(period_from),
                FinanceOperation.date < _minute(period_to) + MINUTE,
                or_(
                    FinanceOperation.cash_register_id.in_(register_ids),
                    FinanceOperation.target_cash_register_id.in_(register_ids),
                ),
            )
        )
        for op in ops:
            if op.id in consumed:
                continue
            for register_id, amount in _legs(op):
                legs[(register_id, _minute(op.date), amount)].append(op.id)
                if period_from <= op.date <= period_to:
                    in_period[register_id].add(op.id)
    for unit in journal.units:
        if plan.is_duplicate(unit):
            continue
        taken: list[tuple[tuple[uuid.UUID, datetime, Decimal], uuid.UUID]] = []
        for row in unit.rows:
            register = plan.matches.get(row.register)
            key = (register.id, _minute(row.date), row.amount) if register else None
            if key is None or not legs.get(key):
                break
            taken.append((key, legs[key].pop()))
        else:
            plan.duplicate_units.add(id(unit))
            consumed.update(op_id for _, op_id in taken)
            continue
        for key, op_id in taken:
            legs[key].append(op_id)
    for register_id, op_ids in in_period.items():
        if op_ids - consumed:
            plan.own_in_period.add(register_id)
    return plan


def _legs(op: FinanceOperation) -> list[tuple[uuid.UUID, Decimal]]:
    """Движения операции по кассам со знаком (как в _register_movements)."""
    if op.cash_register_id is None:
        return []
    if op.type == OperationType.INCOME:
        return [(op.cash_register_id, op.amount)]
    if op.type == OperationType.EXPENSE:
        return [(op.cash_register_id, -op.amount)]
    if op.target_cash_register_id is None:
        return []
    return [(op.cash_register_id, -op.amount), (op.target_cash_register_id, op.amount)]


def _preview_out(plan: Plan) -> FinanceJournalPreviewOut:
    journal = plan.journal
    registers = []
    for name, chain in journal.registers.items():
        register = plan.matches.get(name)
        registers.append(
            FinanceJournalRegisterOut(
                name=name,
                rows=chain.rows,
                match=RegisterMatchOut(register_id=register.id, name=register.name)
                if register
                else None,
                file_opening=chain.opening,
                file_closing=chain.closing,
                current_opening=plan.current_opening(name),
                adjustment=plan.adjustment(name),
                chain_errors=len(chain.chain_errors),
                chain_error_rows=chain.chain_errors,
                negative_opening=chain.opening is not None and chain.opening < 0,
                has_own_operations_in_period=register is not None
                and register.id in plan.own_in_period,
            )
        )

    new_categories = {n.lower() for n in plan.new_expense_categories()}
    purposes: dict[tuple[str, OperationType], FinanceJournalPurposeOut] = {}
    for unit in journal.units:
        if unit.transfer:
            continue
        row = unit.first
        op_type = OperationType.INCOME if row.amount > 0 else OperationType.EXPENSE
        item = purposes.get((row.purpose, op_type))
        if item is None:
            item = purposes[(row.purpose, op_type)] = FinanceJournalPurposeOut(
                name=row.purpose,
                type=op_type,
                category=plan.unit_category(unit),
                rows=0,
                amount=Decimal(0),
                new_category=op_type == OperationType.EXPENSE
                and row.purpose.lower() in new_categories,
            )
        item.rows += 1
        item.amount += row.amount
    return FinanceJournalPreviewOut(
        period_from=plan.period_from,
        period_to=plan.period_to,
        registers=registers,
        purposes=sorted(purposes.values(), key=lambda p: (p.type != "income", -p.rows, p.name)),
        transfers=sum(1 for u in journal.units if u.transfer),
        operations=len(plan.new_units),
        duplicates=plan.duplicates,
        errors=journal.errors,
        opening_balances={str(k): v for k, v in plan.opening.items()},
    )


# --- Эндпоинты ----------------------------------------------------------------------


@router.post("/journal/import/preview", response_model=Envelope[FinanceJournalPreviewOut])
async def preview_journal_import(
    file: UploadFile, tenant_session: TenantSession
) -> Envelope[FinanceJournalPreviewOut]:
    """Разбор файла и сопоставление с салоном. Ничего не пишет."""
    journal, _ = await _read_journal(file)
    plan = await _plan(tenant_session, journal, None)
    return Envelope(data=_preview_out(plan))


def _parse_options(raw: str | None) -> JournalImportOptions:
    if not raw:
        return JournalImportOptions()
    try:
        return JournalImportOptions.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        raise HTTPException(422, "Некоректні параметри імпорту") from None


@router.post("/journal/import", response_model=Envelope[FinanceJournalImportOut])
async def import_journal(
    file: UploadFile,
    author: CurrentAuthor,
    tenant_session: TenantSession,
    options: Annotated[str | None, Form()] = None,
) -> Envelope[FinanceJournalImportOut]:
    """Импорт журнала одной транзакцией: кассы, категории, выравнивание, операции."""
    opts = _parse_options(options)
    journal, file_name = await _read_journal(file)
    plan = await _plan(tenant_session, journal, opts.registers)
    batch = await imports.start_batch(
        tenant_session, kind=ImportKind.FINANCES, file_name=file_name, author=author
    )
    new_units = plan.new_units

    # Кассы: нужные новым операциям или выравниванию создаются; соответствие запоминается
    needed = {r.register for u in new_units for r in u.rows}
    if opts.align_balances:
        needed |= {name for name in journal.registers if plan.adjustment(name) != 0}
    created_registers = 0
    for name in journal.registers:
        register = plan.matches.get(name)
        if register is None and name in needed:
            register = CashRegister(name=name)
            tenant_session.add(register)
            await tenant_session.flush()
            plan.matches[name] = register
            created_registers += 1
            write_audit(
                tenant_session,
                entity="finance",
                entity_id=register.id,
                entity_name=f"Каса «{register.name}»",
                action=AuditAction.CREATED,
                author_id=author.id,
                author_name=author.name,
            )
        if register is not None:
            # Без пакета: сопоставление — решение пользователя, откат его не отменяет
            await imports.put_ref(tenant_session, REF_REGISTER, name, register.id, None)

    # Выравнивание остатков на начало периода
    adjustments: list[FinanceOperation] = []
    if opts.align_balances and plan.period_from is not None:
        for name in journal.registers:
            diff = plan.adjustment(name)
            register = plan.matches.get(name)
            if diff == 0 or register is None:
                continue
            adjustments.append(
                FinanceOperation(
                    id=uuid.uuid4(),
                    type=OperationType.INCOME if diff > 0 else OperationType.EXPENSE,
                    amount=abs(diff),
                    category=ADJUSTMENT_CATEGORY,
                    description=ADJUSTMENT_DESCRIPTION,
                    date=plan.period_from - timedelta(seconds=1),
                    status=OperationStatus.COMPLETED,
                    cash_register_id=register.id,
                    import_batch_id=batch.id,
                    author_id=author.id,
                    author_name=author.name,
                )
            )

    # Категории расходов, которых нет в справочнике
    new_categories = plan.new_expense_categories()
    if any(a.type == OperationType.EXPENSE for a in adjustments) and (
        ADJUSTMENT_CATEGORY.lower() not in plan.expense_categories
    ):
        new_categories.append(ADJUSTMENT_CATEGORY)
    for name in new_categories:
        category = ExpenseCategory(name=name[:255])
        tenant_session.add(category)
        await tenant_session.flush()
        plan.expense_categories[name.lower()] = category.name
        write_audit(
            tenant_session,
            entity="finance",
            entity_id=category.id,
            entity_name=f"Категорія витрат «{category.name}»",
            action=AuditAction.CREATED,
            author_id=author.id,
            author_name=author.name,
        )

    offsets = _same_second_offsets(journal.units)
    operations = [_operation(plan, unit, batch.id, offsets[id(unit)]) for unit in new_units]
    tenant_session.add_all(adjustments + operations)
    await tenant_session.flush()
    for unit, op in zip(new_units, operations, strict=True):
        for row in unit.rows:
            await imports.put_ref(tenant_session, REF_OPERATION, row.key, op.id, batch)

    transfers = sum(1 for u in new_units if u.transfer)
    stats = {
        "operations": len(operations),
        "transfers": transfers,
        "duplicates": plan.duplicates,
        "createdRegisters": created_registers,
        "createdCategories": len(new_categories),
        "adjustments": len(adjustments),
    }
    await imports.finish_batch(
        tenant_session,
        batch,
        stats=stats,
        errors=journal.errors,
        period_from=plan.period_from,
        period_to=plan.period_to,
    )
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=batch.id,
        entity_name=f"Імпорт журналу з Altegio «{batch.file_name}»",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
        details={"operations": [None, len(operations)], "adjustments": [None, len(adjustments)]},
    )
    return Envelope(
        data=FinanceJournalImportOut(
            batch_id=batch.id,
            operations=len(operations),
            transfers=transfers,
            duplicates=plan.duplicates,
            created_registers=created_registers,
            created_categories=len(new_categories),
            adjustments=len(adjustments),
            errors=journal.errors,
        )
    )


def _same_second_offsets(units: list[Unit]) -> dict[int, timedelta]:
    """Порядок строк с одинаковой датой — микросекундами к дате операции.

    В Altegio время с точностью до секунды, а цепочка остатков зависит от порядка
    строк внутри секунды. Микросекунды в файлы не попадают (экспорт — до секунд),
    но сохраняют порядок файла в экспорте и балансах. units уже в хронологии.
    """
    offsets: dict[int, timedelta] = {}
    position: dict[datetime, int] = defaultdict(int)
    for unit in units:
        offsets[id(unit)] = timedelta(microseconds=position[unit.first.date])
        position[unit.first.date] += 1
    return offsets


def _operation(plan: Plan, unit: Unit, batch_id: uuid.UUID, offset: timedelta) -> FinanceOperation:
    row = unit.first
    register = plan.matches[row.register]
    assert register is not None
    common = {
        "id": uuid.uuid4(),
        "date": row.date + offset,
        "status": OperationStatus.COMPLETED,
        "cash_register_id": register.id,
        "document_number": row.document or None,
        "author_name": row.author or None,
        "import_batch_id": batch_id,
    }
    if unit.transfer:
        sender, receiver = unit.rows
        target = plan.matches[receiver.register]
        assert target is not None
        return FinanceOperation(
            **common,
            type=OperationType.TRANSFER,
            amount=-sender.amount,
            target_cash_register_id=target.id,
            description=encode_description("", sender.comment or receiver.comment),
        )
    counterparty = row.counterparty if row.counterparty.lower() != TRANSFER.lower() else ""
    return FinanceOperation(
        **common,
        type=OperationType.INCOME if row.amount > 0 else OperationType.EXPENSE,
        amount=abs(row.amount),
        category=plan.unit_category(unit)[:255],
        description=(encode_description(row.service, row.comment) or "")[:2000] or None,
        counterparty=counterparty or None,
    )


@router.post("/imports/{batch_id}/rollback", response_model=Envelope[FinanceJournalImportOut])
async def rollback_journal_import(
    batch_id: uuid.UUID, author: CurrentAuthor, tenant_session: TenantSession
) -> Envelope[FinanceJournalImportOut]:
    """Откат: операции пакета (вместе с выравниваниями) удаляются, кассы и категории остаются."""
    batch = await imports.lock_batch(tenant_session, batch_id, ImportKind.FINANCES)
    try:
        async with tenant_session.begin_nested():
            result = await tenant_session.execute(
                delete(FinanceOperation).where(FinanceOperation.import_batch_id == batch.id)
            )
    except IntegrityError:
        raise HTTPException(
            409, "На операції імпорту посилаються інші дані — відкотити неможливо"
        ) from None
    await imports.drop_refs(tenant_session, batch)
    imports.mark_rolled_back(batch, author)
    deleted = getattr(result, "rowcount", 0) or 0
    write_audit(
        tenant_session,
        entity="finance",
        entity_id=batch.id,
        entity_name=f"Імпорт журналу з Altegio «{batch.file_name}»",
        action=AuditAction.DELETED,
        author_id=author.id,
        author_name=author.name,
        details={"operations": [deleted, None]},
    )
    stats = batch.stats or {}
    return Envelope(
        data=FinanceJournalImportOut(
            batch_id=batch.id,
            operations=deleted,
            transfers=int(stats.get("transfers", 0)),
            duplicates=0,
            created_registers=0,
            created_categories=0,
            adjustments=int(stats.get("adjustments", 0)),
            errors=[],
        )
    )


# --- Экспорт ------------------------------------------------------------------------


@dataclass
class _Leg:
    op: FinanceOperation
    register_id: uuid.UUID
    amount: Decimal
    balance: Decimal = Decimal(0)


@router.get("/journal/export")
async def export_journal(
    tenant_session: TenantSession,
    master_session: MasterSession,
    date_from: Annotated[LocalDatetime, Query(alias="dateFrom")],
    date_to: Annotated[LocalDatetime, Query(alias="dateTo")],
) -> StreamingResponse:
    """Журнал в формате Altegio: строка на операцию, перевод — две строки."""
    ops = list(
        await tenant_session.scalars(
            select(FinanceOperation)
            .where(
                FinanceOperation.alive(),
                FinanceOperation.status == OperationStatus.COMPLETED,
                FinanceOperation.cash_register_id.is_not(None),
                FinanceOperation.date >= date_from,
                FinanceOperation.date < date_to,
            )
            .order_by(FinanceOperation.date, FinanceOperation.created_at, FinanceOperation.id)
        )
    )
    balances = await _opening_balances(tenant_session, date_from)
    legs: list[_Leg] = []
    for op in ops:
        for register_id, amount in _legs(op):
            balance = balances.get(register_id, Decimal(0)) + amount
            balances[register_id] = balance
            legs.append(_Leg(op=op, register_id=register_id, amount=amount, balance=balance))

    registers = {r.id: r.name for r in await tenant_session.scalars(select(CashRegister))}
    receipt_ids = {op.receipt_id for op in ops if op.receipt_id}
    receipts = (
        {
            r.id: r
            for r in await tenant_session.scalars(
                select(Receipt).where(Receipt.id.in_(receipt_ids))
            )
        }
        if receipt_ids
        else {}
    )
    document_ids = {op.document_id for op in ops if op.document_id}
    documents = (
        {
            d.id: d
            for d in await tenant_session.scalars(
                select(FinanceDocument).where(FinanceDocument.id.in_(document_ids))
            )
        }
        if document_ids
        else {}
    )
    services = await _names_by(
        tenant_session,
        RecordService.record_id,
        RecordService.name,
        {op.record_id for op in ops if op.record_id and op.category == "services"},
    )
    products = await _names_by(
        tenant_session,
        ReceiptProductLine.receipt_id,
        ReceiptProductLine.name,
        {op.receipt_id for op in ops if op.receipt_id and op.category == "sales"},
    )
    client_ids = {op.client_id for op in ops if op.client_id and not op.counterparty}
    clients = (
        {
            c.id: c.full_name
            for c in await master_session.scalars(select(Client).where(Client.id.in_(client_ids)))
        }
        if client_ids
        else {}
    )

    rows = []
    for leg in reversed(legs):
        op = leg.op
        receipt = receipts.get(op.receipt_id) if op.receipt_id else None
        document = documents.get(op.document_id) if op.document_id else None
        if op.import_batch_id is not None and op.category != ADJUSTMENT_CATEGORY:
            service, comment = decode_description(op.description)
        else:
            service, comment = "", op.description or ""
            if op.category == "services" and op.record_id:
                service = ", ".join(services.get(op.record_id, []))
            elif op.category == "sales" and op.receipt_id:
                service = ", ".join(products.get(op.receipt_id, []))
        if op.type == OperationType.TRANSFER:
            counterparty = TRANSFER
            purpose = TRANSFER
        else:
            counterparty = (
                op.counterparty
                or (receipt.client_name if receipt else None)
                or (clients.get(op.client_id) if op.client_id else None)
                or (document.counterparty if document else None)
                or ""
            )
            purpose = purpose_of(op.category, income=op.type == OperationType.INCOME)
        rows.append(
            [
                to_local(op.date).strftime("%Y-%m-%d %H:%M:%S"),
                op.document_number
                or (receipt.number if receipt else None)
                or (document.number if document else None)
                or "",
                counterparty,
                purpose,
                registers.get(leg.register_id, ""),
                comment,
                op.author_name or "",
                float(leg.amount),
                float(leg.balance),
                service,
            ]
        )

    last_day = to_local(date_to - timedelta(seconds=1))
    filename = f"Фінансові_операції_{to_local(date_from):%d_%m_%Y}_{last_day:%d_%m_%Y}.xlsx"
    return xlsx_response("Фінансові операції", COLUMNS, rows, filename)


async def _names_by(session: AsyncSession, key_col, name_col, ids: set) -> dict:
    """Названия строк (услуги записи, товары чека) по владельцу, в порядке добавления."""
    if not ids:
        return {}
    result: dict[uuid.UUID, list[str]] = defaultdict(list)
    for owner, name in await session.execute(select(key_col, name_col).where(key_col.in_(ids))):
        result[owner].append(name)
    return result
