"""Чтение и запись таблиц Excel для импорта и экспорта (altegio-import-base.md, раздел 2).

Altegio отдаёт выгрузки в старом бинарном .xls (BIFF8), который xlrd считает
повреждённым, — открываем с ignore_workbook_corruption. Пересохранённый в Excel
файл приходит как .xlsx — читаем openpyxl. Формат — по сигнатуре, не по расширению.
"""

import html
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

from fastapi.responses import StreamingResponse

from app.timeutils import SALON_TZ, assume_local

MAX_FILE_SIZE = 10 * 1024 * 1024
XLS_SIGNATURE = b"\xd0\xcf\x11\xe0"
XLSX_SIGNATURE = b"PK"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class SpreadsheetError(ValueError):
    """Файл не читается или не того формата — текст для пользователя (422)."""


@dataclass(frozen=True)
class Row:
    number: int  # номер строки в Excel, с 2
    values: dict[str, Any]

    def get(self, header: str) -> Any:
        return self.values.get(header)


@dataclass
class Table:
    headers: list[str]
    rows: list[Row] = field(default_factory=list)

    def has(self, header: str) -> bool:
        return header in self.headers

    def require(self, *headers: str) -> None:
        missing = [h for h in headers if h not in self.headers]
        if missing:
            raise SpreadsheetError("Немає колонок: " + ", ".join(f"«{h}»" for h in missing))


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _build(raw_rows: Iterable[Sequence[Any]]) -> Table:
    iterator = iter(raw_rows)
    header_row = next(iterator, None)
    if header_row is None:
        raise SpreadsheetError("Файл порожній")
    headers = [cell_text(h) for h in header_row]
    rows: list[Row] = []
    for number, raw in enumerate(iterator, start=2):
        if all(_is_blank(v) for v in raw):
            continue
        rows.append(
            Row(number=number, values={h: v for h, v in zip(headers, raw, strict=False) if h})
        )
    return Table(headers=[h for h in headers if h], rows=rows)


def _read_xls(content: bytes) -> Table:
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=content, ignore_workbook_corruption=True)
        sheet = book.sheet_by_index(0)
    except Exception:  # noqa: BLE001 - xlrd raises assorted exceptions for malformed files
        raise SpreadsheetError("Не вдалося прочитати файл .xls") from None

    def value(r: int, c: int) -> Any:
        cell = sheet.cell(r, c)
        if cell.ctype == xlrd.XL_CELL_DATE:
            return xlrd.xldate.xldate_as_datetime(cell.value, book.datemode)
        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return None
        return cell.value

    return _build([value(r, c) for c in range(sheet.ncols)] for r in range(sheet.nrows))


def _read_xlsx(content: bytes) -> Table:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = wb.worksheets[0]
        return _build(sheet.iter_rows(values_only=True))
    except SpreadsheetError:
        raise
    except Exception:  # noqa: BLE001 - openpyxl raises assorted exceptions for malformed files
        raise SpreadsheetError("Не вдалося прочитати файл .xlsx") from None


def read_table(content: bytes) -> Table:
    """Первый лист: первая строка — заголовки, полностью пустые строки пропускаются."""
    if len(content) > MAX_FILE_SIZE:
        raise SpreadsheetError("Файл більший за 10 МБ")
    if content.startswith(XLS_SIGNATURE):
        return _read_xls(content)
    if content.startswith(XLSX_SIGNATURE):
        return _read_xlsx(content)
    raise SpreadsheetError("Не вдалося прочитати файл — очікується .xls або .xlsx")


# --- Значения ячеек ----------------------------------------------------------


def cell_text(value: Any) -> str:
    """Текст ячейки: float без дробной части — без «.0», HTML-сущности раскрыты."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return html.unescape(str(value)).strip()


def cell_id(value: Any) -> str:
    """ID внешней системы: 1541406.0 → «1541406»."""
    return cell_text(value)


def cell_decimal(value: Any) -> Decimal | None:
    """Число из ячейки; строка с запятой и пробелами допустима. Не число — ValueError."""
    if _is_blank(value):
        return None
    if isinstance(value, bool):
        raise ValueError("не число")  # noqa: TRY004 - ValueError — ошибка строки файла
    if isinstance(value, int | Decimal):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    text = str(value).replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError("не число") from None


_DATETIME_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$")


def cell_datetime(value: Any) -> datetime | None:
    """Дата из ячейки → UTC. Время без зоны — киевское. Пусто — None, не дата — ValueError."""
    if _is_blank(value):
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day, tzinfo=SALON_TZ)
    else:
        match = _DATETIME_RE.match(str(value).strip())
        if match is None:
            raise ValueError("не дата")
        y, mo, d, h, mi, s = match.groups()
        try:
            parsed = datetime(
                int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0), tzinfo=SALON_TZ
            )
        except ValueError:
            raise ValueError("не дата") from None
    return assume_local(parsed).astimezone(UTC)


# --- Запись -------------------------------------------------------------------


def xlsx_bytes(sheet_title: str, headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31]
    ws.append(list(headers))
    for cell in ws[1]:
        cell.font = Font(bold=True)
    widths = [len(str(h)) for h in headers]
    for row in rows:
        values = list(row)
        ws.append(values)
        for i, v in enumerate(values[: len(widths)]):
            if v is not None:
                widths[i] = max(widths[i], max(len(line) for line in str(v).split("\n")))
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = min(width + 2, 60)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def xlsx_response(
    sheet_title: str,
    headers: Sequence[str],
    rows: Iterable[Sequence[Any]],
    filename: str,
) -> StreamingResponse:
    """Ответ с .xlsx; имя файла в UTF-8 (украинские имена) и ASCII-запасное."""
    content = xlsx_bytes(sheet_title, headers, rows)
    ascii_name = filename.encode("ascii", "ignore").decode() or "export.xlsx"
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return StreamingResponse(
        io.BytesIO(content),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": disposition},
    )
