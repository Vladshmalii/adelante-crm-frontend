"""Журнал складских операций: импорт из Altegio как истории, откат, экспорт в формате Altegio.

backend/docs/altegio-inventory.md. Права — администратор (цены склада ему доступны).

Операции файла сохраняются движениями с affects_stock=false: остаток товара они
не меняют, quantity_after — как в файле (бывает отрицательным). Остаток
выравнивается по последнему «Залишок на складі» обычным коригуванням этого же
пакета (affects_stock=true, import_batch_id) — его и отменяет откат.
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.deps import CurrentAuthor
from app.api.admin.inventory import _add_movement, _system_category
from app.api.schemas import ApiModel, Envelope
from app.api.security import AdminUser, require_salon_access
from app.models.master import Salon
from app.models.shard import (
    AuditAction,
    ExternalRef,
    ImportKind,
    ImportSource,
    MovementType,
    Product,
    ProductUnit,
    Receipt,
    ReceiptProductLine,
    Record,
    StockMovement,
)
from app.services import imports
from app.services import inventory_journal as journal
from app.services.audit import write_audit
from app.services.spreadsheet import SpreadsheetError, read_table, xlsx_response
from app.tenancy.deps import MasterSession, SalonId, TenantSession
from app.timeutils import LocalDatetime, to_local

router = APIRouter(tags=["inventory"], dependencies=[Depends(require_salon_access)])

PRODUCT = "product"
MOVEMENT = "stock_movement"
SKU_PREFIX = "ALT-"
UNIT_STEP = Decimal("0.0001")

ProductWarning = Literal[
    "negative_balance", "unit_conflict", "changed_after_period", "sale_units_differ"
]


# --- План импорта -------------------------------------------------------------


@dataclass
class ProductPlan:
    name: str
    unit: ProductUnit
    rows: list[journal.JournalRow]
    product: Product | None = None
    match_by: Literal["ref", "name"] | None = None
    new_rows: list[journal.JournalRow] = field(default_factory=list)
    unit_conflict: bool = False
    changed_after: bool = False
    file_quantity: Decimal = Decimal(0)
    # Карточку деактивировал откат импорта — импорт её восстановит (is_active = true)
    restore: bool = False

    @property
    def current(self) -> Decimal:
        return self.product.quantity if self.product is not None else Decimal(0)

    @property
    def aligns(self) -> bool:
        # Удалённый товар (найден по названию) получает историю, но остаток не выравнивается.
        # Без новых операций (всё уже импортировано или это наши движения) — тоже: файл не
        # несёт ничего нового, и экспорт → импорт в тот же салон ничего не создаёт
        active = self.product is None or self.product.is_active or self.restore
        return active and bool(self.new_rows) and not self.unit_conflict and not self.changed_after

    @property
    def restores(self) -> bool:
        """Импорт восстановит карточку: её деактивировал откат, и файл несёт новые операции."""
        return self.restore and bool(self.new_rows) and not self.unit_conflict

    @property
    def new_quantity(self) -> Decimal:
        """Остаток после импорта с выравниванием; отрицательный из файла — 0."""
        return max(self.file_quantity, Decimal(0)) if self.aligns else self.current

    @property
    def warnings(self) -> list[ProductWarning]:
        result: list[ProductWarning] = []
        if self.file_quantity < 0:
            result.append("negative_balance")
        if self.unit_conflict:
            result.append("unit_conflict")
        if self.changed_after:
            result.append("changed_after_period")
        if any(r.sale_differs for r in self.rows):
            result.append("sale_units_differ")
        return result


@dataclass
class Plan:
    warehouses: list[tuple[str, int]]
    warehouse: str | None
    rows: list[journal.JournalRow]
    products: list[ProductPlan]
    duplicates: int
    errors: list[str]
    warnings: list[str]

    @property
    def movements(self) -> int:
        return sum(len(p.new_rows) for p in self.products)

    @property
    def period(self) -> tuple[datetime | None, datetime | None]:
        if not self.rows:
            return None, None
        dates = [r.created_at for r in self.rows]
        return min(dates), max(dates)


async def _read(file: UploadFile) -> tuple[list[journal.JournalRow], list[str]]:
    try:
        return journal.parse(read_table(await file.read()))
    except SpreadsheetError as exc:
        raise HTTPException(422, str(exc)) from None


async def _match_products(
    tenant_session: AsyncSession, plans: list[ProductPlan], *, lock: bool
) -> None:
    """Товар — по external_refs(product), потом по названию (активный в приоритете)."""
    refs = await imports.get_refs(tenant_session, PRODUCT)
    by_ref: dict[str, uuid.UUID] = {}
    for plan in plans:
        ref = refs.get(plan.rows[0].product_key)
        if ref is not None:
            by_ref[plan.rows[0].product_key] = ref
    by_name: dict[str, uuid.UUID] = {}
    names = [plan.name.lower() for plan in plans if plan.rows[0].product_key not in by_ref]
    if names:
        found = await tenant_session.execute(
            select(func.lower(Product.name), Product.id)
            .where(func.lower(Product.name).in_(names))
            .order_by(Product.is_active, Product.created_at.desc())
        )
        # Несколько с одним названием — активный, из них самый старый (последний перезаписывает).
        # Удалённый тоже подходит: иначе экспорт → импорт после отката создал бы дубль карточки
        by_name = {name: product_id for name, product_id in found.all()}
    ids = set(by_ref.values()) | set(by_name.values())
    products: dict[uuid.UUID, Product] = {}
    if ids:
        query = (
            select(Product)
            .where(Product.id.in_(ids))
            .order_by(Product.id)
            .execution_options(populate_existing=True)
        )
        if lock:
            query = query.with_for_update()
        products = {p.id: p for p in await tenant_session.scalars(query)}
    for plan in plans:
        key = plan.rows[0].product_key
        if key in by_ref and by_ref[key] in products:
            plan.product, plan.match_by = products[by_ref[key]], "ref"
        elif plan.name.lower() in by_name:
            plan.product, plan.match_by = products[by_name[plan.name.lower()]], "name"
    inactive = [p.product.id for p in plans if p.product is not None and not p.product.is_active]
    restorable = await journal.rolled_back_products(tenant_session, inactive)
    for plan in plans:
        plan.restore = plan.product is not None and plan.product.id in restorable


async def _mark_duplicates(
    tenant_session: AsyncSession, plans: list[ProductPlan], period_to: datetime | None
) -> int:
    """Строки, уже импортированные (ключ в external_refs) или совпадающие с нашим
    движением (товар, минута, количество, тип), — дубли; остальные — new_rows."""
    keys = [r.key for p in plans for r in p.rows]
    known: set[str] = set()
    for start in range(0, len(keys), 1000):
        known |= set(
            await tenant_session.scalars(
                select(ExternalRef.external_id).where(
                    ExternalRef.source == ImportSource.ALTEGIO,
                    ExternalRef.entity == MOVEMENT,
                    ExternalRef.external_id.in_(keys[start : start + 1000]),
                )
            )
        )
    matched = [p for p in plans if p.product is not None]
    own: Counter[tuple[uuid.UUID, datetime, Decimal, MovementType]] = Counter()
    if matched:
        minutes = [journal.minute(r.created_at) for p in matched for r in p.rows]
        rows = await tenant_session.execute(
            select(
                StockMovement.product_id,
                StockMovement.created_at,
                StockMovement.delta,
                StockMovement.type,
            ).where(
                StockMovement.product_id.in_([p.product.id for p in matched if p.product]),
                StockMovement.affects_stock.is_(True),
                StockMovement.created_at >= min(minutes),
                StockMovement.created_at < max(minutes) + timedelta(minutes=1),
            )
        )
        for product_id, created_at, delta, type_ in rows.all():
            own[(product_id, journal.minute(created_at), delta.normalize(), type_)] += 1
        # Наши движения после периода файла (кроме выравниваний импортов) — остаток
        # из файла устарел. Время в файле — до минуты, поэтому граница — следующая минута.
        if period_to is not None:
            changed = set(
                await tenant_session.scalars(
                    select(StockMovement.product_id)
                    .where(
                        StockMovement.product_id.in_([p.product.id for p in matched if p.product]),
                        StockMovement.affects_stock.is_(True),
                        StockMovement.import_batch_id.is_(None),
                        StockMovement.created_at
                        >= journal.minute(period_to) + timedelta(minutes=1),
                    )
                    .distinct()
                )
            )
            for plan in matched:
                plan.changed_after = plan.product is not None and plan.product.id in changed

    duplicates = 0
    for plan in plans:
        if plan.unit_conflict:
            continue
        for row in plan.rows:
            own_key = (
                (plan.product.id, journal.minute(row.created_at), row.delta.normalize(), row.type)
                if plan.product is not None
                else None
            )
            if row.key in known:
                duplicates += 1
            elif own_key is not None and own[own_key] > 0:
                own[own_key] -= 1
                duplicates += 1
            else:
                plan.new_rows.append(row)
    return duplicates


async def _plan(
    tenant_session: AsyncSession, file: UploadFile, warehouse: str | None, *, lock: bool
) -> Plan:
    parsed, errors = await _read(file)
    counts = Counter(r.warehouse for r in parsed)
    warehouses = counts.most_common()
    if warehouse is None:
        warehouse = warehouses[0][0] if warehouses else None
    elif warehouse not in counts:
        raise HTTPException(422, f"У файлі немає складу «{warehouse}»")
    rows = [r for r in parsed if r.warehouse == warehouse]

    groups: dict[str, list[journal.JournalRow]] = {}
    for row in rows:
        groups.setdefault(row.product_key, []).append(row)
    plans = [ProductPlan(name=g[0].product_name, unit=g[0].unit, rows=g) for g in groups.values()]
    await _match_products(tenant_session, plans, lock=lock)

    for plan in plans:
        units = {r.unit for r in plan.rows}
        product_unit = plan.product.unit if plan.product is not None else plan.unit
        if len(units) > 1 or product_unit not in units:
            plan.unit_conflict = True
            for r in plan.rows:
                errors.append(
                    f"Рядок {r.number}: одиниця «{journal.UNIT_EXPORT[r.unit]}» не збігається "
                    f"з одиницею товару «{plan.name}» ({journal.UNIT_EXPORT[product_unit]})"
                )
        plan.file_quantity = journal.latest(plan.rows).quantity_after

    period_to = max((r.created_at for r in rows), default=None)
    duplicates = await _mark_duplicates(tenant_session, plans, period_to)

    unknown = Counter(r.purpose for r in rows if not r.known_purpose)
    warnings = [
        f"Невідоме призначення «{name}» ({count} операцій): тип визначено за знаком кількості"
        for name, count in unknown.items()
    ]
    plans.sort(key=lambda p: p.name.lower())
    return Plan(
        warehouses=warehouses,
        warehouse=warehouse,
        rows=rows,
        products=plans,
        duplicates=duplicates,
        errors=errors,
        warnings=warnings,
    )


# --- Предпросмотр -------------------------------------------------------------


class WarehouseOut(ApiModel):
    name: str
    rows: int


class PurposeOut(ApiModel):
    name: str
    type: MovementType
    rows: int


class ProductMatchOut(ApiModel):
    product_id: uuid.UUID
    name: str
    by: Literal["ref", "name"]
    # false — товар удалён: история к нему добавится, остаток не выравнивается
    is_active: bool
    # true — карточку деактивировал откат импорта: импорт её восстановит и выровняет остаток
    restore: bool = False


class InventoryJournalProductOut(ApiModel):
    name: str
    unit: ProductUnit
    rows: int
    # null — товар будет создан
    match: ProductMatchOut | None
    current_quantity: Decimal
    file_quantity: Decimal
    # Остаток после импорта с «Оновити залишки за файлом»; без него остаток не меняется
    new_quantity: Decimal
    warnings: list[ProductWarning]


class InventoryJournalPreviewOut(ApiModel):
    period_from: datetime | None
    period_to: datetime | None
    warehouses: list[WarehouseOut]
    # Склад, по которому посчитан предпросмотр (остальные строки пропускаются)
    warehouse: str | None
    purposes: list[PurposeOut]
    products: list[InventoryJournalProductOut]
    # Операций к импорту (без дублей и ошибок)
    movements: int
    duplicates: int
    errors: list[str]
    warnings: list[str]


def _preview_out(plan: Plan) -> InventoryJournalPreviewOut:
    purposes: dict[str, PurposeOut] = {}
    for row in plan.rows:
        out = purposes.setdefault(row.purpose, PurposeOut(name=row.purpose, type=row.type, rows=0))
        out.rows += 1
    period_from, period_to = plan.period
    return InventoryJournalPreviewOut(
        period_from=period_from,
        period_to=period_to,
        warehouses=[WarehouseOut(name=name, rows=rows) for name, rows in plan.warehouses],
        warehouse=plan.warehouse,
        purposes=sorted(purposes.values(), key=lambda p: -p.rows),
        products=[
            InventoryJournalProductOut(
                name=p.name,
                unit=p.product.unit if p.product is not None else p.unit,
                rows=len(p.rows),
                match=(
                    ProductMatchOut(
                        product_id=p.product.id,
                        name=p.product.name,
                        by=p.match_by,
                        is_active=p.product.is_active,
                        restore=p.restores,
                    )
                    if p.product is not None and p.match_by is not None
                    else None
                ),
                current_quantity=p.current,
                file_quantity=p.file_quantity,
                new_quantity=p.new_quantity,
                warnings=p.warnings,
            )
            for p in plan.products
        ],
        movements=plan.movements,
        duplicates=plan.duplicates,
        errors=plan.errors,
        warnings=plan.warnings,
    )


@router.post(
    "/inventory/journal/import/preview", response_model=Envelope[InventoryJournalPreviewOut]
)
async def preview_journal_import(
    file: UploadFile,
    _admin: AdminUser,
    tenant_session: TenantSession,
    warehouse: Annotated[str | None, Form()] = None,
) -> Envelope[InventoryJournalPreviewOut]:
    """Проверка файла журнала: ничего не пишет. warehouse — склад файла (по умолчанию
    тот, где больше всего строк)."""
    plan = await _plan(tenant_session, file, warehouse, lock=False)
    return Envelope(data=_preview_out(plan))


# --- Импорт -------------------------------------------------------------------


class JournalImportOptions(ApiModel):
    warehouse: str | None = None
    update_balances: bool = True


class InventoryJournalImportOut(ApiModel):
    batch_id: uuid.UUID
    movements: int
    duplicates: int
    created_products: int
    adjusted_products: int
    restored_products: int = 0
    errors: list[str]


async def _next_sku(tenant_session: AsyncSession) -> int:
    skus = await tenant_session.scalars(
        select(Product.sku).where(Product.sku.ilike(f"{SKU_PREFIX}%"))
    )
    numbers = [int(s[len(SKU_PREFIX) :]) for s in skus if s[len(SKU_PREFIX) :].isdigit()]
    return max(numbers, default=0) + 1


def _unit_cost(plan: ProductPlan) -> Decimal | None:
    """Себестоимость за единицу: последний «Прихід товару» товара в файле, иначе последняя строка."""
    receipts = [r for r in plan.rows if r.purpose == journal.PURPOSE_RECEIPT]
    row = journal.latest(receipts or plan.rows)
    if row.cost_amount is None:
        return None
    return (row.cost_amount / abs(row.delta)).quantize(UNIT_STEP)


@router.post("/inventory/journal/import", response_model=Envelope[InventoryJournalImportOut])
async def import_journal(
    file: UploadFile,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
    options: Annotated[str | None, Form(description="JSON: {warehouse, updateBalances}")] = None,
) -> Envelope[InventoryJournalImportOut]:
    """Импорт журнала как истории — одна транзакция, один пакет (можно откатить)."""
    try:
        opts = JournalImportOptions.model_validate_json(options or "{}")
    except ValidationError:
        raise HTTPException(422, "Некоректні параметри імпорту") from None
    plan = await _plan(tenant_session, file, opts.warehouse, lock=True)
    batch = await imports.start_batch(
        tenant_session, kind=ImportKind.INVENTORY, file_name=file.filename, author=author
    )
    category_id: uuid.UUID | None = None
    sku = 0
    created = adjusted = restored = 0
    for p in plan.products:
        if p.unit_conflict:
            continue
        product = p.product
        if product is None:
            if category_id is None:
                category_id = (await _system_category(tenant_session)).id
                sku = await _next_sku(tenant_session)
            product = Product(
                name=p.name,
                sku=f"{SKU_PREFIX}{sku:06d}",
                unit=p.unit,
                category_id=category_id,
                quantity=Decimal(0),
                min_quantity=Decimal(0),
                cost_price=_unit_cost(p),
                is_active=True,
            )
            sku += 1
            tenant_session.add(product)
            await tenant_session.flush()
            p.product = product
            created += 1
        if p.restores:
            product.is_active = True
            await journal.forget_rollback(tenant_session, [product.id])
            restored += 1
        if p.match_by != "ref":
            await imports.put_ref(tenant_session, PRODUCT, p.rows[0].product_key, product.id, batch)
        for row in p.new_rows:
            movement = StockMovement(
                id=uuid.uuid4(),
                product_id=product.id,
                type=row.type,
                delta=row.delta,
                quantity_after=row.quantity_after,
                reason=row.comment,
                counterparty=row.counterparty,
                cost_amount=row.cost_amount,
                external_purpose=row.purpose or None,
                import_batch_id=batch.id,
                affects_stock=False,
                author_id=author.id,
                author_name=author.name,
                created_at=row.created_at,
            )
            tenant_session.add(movement)
            await imports.put_ref(tenant_session, MOVEMENT, row.key, movement.id, batch)
        target = p.new_quantity
        if opts.update_balances and p.aligns and target != product.quantity:
            alignment = _add_movement(
                tenant_session,
                product,
                type_=MovementType.ADJUSTMENT,
                delta=target - product.quantity,
                reason="Вирівнювання залишку за імпортом з Altegio",
                author_id=author.id,
                author_name=author.name,
            )
            alignment.import_batch_id = batch.id
            adjusted += 1

    stats = {
        "movements": plan.movements,
        "duplicates": plan.duplicates,
        "createdProducts": created,
        "adjustedProducts": adjusted,
        "restoredProducts": restored,
    }
    period_from, period_to = plan.period
    await imports.finish_batch(
        tenant_session,
        batch,
        stats=stats,
        errors=plan.errors + plan.warnings,
        period_from=period_from,
        period_to=period_to,
    )
    write_audit(
        tenant_session,
        entity="product",
        entity_id=batch.id,
        entity_name=(
            f"Імпорт журналу складу з Altegio: операцій {plan.movements}, "
            f"нових товарів {created}, вирівняно залишків {adjusted}"
        ),
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
        details={key: [None, value] for key, value in stats.items()},
    )
    await tenant_session.flush()
    return Envelope(
        data=InventoryJournalImportOut(
            batch_id=batch.id,
            movements=plan.movements,
            duplicates=plan.duplicates,
            created_products=created,
            adjusted_products=adjusted,
            restored_products=restored,
            errors=plan.errors + plan.warnings,
        )
    )


# --- Откат --------------------------------------------------------------------


@router.post("/inventory/imports/{batch_id}/rollback", response_model=Envelope[dict[str, int]])
async def rollback_journal_import(
    batch_id: uuid.UUID,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[dict[str, int]]:
    """Откат пакета: выравнивания отменяются обратным коригуванням, история удаляется,
    созданные пакетом товары без других движений — неактивны. Остаток уйдёт в минус — 409."""
    batch = await imports.lock_batch(tenant_session, batch_id, ImportKind.INVENTORY)
    alignments = list(
        await tenant_session.scalars(
            select(StockMovement).where(
                StockMovement.import_batch_id == batch.id,
                StockMovement.affects_stock.is_(True),
            )
        )
    )
    product_ids = {m.product_id for m in alignments}
    products: dict[uuid.UUID, Product] = {}
    if product_ids:
        products = {
            p.id: p
            for p in await tenant_session.scalars(
                select(Product)
                .where(Product.id.in_(product_ids))
                .order_by(Product.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        }
    short = [
        products[m.product_id].name
        for m in alignments
        if products[m.product_id].quantity - m.delta < 0
    ]
    if short:
        raise HTTPException(
            409,
            "Відкат зробить залишок від'ємним — товар уже витрачено: " + ", ".join(sorted(short)),
        )
    for m in alignments:
        reversal = _add_movement(
            tenant_session,
            products[m.product_id],
            type_=MovementType.ADJUSTMENT,
            delta=-m.delta,
            reason="Скасування вирівнювання: відкат імпорту з Altegio",
            author_id=author.id,
            author_name=author.name,
        )
        reversal.cancels_movement_id = m.id
        # Обратное выравнивание — тоже движение пакета: не считается «нашим изменением
        # после периода» при повторном импорте
        reversal.import_batch_id = batch.id
    removed = await tenant_session.execute(
        delete(StockMovement).where(
            StockMovement.import_batch_id == batch.id, StockMovement.affects_stock.is_(False)
        )
    )

    # Созданные пакетом: ссылка из пакета и карточка не старше пакета (одна транзакция —
    # одинаковый now()). Найденные по названию созданы раньше и не трогаются.
    created_ids = list(
        await tenant_session.scalars(
            select(Product.id)
            .join(
                ExternalRef,
                (ExternalRef.internal_id == Product.id)
                & (ExternalRef.entity == PRODUCT)
                & (ExternalRef.import_batch_id == batch.id),
            )
            .where(Product.created_at >= batch.created_at)
        )
    )
    deactivated: list[uuid.UUID] = []
    if created_ids:
        alignment_ids = [m.id for m in alignments]
        await tenant_session.flush()
        others = set(
            await tenant_session.scalars(
                select(StockMovement.product_id)
                .where(
                    StockMovement.product_id.in_(created_ids),
                    StockMovement.import_batch_id.is_distinct_from(batch.id),
                    StockMovement.cancels_movement_id.is_(None)
                    | StockMovement.cancels_movement_id.not_in(alignment_ids or [uuid.uuid4()]),
                )
                .distinct()
            )
        )
        for product in await tenant_session.scalars(
            select(Product).where(Product.id.in_(created_ids), Product.id.not_in(others))
        ):
            product.is_active = False
            deactivated.append(product.id)

    await imports.drop_refs(tenant_session, batch)
    # Метка «деактивирован откатом» — повторный импорт восстановит эти карточки
    for product_id in deactivated:
        await imports.put_ref(
            tenant_session, journal.ROLLBACK_MARK, str(product_id), product_id, batch
        )
    imports.mark_rolled_back(batch, author)
    stats: dict[str, int] = {
        "movements": removed.rowcount,  # type: ignore[attr-defined]
        "alignments": len(alignments),
        "deactivatedProducts": len(deactivated),
    }
    write_audit(
        tenant_session,
        entity="product",
        entity_id=batch.id,
        entity_name=f"Відкат імпорту журналу складу «{batch.file_name}»",
        action=AuditAction.DELETED,
        author_id=author.id,
        author_name=author.name,
        details={key: [value, None] for key, value in stats.items()},
    )
    await tenant_session.flush()
    return Envelope(data=stats)


# --- Экспорт ------------------------------------------------------------------


def _number(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


@router.get("/inventory/journal/export")
async def export_journal(
    _admin: AdminUser,
    tenant_session: TenantSession,
    master_session: MasterSession,
    salon_id: SalonId,
    date_from: Annotated[LocalDatetime, Query(alias="dateFrom")],
    date_to: Annotated[LocalDatetime, Query(alias="dateTo")],
) -> StreamingResponse:
    """Все движения склада за [dateFrom, dateTo), включая импортированные, — колонки Altegio."""
    if date_to <= date_from:
        raise HTTPException(422, "dateTo має бути пізніше за dateFrom")
    salon = await master_session.get(Salon, salon_id)
    warehouse = salon.name if salon is not None else ""
    rows = await tenant_session.execute(
        select(
            StockMovement,
            Product.name,
            Product.unit,
            Product.cost_price,
            Receipt.client_name,
            ReceiptProductLine.cost_amount,
            Record.client_name,
        )
        .join(Product, Product.id == StockMovement.product_id)
        .outerjoin(ReceiptProductLine, ReceiptProductLine.movement_id == StockMovement.id)
        .outerjoin(Receipt, Receipt.id == ReceiptProductLine.receipt_id)
        .outerjoin(Record, Record.id == StockMovement.record_id)
        .where(StockMovement.created_at >= date_from, StockMovement.created_at < date_to)
        .order_by(StockMovement.created_at.desc(), StockMovement.id)
    )

    def values(row: Any) -> list[Any]:
        m, name, unit, cost_price, receipt_client, line_cost, record_client = row
        counterparty = m.counterparty
        if counterparty is None and m.type == MovementType.SALE:
            counterparty = receipt_client
        if counterparty is None and m.type == MovementType.WRITE_OFF and m.record_id:
            counterparty = record_client
        cost = m.cost_amount
        if cost is None and m.type == MovementType.SALE:
            cost = line_cost
        if cost is None and cost_price is not None:
            cost = (abs(m.delta) * cost_price).quantize(journal.CENT)
        unit_name = journal.UNIT_EXPORT[unit]
        return [
            journal.local_text(m.created_at),
            counterparty,
            m.external_purpose or journal.export_purpose(m.type, m.record_id is not None),
            warehouse,
            m.reason,
            name,
            _number(m.delta),
            unit_name,
            _number(m.delta),
            unit_name,
            _number(cost),
            _number(m.quantity_after),
        ]

    last_day = to_local(date_to - timedelta(microseconds=1))
    filename = f"Складські_операції_з_{to_local(date_from):%d_%m_%Y}_по_{last_day:%d_%m_%Y}.xlsx"
    return xlsx_response("Складські операції", journal.COLUMNS, map(values, rows), filename)
