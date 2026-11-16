"""Журнал складских операций Altegio: разбор файла и формат строк (altegio-inventory.md).

Здесь только чистые функции — без БД: строки файла → JournalRow с ключом для
external_refs, и обратно — названия и единицы для экспорта. Сопоставление с
товарами, выравнивание остатков и запись — в app.api.admin.inventory_journal.
"""

import hashlib
import uuid
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.shard import ExternalRef, ImportSource, MovementType, ProductUnit
from app.services.spreadsheet import SpreadsheetError, Table, cell_datetime, cell_decimal, cell_text
from app.timeutils import to_local

COL_DATE = "Дата"
COL_COUNTERPARTY = "Постачальник / Одержувач"
COL_PURPOSE = "Призначення"
COL_WAREHOUSE = "Склад"
COL_COMMENT = "Коментар"
COL_PRODUCT = "Товар"
COL_SALE_QTY = "Кількість (продаж)"
COL_SALE_UNIT = "Од. продажу"
COL_QTY = "Кількість (списання)"
COL_UNIT = "Од. списання"
COL_COST = "Собівартість, ₴"
COL_BALANCE = "Залишок на складі"

# Порядок колонок экспорта — как в Altegio
COLUMNS = [
    COL_DATE,
    COL_COUNTERPARTY,
    COL_PURPOSE,
    COL_WAREHOUSE,
    COL_COMMENT,
    COL_PRODUCT,
    COL_SALE_QTY,
    COL_SALE_UNIT,
    COL_QTY,
    COL_UNIT,
    COL_COST,
    COL_BALANCE,
]
REQUIRED = [COL_DATE, COL_PURPOSE, COL_PRODUCT, COL_QTY, COL_UNIT, COL_BALANCE]
NOT_JOURNAL = "Файл не схожий на складські операції з Altegio"

PURPOSE_RECEIPT = "Прихід товару"
PURPOSE_SALE = "Продаж товару"
PURPOSE_MATERIALS = "Списання матеріалів"
PURPOSE_WRITE_OFF = "Списання товару"
# Не из Altegio: так наш экспорт называет коригування — чтобы экспорт читался импортом
PURPOSE_ADJUSTMENT = "Інвентаризація"

PURPOSE_TYPES = {
    PURPOSE_RECEIPT: MovementType.RECEIPT,
    PURPOSE_SALE: MovementType.SALE,
    PURPOSE_MATERIALS: MovementType.WRITE_OFF,
    PURPOSE_WRITE_OFF: MovementType.WRITE_OFF,
    PURPOSE_ADJUSTMENT: MovementType.ADJUSTMENT,
}

UNITS = {
    "шт.": ProductUnit.PCS,
    "шт": ProductUnit.PCS,
    "г": ProductUnit.G,
    "мл": ProductUnit.ML,
    "л": ProductUnit.L,
    "кг": ProductUnit.KG,
}
UNIT_EXPORT = {
    ProductUnit.PCS: "шт.",
    ProductUnit.G: "г",
    ProductUnit.ML: "мл",
    ProductUnit.L: "л",
    ProductUnit.KG: "кг",
}

CENT = Decimal("0.01")

# Метка «карточку деактивировал откат импорта журнала»: external_refs(entity=ROLLBACK_MARK,
# external_id=id товара, import_batch_id=откаченный пакет). Ставит только откат; снимают
# повторный импорт (восстанавливая карточку) и любое ручное изменение активности товара —
# поэтому удалённая вручную карточка автоматически не восстанавливается.
ROLLBACK_MARK = "product_rolled_back"


@dataclass
class JournalRow:
    number: int
    created_at: datetime  # UTC
    counterparty: str | None
    purpose: str
    type: MovementType
    known_purpose: bool
    warehouse: str
    comment: str | None
    product_name: str
    delta: Decimal
    unit: ProductUnit
    cost_amount: Decimal | None
    quantity_after: Decimal
    sale_differs: bool
    key: str = ""

    @property
    def product_key(self) -> str:
        return product_key(self.product_name)


def product_key(name: str) -> str:
    """external_refs(product): название в нижнем регистре; длинное — с хешем (≤128)."""
    key = name.strip().lower()
    if len(key) <= 128:
        return key
    return key[:87] + "#" + hashlib.sha1(key.encode()).hexdigest()


def quantity_text(value: Decimal) -> str:
    """-1.0 и -1 — одно и то же количество (ключ строки)."""
    text = f"{value.normalize():f}"
    return "0" if text in ("-0", "") else text


def local_text(value: datetime) -> str:
    return to_local(value).strftime("%Y-%m-%d %H:%M:%S")


def row_key_base(
    created_at: datetime,
    product_name: str,
    purpose: str,
    delta: Decimal,
    counterparty: str | None,
    comment: str | None,
) -> str:
    raw = "|".join(
        [
            local_text(created_at),
            product_name.strip().lower(),
            purpose,
            quantity_text(delta),
            counterparty or "",
            comment or "",
        ]
    )
    return hashlib.sha1(raw.encode()).hexdigest()


def minute(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(second=0, microsecond=0)


def parse(table: Table) -> tuple[list[JournalRow], list[str]]:
    """Строки файла → JournalRow; плохие строки — в ошибки «Рядок N: …»."""
    missing = [h for h in REQUIRED if not table.has(h)]
    if missing:
        raise SpreadsheetError(NOT_JOURNAL)
    rows: list[JournalRow] = []
    errors: list[str] = []
    for row in table.rows:
        n = row.number
        name = cell_text(row.get(COL_PRODUCT))
        if not name:
            errors.append(f"Рядок {n}: не вказано товар")
            continue
        try:
            created_at = cell_datetime(row.get(COL_DATE))
        except ValueError:
            created_at = None
        if created_at is None:
            errors.append(f"Рядок {n}: некоректна дата")
            continue
        unit_text = cell_text(row.get(COL_UNIT)).lower()
        unit = UNITS.get(unit_text)
        if unit is None:
            errors.append(f"Рядок {n}: невідома одиниця «{unit_text}»")
            continue
        try:
            delta = cell_decimal(row.get(COL_QTY))
            after = cell_decimal(row.get(COL_BALANCE))
            cost = cell_decimal(row.get(COL_COST))
            sale_qty = cell_decimal(row.get(COL_SALE_QTY))
        except ValueError:
            errors.append(f"Рядок {n}: кількість, собівартість або залишок — не число")
            continue
        if delta is None or delta == 0:
            errors.append(f"Рядок {n}: кількість не може бути нульовою")
            continue
        if after is None:
            errors.append(f"Рядок {n}: не вказано залишок на складі")
            continue
        purpose = cell_text(row.get(COL_PURPOSE))
        known = purpose in PURPOSE_TYPES
        if known:
            type_ = PURPOSE_TYPES[purpose]
        else:
            type_ = MovementType.RECEIPT if delta > 0 else MovementType.WRITE_OFF
        sale_unit = cell_text(row.get(COL_SALE_UNIT)).lower()
        sale_differs = (sale_qty is not None and sale_qty != delta) or (
            bool(sale_unit) and UNITS.get(sale_unit) != unit
        )
        rows.append(
            JournalRow(
                number=n,
                created_at=created_at,
                counterparty=cell_text(row.get(COL_COUNTERPARTY))[:255] or None,
                purpose=purpose[:64],
                type=type_,
                known_purpose=known,
                warehouse=cell_text(row.get(COL_WAREHOUSE)),
                comment=cell_text(row.get(COL_COMMENT))[:500] or None,
                product_name=name[:255],
                delta=delta,
                unit=unit,
                cost_amount=abs(cost).quantize(CENT) if cost is not None else None,
                quantity_after=after,
                sale_differs=sale_differs,
            )
        )
    _assign_keys(rows)
    return rows, errors


def _assign_keys(rows: list[JournalRow]) -> None:
    """sha1(…)#n: одинаковые строки (две продажи в одну минуту) нумеруются по порядку."""
    seen: Counter[str] = Counter()
    for row in rows:
        base = row_key_base(
            row.created_at,
            row.product_name,
            row.purpose,
            row.delta,
            row.counterparty,
            row.comment,
        )
        seen[base] += 1
        row.key = f"{base}#{seen[base]}"


def latest(rows: list[JournalRow]) -> JournalRow:
    """Последняя операция товара: самая поздняя дата; при равной — выше в файле
    (Altegio и наш экспорт сортируют по убыванию даты)."""
    return max(rows, key=lambda r: (r.created_at, -r.number))


def export_purpose(type_: MovementType, has_record: bool) -> str:
    if type_ == MovementType.RECEIPT:
        return PURPOSE_RECEIPT
    if type_ == MovementType.SALE:
        return PURPOSE_SALE
    if type_ == MovementType.WRITE_OFF:
        return PURPOSE_MATERIALS if has_record else PURPOSE_WRITE_OFF
    return PURPOSE_ADJUSTMENT


async def rolled_back_products(
    session: AsyncSession, product_ids: Collection[uuid.UUID]
) -> set[uuid.UUID]:
    """Из списка — товары, которые деактивировал откат импорта (и с тех пор их не трогали)."""
    if not product_ids:
        return set()
    return set(
        await session.scalars(
            select(ExternalRef.internal_id).where(
                ExternalRef.source == ImportSource.ALTEGIO,
                ExternalRef.entity == ROLLBACK_MARK,
                ExternalRef.internal_id.in_(product_ids),
            )
        )
    )


async def forget_rollback(session: AsyncSession, product_ids: Collection[uuid.UUID]) -> None:
    """Снять метку отката: товар восстановлен импортом или его активность меняли вручную."""
    if product_ids:
        await session.execute(
            delete(ExternalRef).where(
                ExternalRef.source == ImportSource.ALTEGIO,
                ExternalRef.entity == ROLLBACK_MARK,
                ExternalRef.internal_id.in_(product_ids),
            )
        )
