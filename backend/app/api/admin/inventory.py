"""Склад: товары, категории, движения остатков, импорт/экспорт, расходники записи.

Права (решение от 28.09.2026, web/docs/BACKEND.md):
- раздел целиком, включая цены товаров, — администратор и суперюзер;
- мастер — только выбор товара при списании (название, единица, остаток) и
  списание расходников по своей записи.

Остаток меняется только движениями; под блокировкой строки товара (FOR
UPDATE), чтобы параллельные списания не увели остаток в минус. Продажа (тип
sale) — только через оплату чека (app.services.product_sales).

Карточка (backend/docs/product-sales.md, раздел 2): цены — за единицу карточки,
package_price — цена упаковки; unit и package_volume у товара с движениями не
меняются (409 «Створіть нову картку»).
"""

import io
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BeforeValidator, Field
from sqlalchemy import ColumnElement, and_, case, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.deps import CurrentAuthor, ensure_own_record
from app.api.schemas import ApiModel, Envelope, PersonRef, page_meta
from app.api.security import AdminUser, CurrentUser, require_salon_access
from app.models.shard import (
    AuditAction,
    InventoryCategory,
    MovementType,
    Product,
    ProductSaleMode,
    ProductUnit,
    Record,
    RecordStatus,
    StockMovement,
)
from app.services.audit import diff_fields, write_audit
from app.services.inventory_journal import forget_rollback
from app.services.product_sales import UNIT_NAMES, ProductSale
from app.tenancy.deps import TenantSession

router = APIRouter(tags=["inventory"], dependencies=[Depends(require_salon_access)])


class StockStatus(StrEnum):
    IN_STOCK = "in_stock"
    LOW = "low"
    OUT = "out"


def _stock_status(product: Product) -> StockStatus:
    if product.quantity <= 0:
        return StockStatus.OUT
    if product.quantity <= product.min_quantity:
        return StockStatus.LOW
    return StockStatus.IN_STOCK


def _stock_status_filter(value: StockStatus) -> ColumnElement[bool]:
    if value == StockStatus.OUT:
        return Product.quantity <= 0
    if value == StockStatus.LOW:
        return (Product.quantity > 0) & (Product.quantity <= Product.min_quantity)
    return Product.quantity > Product.min_quantity


# --- Схемы ------------------------------------------------------------------


class ProductOut(ApiModel):
    id: uuid.UUID
    name: str
    unit: ProductUnit
    quantity: Decimal
    stock_status: StockStatus
    # Для мастера (выбор при списании) — null
    sku: str | None = None
    barcode: str | None = None
    category: PersonRef | None = None
    package_volume: Decimal | None = None
    min_quantity: Decimal | None = None
    # Цены — за единицу карточки; package_price — за упаковку
    cost_price: Decimal | None = None
    sale_price: Decimal | None = None
    package_price: Decimal | None = None
    description: str | None = None
    is_active: bool = True
    created_at: datetime | None = None
    # Есть движения — unit и package_volume заблокированы
    has_movements: bool | None = None


def _product_out(
    product: Product,
    categories: dict[uuid.UUID, str],
    *,
    full: bool,
    has_movements: bool | None = None,
) -> ProductOut:
    out = ProductOut(
        id=product.id,
        name=product.name,
        unit=product.unit,
        quantity=product.quantity,
        stock_status=_stock_status(product),
    )
    if full:
        out.sku = product.sku
        out.barcode = product.barcode
        out.category = PersonRef(
            id=str(product.category_id), name=categories.get(product.category_id)
        )
        out.package_volume = product.package_volume
        out.min_quantity = product.min_quantity
        out.cost_price = product.cost_price
        out.sale_price = product.sale_price
        out.package_price = product.package_price
        out.description = product.description
        out.is_active = product.is_active
        out.created_at = product.created_at
        out.has_movements = has_movements
    return out


async def _with_movements(
    tenant_session: AsyncSession, product_ids: list[uuid.UUID]
) -> set[uuid.UUID]:
    """Товары из списка, у которых есть движения."""
    if not product_ids:
        return set()
    rows = await tenant_session.scalars(
        select(StockMovement.product_id).where(StockMovement.product_id.in_(product_ids)).distinct()
    )
    return set(rows)


async def _has_movements(tenant_session: AsyncSession, product_id: uuid.UUID) -> bool:
    return bool(
        await tenant_session.scalar(select(exists().where(StockMovement.product_id == product_id)))
    )


async def _full_out(tenant_session: AsyncSession, product: Product) -> ProductOut:
    return _product_out(
        product,
        await _category_names(tenant_session),
        full=True,
        has_movements=await _has_movements(tenant_session, product.id),
    )


def card_error(
    unit: ProductUnit, package_volume: Decimal | None, package_price: Decimal | None
) -> str | None:
    """Правила карточки: у штучного товара нет упаковки; цена упаковки требует объёма."""
    if unit == ProductUnit.PCS and (package_volume is not None or package_price is not None):
        return "У штучного товару немає об'єму та ціни упаковки"
    if package_price is not None and package_volume is None:
        return "Ціна упаковки потребує об'єму упаковки"
    return None


LOCKED_CARD = "Одиницю та об'єм упаковки товару з рухами змінити не можна — створіть нову картку"


def changes_unit(product: Product, unit: ProductUnit, package_volume: Decimal | None) -> bool:
    """Меняются ли единица или объём упаковки (сравнение по значению)."""
    return unit != product.unit or package_volume != product.package_volume


async def _category_names(tenant_session: AsyncSession) -> dict[uuid.UUID, str]:
    rows = await tenant_session.execute(select(InventoryCategory.id, InventoryCategory.name))
    return {category_id: name for category_id, name in rows.all()}


async def _system_category(tenant_session: AsyncSession) -> InventoryCategory:
    category = await tenant_session.scalar(
        select(InventoryCategory).where(InventoryCategory.is_system.is_(True))
    )
    if category is None:
        category = InventoryCategory(name="Без категорії", is_system=True)
        tenant_session.add(category)
        await tenant_session.flush()
    return category


async def _get_product(
    tenant_session: AsyncSession, product_id: uuid.UUID, *, for_update: bool = False
) -> Product:
    query = select(Product).where(Product.id == product_id)
    if for_update:
        query = query.with_for_update()
    product = await tenant_session.scalar(query)
    if product is None:
        raise HTTPException(404, "Товар не знайдено")
    return product


def _product_title(product: Product) -> str:
    return f"Товар «{product.name}» ({product.sku})"


# --- Товары -----------------------------------------------------------------


SORTS = {
    "name": Product.name,
    "sku": Product.sku,
    "quantity": Product.quantity,
    "createdAt": Product.created_at,
}

# Маржа = (ціна продажу − собівартість) / ціна продажу; без одной из цен или
# при нулевой цене продажу — NULL (в конце при любом направлении)
MARGIN = case(
    (
        and_(
            Product.sale_price.is_not(None),
            Product.cost_price.is_not(None),
            Product.sale_price > 0,
        ),
        (Product.sale_price - Product.cost_price) / Product.sale_price,
    ),
    else_=None,
)


def normalize_barcode(value: str | None) -> str | None:
    """Пробелы по краям обрезаются, пустая строка — null."""
    if value is None:
        return None
    value = value.strip()
    return value or None


def _barcode(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Штрихкод має бути рядком")  # noqa: TRY004 — pydantic ждёт ValueError (→ 422)
    barcode = normalize_barcode(value)
    if barcode is not None and len(barcode) > 64:
        raise ValueError("Штрихкод — не довше 64 символів")
    return barcode


Barcode = Annotated[str | None, BeforeValidator(_barcode)]


@router.get("/inventory/products", response_model=Envelope[list[ProductOut]])
async def list_products(
    user: CurrentUser,
    tenant_session: TenantSession,
    query_text: Annotated[str | None, Query(alias="query")] = None,
    category_id: Annotated[uuid.UUID | None, Query(alias="categoryId")] = None,
    stock_status: Annotated[StockStatus | None, Query(alias="stockStatus")] = None,
    include_inactive: Annotated[bool, Query(alias="includeInactive")] = False,
    sort: str = "name",
    desc: bool = False,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=500)] = 50,
) -> Envelope[list[ProductOut]]:
    """Список товаров. Мастеру — только активные и только название, единица, остаток."""
    query = select(Product)
    if user.is_master or not include_inactive:
        query = query.where(Product.is_active.is_(True))
    if query_text:
        pattern = f"%{query_text}%"
        query = query.where(
            or_(
                Product.name.ilike(pattern),
                Product.sku.ilike(pattern),
                Product.barcode.ilike(pattern),
            )
        )
    if category_id is not None:
        query = query.where(Product.category_id == category_id)
    if stock_status is not None:
        query = query.where(_stock_status_filter(stock_status))

    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    order: ColumnElement[Any]
    if sort == "margin":
        order = (MARGIN.desc() if desc else MARGIN.asc()).nulls_last()
    else:
        column = SORTS.get(sort, Product.name)
        order = column.desc() if desc else column.asc()
    products = list(
        await tenant_session.scalars(
            query.order_by(order, Product.name).offset((page - 1) * per_page).limit(per_page)
        )
    )
    categories = await _category_names(tenant_session) if user.is_admin else {}
    moved = (
        await _with_movements(tenant_session, [p.id for p in products]) if user.is_admin else set()
    )
    return Envelope(
        data=[
            _product_out(p, categories, full=user.is_admin, has_movements=p.id in moved)
            for p in products
        ],
        meta=page_meta(page, per_page, total or 0),
    )


class InventorySummaryOut(ApiModel):
    total: int
    low: int
    out: int
    stock_value: Decimal


@router.get("/inventory/summary", response_model=Envelope[InventorySummaryOut])
async def inventory_summary(
    _admin: AdminUser, tenant_session: TenantSession
) -> Envelope[InventorySummaryOut]:
    total, low, out, value = (
        await tenant_session.execute(
            select(
                func.count(),
                func.count().filter(
                    (Product.quantity > 0) & (Product.quantity <= Product.min_quantity)
                ),
                func.count().filter(Product.quantity <= 0),
                func.coalesce(
                    func.sum(
                        case(
                            (Product.quantity > 0, Product.quantity * Product.cost_price),
                            else_=0,
                        )
                    ),
                    0,
                ),
            ).where(Product.is_active.is_(True))
        )
    ).one()
    return Envelope(
        data=InventorySummaryOut(
            total=total, low=low, out=out, stock_value=Decimal(value).quantize(Decimal("0.01"))
        )
    )


@router.get("/inventory/products/{product_id}", response_model=Envelope[ProductOut])
async def get_product(
    product_id: uuid.UUID, _admin: AdminUser, tenant_session: TenantSession
) -> Envelope[ProductOut]:
    product = await _get_product(tenant_session, product_id)
    return Envelope(data=await _full_out(tenant_session, product))


UnitPrice = Annotated[Decimal | None, Field(ge=0, max_digits=12, decimal_places=4)]
PackagePrice = Annotated[Decimal | None, Field(ge=0, max_digits=12, decimal_places=2)]


class ProductCreateIn(ApiModel):
    name: str = Field(min_length=1, max_length=255)
    sku: str = Field(min_length=1, max_length=64)
    # Любая строка до 64 символов; уникален в салоне без учёта регистра
    barcode: Barcode = None
    # Не указана — «Без категорії»
    category_id: uuid.UUID | None = None
    unit: ProductUnit = ProductUnit.PCS
    package_volume: Decimal | None = Field(default=None, gt=0)
    # Начальный остаток — оформляется движением «надходження»
    quantity: Decimal = Field(default=Decimal(0), ge=0)
    min_quantity: Decimal = Field(default=Decimal(0), ge=0)
    # За единицу карточки (за мл, г, л, кг или шт)
    cost_price: UnitPrice = None
    sale_price: UnitPrice = None
    # Цена упаковки; требует packageVolume
    package_price: PackagePrice = None
    description: str | None = Field(default=None, max_length=2000)


async def _ensure_sku_free(
    tenant_session: AsyncSession, sku: str, exclude_id: uuid.UUID | None = None
) -> None:
    query = select(Product.id).where(func.lower(Product.sku) == sku.lower())
    if exclude_id is not None:
        query = query.where(Product.id != exclude_id)
    if await tenant_session.scalar(query) is not None:
        raise HTTPException(409, "Товар з таким артикулом уже існує")


async def _ensure_barcode_free(
    tenant_session: AsyncSession, barcode: str | None, exclude_id: uuid.UUID | None = None
) -> None:
    if barcode is None:
        return
    query = select(Product.id).where(func.lower(Product.barcode) == barcode.lower())
    if exclude_id is not None:
        query = query.where(Product.id != exclude_id)
    if await tenant_session.scalar(query) is not None:
        raise HTTPException(409, "Товар з таким штрихкодом вже існує")


async def _ensure_category(tenant_session: AsyncSession, category_id: uuid.UUID) -> None:
    if await tenant_session.get(InventoryCategory, category_id) is None:
        raise HTTPException(422, "Категорію не знайдено")


def _add_movement(
    tenant_session: AsyncSession,
    product: Product,
    *,
    type_: MovementType,
    delta: Decimal,
    reason: str | None,
    author_id: uuid.UUID | None,
    author_name: str | None,
    record_id: uuid.UUID | None = None,
) -> StockMovement:
    product.quantity = product.quantity + delta
    movement = StockMovement(
        product_id=product.id,
        type=type_,
        delta=delta,
        quantity_after=product.quantity,
        reason=reason,
        record_id=record_id,
        author_id=author_id,
        author_name=author_name,
    )
    tenant_session.add(movement)
    return movement


@router.post(
    "/inventory/products", response_model=Envelope[ProductOut], status_code=status.HTTP_201_CREATED
)
async def create_product(
    body: ProductCreateIn,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[ProductOut]:
    if error := card_error(body.unit, body.package_volume, body.package_price):
        raise HTTPException(422, error)
    await _ensure_sku_free(tenant_session, body.sku)
    await _ensure_barcode_free(tenant_session, body.barcode)
    if body.category_id is not None:
        await _ensure_category(tenant_session, body.category_id)
        category_id = body.category_id
    else:
        category_id = (await _system_category(tenant_session)).id

    product = Product(
        **body.model_dump(by_alias=False, exclude={"quantity", "category_id"}),
        category_id=category_id,
        quantity=Decimal(0),
    )
    tenant_session.add(product)
    await tenant_session.flush()
    if body.quantity > 0:
        _add_movement(
            tenant_session,
            product,
            type_=MovementType.RECEIPT,
            delta=body.quantity,
            reason="Початковий залишок",
            author_id=author.id,
            author_name=author.name,
        )
    write_audit(
        tenant_session,
        entity="product",
        entity_id=product.id,
        entity_name=_product_title(product),
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    await tenant_session.flush()
    await tenant_session.refresh(product, attribute_names=["created_at"])
    return Envelope(data=await _full_out(tenant_session, product))


class ProductPatchIn(ApiModel):
    """Остаток здесь не меняется — только движениями."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    sku: str | None = Field(default=None, min_length=1, max_length=64)
    # null — очистить
    barcode: Barcode = None
    category_id: uuid.UUID | None = None
    # У товара с движениями не меняются (409)
    unit: ProductUnit | None = None
    package_volume: Decimal | None = Field(default=None, gt=0)
    min_quantity: Decimal | None = Field(default=None, ge=0)
    cost_price: UnitPrice = None
    sale_price: UnitPrice = None
    package_price: PackagePrice = None
    description: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None


@router.patch("/inventory/products/{product_id}", response_model=Envelope[ProductOut])
async def patch_product(
    product_id: uuid.UUID,
    body: ProductPatchIn,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[ProductOut]:
    product = await _get_product(tenant_session, product_id)
    updates = body.model_dump(exclude_unset=True, by_alias=False)
    for required in ("name", "sku", "category_id", "unit", "min_quantity", "is_active"):
        if required in updates and updates[required] is None:
            raise HTTPException(422, f"Поле {required} не можна очистити")
    if updates.get("sku"):
        await _ensure_sku_free(tenant_session, updates["sku"], exclude_id=product.id)
    if updates.get("barcode"):
        await _ensure_barcode_free(tenant_session, updates["barcode"], exclude_id=product.id)
    if updates.get("category_id"):
        await _ensure_category(tenant_session, updates["category_id"])
    unit = updates.get("unit", product.unit)
    volume = updates.get("package_volume", product.package_volume)
    if changes_unit(product, unit, volume) and await _has_movements(tenant_session, product.id):
        raise HTTPException(409, LOCKED_CARD)
    if error := card_error(unit, volume, updates.get("package_price", product.package_price)):
        raise HTTPException(422, error)

    changes = diff_fields(product, updates)
    for field, value in updates.items():
        setattr(product, field, value)
    if "is_active" in updates:
        # Активность поменяли вручную — импорт журнала больше не восстанавливает карточку сам
        await forget_rollback(tenant_session, [product.id])
    if changes:
        write_audit(
            tenant_session,
            entity="product",
            entity_id=product.id,
            entity_name=_product_title(product),
            action=AuditAction.UPDATED,
            author_id=author.id,
            author_name=author.name,
            details=changes,
        )
    return Envelope(data=await _full_out(tenant_session, product))


@router.delete("/inventory/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(
    product_id: uuid.UUID,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> None:
    """Мягкое удаление: на товар ссылается история движений."""
    product = await _get_product(tenant_session, product_id)
    product.is_active = False
    await forget_rollback(tenant_session, [product.id])
    write_audit(
        tenant_session,
        entity="product",
        entity_id=product.id,
        entity_name=_product_title(product),
        action=AuditAction.DELETED,
        author_id=author.id,
        author_name=author.name,
    )


# --- Движения ---------------------------------------------------------------


class ProductSaleIn(ApiModel):
    """Позиция продажи в чеке (product-sales.md, раздел 3): бутылки и штуки — целые."""

    product_id: uuid.UUID
    mode: ProductSaleMode
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)

    def to_sale(self) -> ProductSale:
        return ProductSale(product_id=self.product_id, mode=self.mode, quantity=self.quantity)


class MovementIn(ApiModel):
    # sale — только оплатой чека, вручную — 422
    type: MovementType
    # receipt / write_off — количество (> 0); adjustment — фактический остаток (≥ 0)
    quantity: Decimal = Field(ge=0)
    reason: str | None = Field(default=None, max_length=500)


class MovementOut(ApiModel):
    id: uuid.UUID
    product_id: uuid.UUID
    type: MovementType
    delta: Decimal
    quantity_after: Decimal
    reason: str | None
    record_id: uuid.UUID | None
    author: PersonRef
    created_at: datetime
    # Импорт журнала из Altegio (altegio-inventory.md): false — историческая операция,
    # остаток не меняла; quantity_after — как в файле. Отменить её нельзя
    affects_stock: bool = True
    import_batch_id: uuid.UUID | None = None
    counterparty: str | None = None
    cost_amount: Decimal | None = None
    external_purpose: str | None = None


def _movement_out(m: StockMovement) -> MovementOut:
    return MovementOut(
        id=m.id,
        product_id=m.product_id,
        type=m.type,
        delta=m.delta,
        quantity_after=m.quantity_after,
        reason=m.reason,
        record_id=m.record_id,
        author=PersonRef(id=str(m.author_id) if m.author_id else None, name=m.author_name),
        created_at=m.created_at,
        affects_stock=m.affects_stock,
        import_batch_id=m.import_batch_id,
        counterparty=m.counterparty,
        cost_amount=m.cost_amount,
        external_purpose=m.external_purpose,
    )


def _movement_delta(product: Product, body: MovementIn) -> Decimal:
    if body.type == MovementType.ADJUSTMENT:
        return body.quantity - product.quantity
    if body.quantity <= 0:
        raise HTTPException(422, "Кількість має бути більшою за нуль")
    if body.type == MovementType.WRITE_OFF:
        if body.quantity > product.quantity:
            raise HTTPException(
                409,
                f"Недостатньо товару: в наявності {product.quantity} {UNIT_NAMES[product.unit]}",
            )
        return -body.quantity
    return body.quantity


async def _saved_movement(tenant_session: AsyncSession, movement: StockMovement) -> MovementOut:
    await tenant_session.flush()
    await tenant_session.refresh(movement, attribute_names=["created_at"])
    return _movement_out(movement)


@router.post(
    "/inventory/products/{product_id}/movements",
    response_model=Envelope[MovementOut],
    status_code=status.HTTP_201_CREATED,
)
async def create_movement(
    product_id: uuid.UUID,
    body: MovementIn,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[MovementOut]:
    if body.type == MovementType.SALE:
        # _movement_delta сочла бы её приходом; продажа — только оплатой чека
        raise HTTPException(422, "Продаж оформлюється лише оплатою чека")
    product = await _get_product(tenant_session, product_id, for_update=True)
    if not product.is_active:
        raise HTTPException(409, "Товар видалено")
    delta = _movement_delta(product, body)
    movement = _add_movement(
        tenant_session,
        product,
        type_=body.type,
        delta=delta,
        reason=body.reason,
        author_id=author.id,
        author_name=author.name,
    )
    write_audit(
        tenant_session,
        entity="product",
        entity_id=product.id,
        entity_name=_product_title(product),
        action=AuditAction.UPDATED,
        author_id=author.id,
        author_name=author.name,
        details={"quantity": [str(product.quantity - delta), str(product.quantity)]},
    )
    return Envelope(data=await _saved_movement(tenant_session, movement))


@router.get(
    "/inventory/products/{product_id}/movements", response_model=Envelope[list[MovementOut]]
)
async def list_movements(
    product_id: uuid.UUID,
    _admin: AdminUser,
    tenant_session: TenantSession,
    page: int = 1,
    per_page: Annotated[int, Query(alias="perPage", le=200)] = 50,
) -> Envelope[list[MovementOut]]:
    await _get_product(tenant_session, product_id)
    query = select(StockMovement).where(StockMovement.product_id == product_id)
    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    movements = await tenant_session.scalars(
        query.order_by(StockMovement.created_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    return Envelope(
        data=[_movement_out(m) for m in movements], meta=page_meta(page, per_page, total or 0)
    )


# --- Категории --------------------------------------------------------------


class CategoryOut(ApiModel):
    id: uuid.UUID
    name: str
    is_system: bool
    products_count: int


@router.get("/inventory/categories", response_model=Envelope[list[CategoryOut]])
async def list_categories(
    _admin: AdminUser, tenant_session: TenantSession
) -> Envelope[list[CategoryOut]]:
    counts: dict[uuid.UUID, int] = {
        category_id: count
        for category_id, count in (
            await tenant_session.execute(
                select(Product.category_id, func.count())
                .where(Product.is_active.is_(True))
                .group_by(Product.category_id)
            )
        ).all()
    }
    categories = await tenant_session.scalars(
        select(InventoryCategory).order_by(
            InventoryCategory.is_system.desc(), InventoryCategory.name
        )
    )
    return Envelope(
        data=[
            CategoryOut(
                id=c.id, name=c.name, is_system=c.is_system, products_count=counts.get(c.id, 0)
            )
            for c in categories
        ]
    )


class CategoryIn(ApiModel):
    name: str = Field(min_length=1, max_length=128)


async def _ensure_category_name_free(
    tenant_session: AsyncSession, name: str, exclude_id: uuid.UUID | None = None
) -> None:
    query = select(InventoryCategory.id).where(
        func.lower(InventoryCategory.name) == name.strip().lower()
    )
    if exclude_id is not None:
        query = query.where(InventoryCategory.id != exclude_id)
    if await tenant_session.scalar(query) is not None:
        raise HTTPException(409, "Категорія з такою назвою вже існує")


@router.post(
    "/inventory/categories",
    response_model=Envelope[CategoryOut],
    status_code=status.HTTP_201_CREATED,
)
async def create_category(
    body: CategoryIn,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[CategoryOut]:
    await _ensure_category_name_free(tenant_session, body.name)
    category = InventoryCategory(name=body.name.strip(), is_system=False)
    tenant_session.add(category)
    await tenant_session.flush()
    write_audit(
        tenant_session,
        entity="product",
        entity_id=category.id,
        entity_name=f"Категорія складу «{category.name}»",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
    )
    return Envelope(
        data=CategoryOut(id=category.id, name=category.name, is_system=False, products_count=0)
    )


async def _get_editable_category(
    tenant_session: AsyncSession, category_id: uuid.UUID
) -> InventoryCategory:
    category = await tenant_session.get(InventoryCategory, category_id)
    if category is None:
        raise HTTPException(404, "Категорію не знайдено")
    if category.is_system:
        raise HTTPException(409, "Системну категорію не можна змінити чи видалити")
    return category


@router.patch("/inventory/categories/{category_id}", response_model=Envelope[CategoryOut])
async def rename_category(
    category_id: uuid.UUID,
    body: CategoryIn,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[CategoryOut]:
    category = await _get_editable_category(tenant_session, category_id)
    await _ensure_category_name_free(tenant_session, body.name, exclude_id=category.id)
    old = category.name
    category.name = body.name.strip()
    write_audit(
        tenant_session,
        entity="product",
        entity_id=category.id,
        entity_name=f"Категорія складу «{category.name}»",
        action=AuditAction.UPDATED,
        author_id=author.id,
        author_name=author.name,
        details={"name": [old, category.name]},
    )
    count = await tenant_session.scalar(
        select(func.count()).where(Product.category_id == category.id, Product.is_active.is_(True))
    )
    return Envelope(
        data=CategoryOut(
            id=category.id, name=category.name, is_system=False, products_count=count or 0
        )
    )


class CategoryDeleteMode(StrEnum):
    DELETE_PRODUCTS = "delete_products"
    MOVE_TO_UNCATEGORIZED = "move_to_uncategorized"


@router.delete("/inventory/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(
    category_id: uuid.UUID,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
    mode: CategoryDeleteMode = CategoryDeleteMode.MOVE_TO_UNCATEGORIZED,
) -> None:
    """Удаление категории. Товары переносятся в «Без категорії»; при
    mode=delete_products они ещё и удаляются (мягко — история движений остаётся).
    """
    category = await _get_editable_category(tenant_session, category_id)
    uncategorized = await _system_category(tenant_session)
    values: dict[str, Any] = {"category_id": uncategorized.id}
    if mode == CategoryDeleteMode.DELETE_PRODUCTS:
        values["is_active"] = False
        await forget_rollback(
            tenant_session,
            list(
                await tenant_session.scalars(
                    select(Product.id).where(Product.category_id == category.id)
                )
            ),
        )
    moved = await tenant_session.execute(
        update(Product).where(Product.category_id == category.id).values(**values)
    )
    await tenant_session.delete(category)
    write_audit(
        tenant_session,
        entity="product",
        entity_id=category.id,
        entity_name=f"Категорія складу «{category.name}»",
        action=AuditAction.DELETED,
        author_id=author.id,
        author_name=author.name,
        details={"products": [moved.rowcount, mode.value]},  # type: ignore[attr-defined]
    )


# --- Импорт / экспорт -------------------------------------------------------

# Колонки шаблона (в этом порядке — экспорт и шаблон фронта). Импорт читает
# колонки по заголовкам; файл без распознанных заголовков читается по старой
# раскладке LEGACY_IMPORT_COLUMNS (без штрихкода и цены упаковки). «Залишок» и
# «Мін. залишок» — в единице карточки
IMPORT_COLUMNS = {
    "name": "Назва",
    "sku": "Артикул",
    "barcode": "Штрихкод",
    "category": "Категорія",
    "unit": "Одиниця",
    "package_volume": "Об'єм упаковки",
    "quantity": "Залишок",
    "min_quantity": "Мін. залишок",
    "cost_price": "Собівартість",
    "sale_price": "Ціна продажу",
    "package_price": "Ціна упаковки",
    "description": "Опис",
}
LEGACY_IMPORT_COLUMNS = [key for key in IMPORT_COLUMNS if key not in ("barcode", "package_price")]
_HEADER_ALIASES = {"одиниця виміру": "unit"}


def _header_key(value: Any) -> str | None:
    text = str(value or "").strip().casefold().replace("’", "'").replace("ʼ", "'")
    by_title = {title.casefold(): key for key, title in IMPORT_COLUMNS.items()}
    return by_title.get(text) or _HEADER_ALIASES.get(text)


def _column_map(header: tuple[Any, ...]) -> dict[str, int]:
    """Поле → индекс колонки по заголовкам; не распознаны — старая раскладка."""
    found = {key: i for i, cell in enumerate(header) if (key := _header_key(cell))}
    if "name" in found and "sku" in found:
        return found
    return {key: i for i, key in enumerate(LEGACY_IMPORT_COLUMNS)}


UNITS_BY_NAME = {
    **{name: unit for unit, name in UNIT_NAMES.items()},
    **{u.value: u for u in ProductUnit},
}


class ImportReportOut(ApiModel):
    created: int
    updated: int
    errors: list[str]


def _decimal(value: Any, field: str, row: int) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        result = Decimal(str(value).replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        raise ValueError(f"Рядок {row}: «{field}» — не число") from None
    if result < 0:
        raise ValueError(f"Рядок {row}: «{field}» не може бути від'ємним")
    return result


@router.post("/inventory/import", response_model=Envelope[ImportReportOut])
async def import_products(
    file: UploadFile,
    _admin: AdminUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[ImportReportOut]:
    """Импорт из Excel: первая строка — заголовки (IMPORT_COLUMNS, порядок любой).

    Товар ищется по артикулу: новый — создаётся, существующий — обновляется;
    отличие остатка оформляется коригуванням. Неизвестная категория создаётся.
    Штрихкод необязателен; занятый другим товаром — ошибка строки, строка
    пропускается; пустая ячейка у существующего товара штрихкод не стирает.
    Так же цена упаковки: нет колонки или пустая ячейка — цена не меняется.
    Смена единицы или объёма у товара с движениями — ошибка строки.
    """
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(await file.read()), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - openpyxl raises assorted exceptions for malformed uploads
        raise HTTPException(422, "Не вдалося прочитати файл — очікується .xlsx")

    categories = {
        c.name.lower(): c for c in await tenant_session.scalars(select(InventoryCategory))
    }
    uncategorized = await _system_category(tenant_session)
    created = updated = 0
    errors: list[str] = []
    rows = wb.active.iter_rows(values_only=True)
    columns = _column_map(next(rows, ()))
    for i, raw in enumerate(rows, start=2):
        if all(v is None or str(v).strip() == "" for v in raw):
            continue

        def cell(key: str, raw: tuple[Any, ...] = raw) -> Any:
            index = columns.get(key)
            return raw[index] if index is not None and index < len(raw) else None

        def text(key: str) -> str:
            value = cell(key)
            return str(value).strip() if value is not None else ""

        name, sku, category_name, unit_name = (
            text("name"),
            text("sku"),
            text("category"),
            text("unit"),
        )
        if not name or not sku:
            errors.append(f"Рядок {i}: потрібні назва і артикул")
            continue
        unit = UNITS_BY_NAME.get(unit_name.lower() or "шт")
        if unit is None:
            errors.append(f"Рядок {i}: невідома одиниця «{unit_name}»")
            continue
        try:
            volume, quantity, min_quantity, cost, price, package_price = (
                _decimal(cell(key), IMPORT_COLUMNS[key], i)
                for key in (
                    "package_volume",
                    "quantity",
                    "min_quantity",
                    "cost_price",
                    "sale_price",
                    "package_price",
                )
            )
        except ValueError as exc:
            errors.append(str(exc))
            continue
        barcode = normalize_barcode(text("barcode"))
        if barcode is not None and len(barcode) > 64:
            errors.append(f"Рядок {i}: штрихкод довший за 64 символи")
            continue

        product = await tenant_session.scalar(
            select(Product).where(func.lower(Product.sku) == sku.lower()).with_for_update()
        )
        # Пустая ячейка (или нет колонки) у существующего товара цену упаковки не стирает
        if package_price is None and product is not None:
            package_price = product.package_price
        if (
            product is not None
            and changes_unit(product, unit, volume)
            and await _has_movements(tenant_session, product.id)
        ):
            errors.append(f"Рядок {i}: {LOCKED_CARD}")
            continue
        if error := card_error(unit, volume, package_price):
            errors.append(f"Рядок {i}: {error}")
            continue
        if barcode is not None:
            owner_query = select(Product).where(func.lower(Product.barcode) == barcode.lower())
            if product is not None:
                owner_query = owner_query.where(Product.id != product.id)
            owner = await tenant_session.scalar(owner_query)
            if owner is not None:
                errors.append(
                    f"Рядок {i}: штрихкод «{barcode}» вже є у товару «{owner.name}» ({owner.sku})"
                )
                continue

        category = uncategorized
        if category_name:
            found = categories.get(category_name.lower())
            if found is None:
                found = InventoryCategory(name=category_name, is_system=False)
                tenant_session.add(found)
                await tenant_session.flush()
                categories[category_name.lower()] = found
            category = found

        fields = {
            "name": name,
            "category_id": category.id,
            "unit": unit,
            "package_volume": volume,
            "min_quantity": min_quantity or Decimal(0),
            "cost_price": cost,
            "sale_price": price,
            "package_price": package_price,
            "description": text("description") or None,
        }
        # Пустая ячейка штрихкода у существующего товара его не стирает
        if barcode is not None or product is None:
            fields["barcode"] = barcode
        if product is None:
            product = Product(sku=sku, quantity=Decimal(0), is_active=True, **fields)
            tenant_session.add(product)
            await tenant_session.flush()
            created += 1
        else:
            for field, value in fields.items():
                setattr(product, field, value)
            product.is_active = True
            await forget_rollback(tenant_session, [product.id])
            await tenant_session.flush()
            updated += 1
        if quantity is not None and quantity != product.quantity:
            _add_movement(
                tenant_session,
                product,
                type_=(MovementType.RECEIPT if product.quantity == 0 else MovementType.ADJUSTMENT),
                delta=quantity - product.quantity,
                reason="Імпорт з Excel",
                author_id=author.id,
                author_name=author.name,
            )

    write_audit(
        tenant_session,
        entity="product",
        entity_id="import",
        entity_name=f"Імпорт складу з Excel: створено {created}, оновлено {updated}",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
        details={"created": [None, created], "updated": [None, updated]},
    )
    return Envelope(data=ImportReportOut(created=created, updated=updated, errors=errors))


EXPORT_BLOCKS = {
    "main": ["Назва", "Артикул", "Штрихкод", "Категорія", "Одиниця"],
    "stock": ["Об'єм упаковки", "Залишок", "Мін. залишок", "Статус"],
    "finance": ["Собівартість", "Ціна продажу", "Ціна упаковки", "Вартість залишку"],
    "description": ["Опис"],
}
STATUS_NAMES = {
    StockStatus.IN_STOCK: "В наявності",
    StockStatus.LOW: "Закінчується",
    StockStatus.OUT: "Немає",
}


def _export_values(block: str, p: Product, categories: dict[uuid.UUID, str]) -> list[Any]:
    if block == "main":
        return [p.name, p.sku, p.barcode, categories.get(p.category_id), UNIT_NAMES[p.unit]]
    if block == "stock":
        return [
            float(p.package_volume) if p.package_volume is not None else None,
            float(p.quantity),
            float(p.min_quantity),
            STATUS_NAMES[_stock_status(p)],
        ]
    if block == "finance":
        return [
            float(p.cost_price) if p.cost_price is not None else None,
            float(p.sale_price) if p.sale_price is not None else None,
            float(p.package_price) if p.package_price is not None else None,
            float(p.cost_price * p.quantity) if p.cost_price is not None else None,
        ]
    return [p.description]


@router.get("/inventory/export")
async def export_products(
    _admin: AdminUser,
    tenant_session: TenantSession,
    blocks: str = "main,stock,finance,description",
    category_id: Annotated[uuid.UUID | None, Query(alias="categoryId")] = None,
) -> StreamingResponse:
    """Excel-выгрузка склада; blocks — через запятую из main, stock, finance, description."""
    from openpyxl import Workbook

    chosen = ["main"] + [b for b in EXPORT_BLOCKS if b != "main" and b in blocks.split(",")]
    query = select(Product).where(Product.is_active.is_(True)).order_by(Product.name)
    if category_id is not None:
        query = query.where(Product.category_id == category_id)
    products = list(await tenant_session.scalars(query))
    categories = await _category_names(tenant_session)

    wb = Workbook()
    ws = wb.active
    ws.title = "Склад"
    ws.append([title for block in chosen for title in EXPORT_BLOCKS[block]])
    for p in products:
        ws.append([v for block in chosen for v in _export_values(block, p, categories)])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="inventory.xlsx"'},
    )


# --- Расходники записи ------------------------------------------------------

HISTORICAL_MOVEMENT = "Операцію з імпортованої історії скасувати не можна — відкотіть імпорт"


class ConsumableOut(ApiModel):
    movement_id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    unit: ProductUnit
    quantity: Decimal
    author: PersonRef
    created_at: datetime
    # Списание отменено (DELETE …/consumables/{movementId}): товар вернулся на склад
    cancelled: bool = False
    cancelled_at: datetime | None = None
    cancelled_by: PersonRef | None = None


class ConsumableIn(ApiModel):
    product_id: uuid.UUID
    quantity: Decimal = Field(gt=0)


class ConsumablesIn(ApiModel):
    items: list[ConsumableIn] = Field(min_length=1)


async def _record_for_consumables(
    tenant_session: AsyncSession, record_id: uuid.UUID, user: CurrentUser
) -> Record:
    record = await tenant_session.get(Record, record_id)
    if record is None:
        raise HTTPException(404, "Запис не знайдено")
    ensure_own_record(user, record)
    return record


def _person(author_id: uuid.UUID | None, name: str | None) -> PersonRef:
    return PersonRef(id=str(author_id) if author_id else None, name=name)


async def _consumables(tenant_session: AsyncSession, record_id: uuid.UUID) -> list[ConsumableOut]:
    """Списания по записи; отменённые остаются в списке с cancelled=true.

    Исторические движения из импорта (affects_stock=false) без записи; фильтр — на всякий случай.
    """
    movements = (
        await tenant_session.execute(
            select(StockMovement, Product)
            .join(Product, Product.id == StockMovement.product_id)
            .where(StockMovement.record_id == record_id, StockMovement.affects_stock.is_(True))
            .order_by(StockMovement.created_at)
        )
    ).all()
    reversals = {m.cancels_movement_id: m for m, _ in movements if m.cancels_movement_id}
    result = []
    for m, p in movements:
        if m.type != MovementType.WRITE_OFF:
            continue
        reversal = reversals.get(m.id)
        result.append(
            ConsumableOut(
                movement_id=m.id,
                product_id=p.id,
                product_name=p.name,
                unit=p.unit,
                quantity=-m.delta,
                author=_person(m.author_id, m.author_name),
                created_at=m.created_at,
                cancelled=reversal is not None,
                cancelled_at=reversal.created_at if reversal else None,
                cancelled_by=_person(reversal.author_id, reversal.author_name)
                if reversal
                else None,
            )
        )
    return result


@router.get("/records/{record_id}/consumables", response_model=Envelope[list[ConsumableOut]])
async def list_consumables(
    record_id: uuid.UUID, user: CurrentUser, tenant_session: TenantSession
) -> Envelope[list[ConsumableOut]]:
    await _record_for_consumables(tenant_session, record_id, user)
    return Envelope(data=await _consumables(tenant_session, record_id))


@router.post(
    "/records/{record_id}/consumables",
    response_model=Envelope[list[ConsumableOut]],
    status_code=status.HTTP_201_CREATED,
)
async def write_off_consumables(
    record_id: uuid.UUID,
    body: ConsumablesIn,
    user: CurrentUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[list[ConsumableOut]]:
    """Списание расходников по записи (мастер — по своей записи, администратор — по любой)."""
    record = await _record_for_consumables(tenant_session, record_id, user)
    if record.status == RecordStatus.CANCELLED:
        raise HTTPException(409, "За скасованим записом списувати не можна")

    # Одинаковые товары суммируются; блокировки — в порядке id (без взаимоблокировок)
    totals: dict[uuid.UUID, Decimal] = {}
    for item in body.items:
        totals[item.product_id] = totals.get(item.product_id, Decimal(0)) + item.quantity
    for product_id in sorted(totals):
        product = await _get_product(tenant_session, product_id, for_update=True)
        if not product.is_active:
            raise HTTPException(409, f"Товар «{product.name}» видалено")
        if totals[product_id] > product.quantity:
            raise HTTPException(
                409,
                f"Недостатньо «{product.name}»: в наявності {product.quantity} "
                f"{UNIT_NAMES[product.unit]}",
            )
        _add_movement(
            tenant_session,
            product,
            type_=MovementType.WRITE_OFF,
            delta=-totals[product_id],
            reason=f"Витрати на візит: {record.label}",
            author_id=author.id,
            author_name=author.name,
            record_id=record.id,
        )
    write_audit(
        tenant_session,
        entity="record",
        entity_id=record.id,
        entity_name=f"{record.label} → {record.master_name or 'без майстра'}",
        action=AuditAction.UPDATED,
        author_id=author.id,
        author_name=author.name,
        details={"consumables": [None, len(totals)]},
    )
    await tenant_session.flush()
    return Envelope(data=await _consumables(tenant_session, record.id))


@router.delete(
    "/records/{record_id}/consumables/{movement_id}",
    response_model=Envelope[list[ConsumableOut]],
)
async def cancel_consumable(
    record_id: uuid.UUID,
    movement_id: uuid.UUID,
    user: CurrentUser,
    author: CurrentAuthor,
    tenant_session: TenantSession,
) -> Envelope[list[ConsumableOut]]:
    """Отмена ошибочного списания: обратное движение «надходження» с record_id.

    Исходное движение не удаляется. Можно по любой записи, в том числе
    завершённой, оплаченной и с удалённым товаром (ошибки находят после визита).
    Ответ — обновлённый список расходников записи.
    """
    record = await _record_for_consumables(tenant_session, record_id, user)
    movement = await tenant_session.get(StockMovement, movement_id)
    if movement is not None and not movement.affects_stock:
        raise HTTPException(409, HISTORICAL_MOVEMENT)
    if (
        movement is None
        or movement.record_id != record.id
        or movement.type != MovementType.WRITE_OFF
    ):
        raise HTTPException(404, "Списання не знайдено")
    already = await tenant_session.scalar(
        select(StockMovement.id).where(StockMovement.cancels_movement_id == movement.id)
    )
    if already is not None:
        raise HTTPException(409, "Це списання вже скасовано")

    product = await _get_product(tenant_session, movement.product_id, for_update=True)
    reversal = _add_movement(
        tenant_session,
        product,
        type_=MovementType.RECEIPT,
        delta=-movement.delta,
        reason=f"Скасування списання: {record.label}",
        author_id=author.id,
        author_name=author.name,
        record_id=record.id,
    )
    reversal.cancels_movement_id = movement.id
    write_audit(
        tenant_session,
        entity="record",
        entity_id=record.id,
        entity_name=f"{record.label} → {record.master_name or 'без майстра'}",
        action=AuditAction.UPDATED,
        author_id=author.id,
        author_name=author.name,
        details={"consumableCancelled": [f"{product.name}: {-movement.delta}", None]},
    )
    await tenant_session.flush()
    return Envelope(data=await _consumables(tenant_session, record.id))
