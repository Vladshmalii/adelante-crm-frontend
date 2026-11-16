"""Журнал финансовых операций в формате Altegio: разбор файла (altegio-finances.md, раздел 2).

Здесь только чистые функции без БД: строки файла, ключи строк, склейка переводов,
цепочка остатков по кассам. Сопоставление с салоном и запись — в API
(app/api/admin/finance_journal.py).
"""

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import pairwise

from app.services.spreadsheet import SpreadsheetError, Table, cell_datetime, cell_decimal, cell_text

COL_DATE = "Дата"
COL_DOCUMENT = "№ документа"
COL_COUNTERPARTY = "Контрагент"
COL_PURPOSE = "Призначення"
COL_REGISTER = "Каса"
COL_COMMENT = "Коментар"
COL_AUTHOR = "Автор"
COL_AMOUNT = "Сума, ₴"
COL_BALANCE = "Залишок в касі, ₴"
COL_SERVICE = "Послуга/Товар"

COLUMNS = [
    COL_DATE,
    COL_DOCUMENT,
    COL_COUNTERPARTY,
    COL_PURPOSE,
    COL_REGISTER,
    COL_COMMENT,
    COL_AUTHOR,
    COL_AMOUNT,
    COL_BALANCE,
    COL_SERVICE,
]
REQUIRED = (COL_DATE, COL_PURPOSE, COL_REGISTER, COL_AMOUNT)

TRANSFER = "Переказ коштів"
OTHER_INCOME = "Інші доходи"
OTHER_EXPENSE = "Інші витрати"
ADJUSTMENT_CATEGORY = "Коригування залишку (імпорт)"
ADJUSTMENT_DESCRIPTION = "Вирівнювання залишку за файлом Altegio"

# Системные категории приходов чека (app/services/visits.py) ↔ назначения Altegio
INCOME_PURPOSES = {
    "Надання послуг": "services",
    "Продаж товарів": "sales",
    "Продаж сертифікатів": "certificates",
    "Продаж абонементів": "subscriptions",
}
INCOME_CATEGORY_PURPOSES = {code: name for name, code in INCOME_PURPOSES.items()}
_INCOME_PURPOSES_LOWER = {name.lower(): code for name, code in INCOME_PURPOSES.items()}

CENT = Decimal("0.01")


def income_category(purpose: str) -> str:
    """Категория прихода: системный код или текст назначения как есть."""
    return _INCOME_PURPOSES_LOWER.get(purpose.lower(), purpose)


def purpose_of(category: str | None, *, income: bool) -> str:
    """Назначение для экспорта: системный код → текст Altegio, пусто — «Інші …»."""
    if not category:
        return OTHER_INCOME if income else OTHER_EXPENSE
    if income:
        return INCOME_CATEGORY_PURPOSES.get(category, category)
    return category


# --- Описание импортированной операции ---------------------------------------------
#
# «Послуга/Товар» и «Коментар» хранятся в одном description: первая строка — услуга
# (может быть пустой), остальное — комментарий. Без услуги и с комментарием описание
# начинается с перевода строки, чтобы экспорт однозначно разобрал его обратно.


def encode_description(service: str, comment: str) -> str | None:
    if not comment:
        return service or None
    return f"{service}\n{comment}"


def decode_description(description: str | None) -> tuple[str, str]:
    """(услуга, комментарий) из описания импортированной операции."""
    if not description:
        return "", ""
    service, _, comment = description.partition("\n")
    return service, comment


# --- Разбор файла -------------------------------------------------------------------


@dataclass
class JournalRow:
    number: int  # строка Excel
    index: int  # порядок в файле
    date: datetime
    document: str
    counterparty: str
    purpose: str
    register: str
    comment: str
    author: str
    amount: Decimal  # со знаком
    balance: Decimal | None
    service: str
    key: str = ""
    # Строка участвует в цепочке остатков, но операцией не становится
    invalid: bool = False

    @property
    def is_transfer(self) -> bool:
        return self.purpose.lower() == TRANSFER.lower()


@dataclass
class Unit:
    """Будущая операция: одна строка или перевод (строки отправителя и получателя)."""

    rows: list[JournalRow]
    transfer: bool = False

    @property
    def first(self) -> JournalRow:
        return self.rows[0]


@dataclass
class RegisterChain:
    name: str
    rows: int = 0
    opening: Decimal | None = None
    closing: Decimal | None = None
    chain_errors: list[int] = field(default_factory=list)


@dataclass
class Journal:
    rows: list[JournalRow]
    units: list[Unit]
    registers: dict[str, RegisterChain]
    errors: list[str]

    @property
    def period(self) -> tuple[datetime | None, datetime | None]:
        if not self.rows:
            return None, None
        dates = [r.date for r in self.rows]
        return min(dates), max(dates)


def _text(value: object) -> str:
    return cell_text(value).replace("\r\n", "\n").replace("\r", "\n")


def _row_key(row: JournalRow) -> str:
    raw = "|".join(
        [
            row.date.isoformat(),
            row.document,
            row.register,
            str(row.amount.quantize(CENT)),
            row.purpose,
            row.service,
            row.comment,
        ]
    )
    return hashlib.sha1(raw.encode()).hexdigest()  # ключ строки, не криптография


def chronological(rows: list[JournalRow]) -> list[JournalRow]:
    """Altegio пишет по убыванию даты, одинаковые даты — тоже в обратном порядке."""
    return sorted(rows, key=lambda r: (r.date, -r.index))


def parse_journal(table: Table) -> Journal:
    try:
        table.require(*REQUIRED)
    except SpreadsheetError as e:
        raise SpreadsheetError(f"Файл не схожий на фінансові операції з Altegio. {e}") from None

    rows: list[JournalRow] = []
    errors: list[str] = []
    for index, raw in enumerate(table.rows):
        if cell_text(raw.get(COL_DATE)) == "":
            continue  # итоговая строка
        prefix = f"Рядок {raw.number}"
        try:
            date = cell_datetime(raw.get(COL_DATE))
        except ValueError:
            errors.append(f"{prefix}: некоректна дата «{cell_text(raw.get(COL_DATE))}»")
            continue
        assert date is not None
        register = _text(raw.get(COL_REGISTER))
        if not register:
            errors.append(f"{prefix}: не вказано касу")
            continue
        try:
            amount = cell_decimal(raw.get(COL_AMOUNT))
        except ValueError:
            amount = None
        if amount is None:
            errors.append(f"{prefix}: некоректна сума")
            continue
        try:
            balance = cell_decimal(raw.get(COL_BALANCE))
        except ValueError:
            balance = None
        row = JournalRow(
            number=raw.number,
            index=index,
            date=date,
            document=cell_text(raw.get(COL_DOCUMENT))[:64],
            counterparty=_text(raw.get(COL_COUNTERPARTY))[:255],
            purpose=_text(raw.get(COL_PURPOSE)),
            register=register[:128],
            comment=_text(raw.get(COL_COMMENT)),
            author=_text(raw.get(COL_AUTHOR))[:255],
            amount=amount.quantize(CENT),
            balance=balance.quantize(CENT) if balance is not None else None,
            service=_text(raw.get(COL_SERVICE)).replace("\n", " "),
        )
        if not row.purpose:
            errors.append(f"{prefix}: не вказано призначення")
            row.invalid = True
        elif row.amount == 0:
            errors.append(f"{prefix}: нульова сума")
            row.invalid = True
        rows.append(row)

    # Ключ строки + номер среди одинаковых: одинаковые строки импортируются все
    seen: Counter[str] = Counter()
    for row in rows:
        base = _row_key(row)
        seen[base] += 1
        row.key = f"{base}#{seen[base]}"

    units, transfer_errors = _units([r for r in rows if not r.invalid])
    errors.extend(transfer_errors)
    return Journal(rows=rows, units=units, registers=_chains(rows), errors=errors)


def _units(rows: list[JournalRow]) -> tuple[list[Unit], list[str]]:
    """Строки → операции; «Переказ коштів» склеивается в пары по дате и сумме."""
    units: list[Unit] = []
    errors: list[str] = []
    by_date: dict[datetime, list[JournalRow]] = defaultdict(list)
    for row in rows:
        if row.is_transfer:
            by_date[row.date].append(row)
        else:
            units.append(Unit(rows=[row]))
    for group in by_date.values():
        incoming = [r for r in group if r.amount > 0]
        for out in (r for r in group if r.amount < 0):
            pair = next(
                (r for r in incoming if r.amount == -out.amount and r.register != out.register),
                None,
            )
            if pair is None:
                errors.append(f"Рядок {out.number}: переказ без пари")
                continue
            incoming.remove(pair)
            units.append(Unit(rows=[out, pair], transfer=True))
        errors.extend(f"Рядок {r.number}: переказ без пари" for r in incoming)
    units.sort(key=lambda u: (u.first.date, -u.first.index))
    return units, errors


def _chains(rows: list[JournalRow]) -> dict[str, RegisterChain]:
    """Остатки по кассам: на начало и конец по файлу, разрывы цепочки."""
    chains: dict[str, RegisterChain] = {}
    by_register: dict[str, list[JournalRow]] = defaultdict(list)
    for row in rows:
        by_register[row.register].append(row)
    for name, register_rows in by_register.items():
        chain = RegisterChain(name=name, rows=len(register_rows))
        ordered = chronological(register_rows)
        first = ordered[0]
        if first.balance is not None:
            chain.opening = first.balance - first.amount
        chain.closing = ordered[-1].balance
        for prev, row in pairwise(ordered):
            if prev.balance is None or row.balance is None:
                continue
            if prev.balance + row.amount != row.balance:
                chain.chain_errors.append(row.number)
        chains[name] = chain
    return chains
