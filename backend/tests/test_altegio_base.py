"""Общая часть импорта из Altegio: чтение таблиц, внешние ссылки, история пакетов.

backend/docs/altegio-import-base.md
"""

import asyncio
import io
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, text

from app.services.spreadsheet import (
    SpreadsheetError,
    cell_datetime,
    cell_decimal,
    cell_id,
    cell_text,
    read_table,
    xlsx_bytes,
)
from tests.conftest import Salon

FIXTURES = Path(__file__).parent / "fixtures" / "altegio"


# --- Чтение таблиц ----------------------------------------------------------------


def test_read_altegio_xls() -> None:
    table = read_table((FIXTURES / "services.xls").read_bytes())
    assert table.headers[:3] == ["Категорія", "ID", "Назва"]
    assert len(table.rows) == 397
    first = table.rows[0]
    assert first.number == 2
    assert first.get("Назва") == "Стрижка чубчика"
    assert cell_id(first.get("ID")) == "10875993"
    assert first.get("Немає такої") is None
    table.require("Категорія", "Тривалість")
    with pytest.raises(SpreadsheetError, match="«Склад»"):
        table.require("Категорія", "Склад")
    # Цена строкой с запятой встречается в выгрузке
    prices = {cell_decimal(r.get("Ціна від")) for r in table.rows}
    assert Decimal("6.5") in prices


def _xlsx(rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_read_xlsx_and_skip_blank_rows() -> None:
    content = _xlsx(
        [
            ["Дата", "Сума, ₴", None],
            ["2026-11-04 13:54:31", 4000, None],
            [None, None, None],
            [datetime(2026, 11, 4, 10, 30), "-5,20", None],
        ]
    )
    table = read_table(content)
    assert table.headers == ["Дата", "Сума, ₴"]
    assert [r.number for r in table.rows] == [2, 4]
    assert cell_decimal(table.rows[1].get("Сума, ₴")) == Decimal("-5.20")
    # 10:30 по Киеву (зима, UTC+2) → 08:30 UTC
    assert cell_datetime(table.rows[1].get("Дата")) == datetime(2026, 11, 4, 8, 30, tzinfo=UTC)


def test_read_garbage() -> None:
    with pytest.raises(SpreadsheetError):
        read_table(b"not a spreadsheet")
    with pytest.raises(SpreadsheetError):
        read_table(b"PK\x03\x04broken")
    with pytest.raises(SpreadsheetError, match="10 МБ"):
        read_table(b"PK" + b"0" * (10 * 1024 * 1024 + 1))


def test_cell_helpers() -> None:
    assert cell_text(None) == ""
    assert cell_text(1541406.0) == "1541406"
    assert cell_text(6.5) == "6.5"
    assert cell_text("  Зв&#039;язок - Інтернет ") == "Зв'язок - Інтернет"
    assert cell_id("1575963##1907364") == "1575963##1907364"
    assert cell_decimal("") is None
    assert cell_decimal("1 360,50") == Decimal("1360.50")
    assert cell_decimal(0.1) == Decimal("0.1")
    with pytest.raises(ValueError):
        cell_decimal("abc")
    assert cell_datetime("") is None
    # Лето: UTC+3
    assert cell_datetime("2026-07-01 12:00") == datetime(2026, 7, 1, 9, 0, tzinfo=UTC)
    assert cell_datetime("2026-11-05") == datetime(2026, 11, 4, 22, 0, tzinfo=UTC)
    with pytest.raises(ValueError):
        cell_datetime("05.11.2026")
    with pytest.raises(ValueError):
        cell_datetime("2026-13-01 10:00")


def test_xlsx_roundtrip() -> None:
    content = xlsx_bytes("Аркуш", ["Назва", "Ціна"], [["Стрижка", 400], ["Манікюр", None]])
    wb = load_workbook(io.BytesIO(content))
    ws = wb.active
    assert ws.title == "Аркуш"
    assert ws["A1"].font.bold
    table = read_table(content)
    assert [(r.get("Назва"), r.get("Ціна")) for r in table.rows] == [
        ("Стрижка", 400),
        ("Манікюр", None),
    ]


# --- Внешние ссылки и история пакетов ----------------------------------------------


def _shard_dsn(salon: Salon) -> str:
    import cli
    from app.models.master import Salon as SalonModel

    with cli._master_session() as session:
        info = cli._conn_info(session.get(SalonModel, uuid.UUID(salon.id)))
    return info.build_dsn(driver="psycopg")


def _insert_batch(dsn: str, kind: str, created_at: datetime, status: str = "completed") -> str:
    batch_id = str(uuid.uuid4())
    engine = create_engine(dsn)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO import_batches (id, source, kind, file_name, status, stats, errors,"
                    " author_name, created_at) VALUES (:id, 'altegio', :kind, 'f.xls', :status,"
                    " '{\"created\": 3}', '[\"Рядок 2: помилка\"]', 'Тест', :created_at)"
                ),
                {"id": batch_id, "kind": kind, "status": status, "created_at": created_at},
            )
    finally:
        engine.dispose()
    return batch_id


def test_list_imports(new_salon: Salon) -> None:
    s, api = new_salon, new_salon.api
    _, adm = s.create_staff("administrator")
    _, mst = s.create_staff()
    dsn = _shard_dsn(s)
    older = _insert_batch(dsn, "inventory", datetime(2026, 11, 1, tzinfo=UTC))
    newer = _insert_batch(dsn, "inventory", datetime(2026, 11, 2, tzinfo=UTC), "rolled_back")
    _insert_batch(dsn, "finances", datetime(2026, 11, 3, tzinfo=UTC))

    rows = api.get("/imports?kind=inventory", token=adm, salon=s.id)
    assert [r["id"] for r in rows] == [newer, older]
    assert rows[1]["stats"] == {"created": 3}
    assert rows[1]["errors"] == ["Рядок 2: помилка"]
    assert rows[1]["author"]["name"] == "Тест"
    assert rows[0]["status"] == "rolled_back"

    page = api.call("GET", "/imports?kind=inventory&perPage=1&page=2", token=adm, salon=s.id)
    assert [r["id"] for r in page] == [older]

    api.get("/imports?kind=inventory", token=mst, salon=s.id, expect=403)
    api.get("/imports?kind=finances", token=adm, salon=s.id, expect=403)
    assert len(api.get("/imports?kind=finances", token=s.su, salon=s.id)) == 1
    api.get("/imports?kind=unknown", token=adm, salon=s.id, expect=422)


def test_refs_upsert(new_salon: Salon) -> None:
    asyncio.run(_refs_upsert(new_salon))


async def _refs_upsert(new_salon: Salon) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.models.shard import ImportKind
    from app.services import imports

    dsn = _shard_dsn(new_salon).replace("+psycopg", "+asyncpg")
    engine = create_async_engine(dsn)
    author = type("A", (), {"id": None, "name": "Тест"})()
    try:
        async with AsyncSession(engine) as session:
            batch = await imports.start_batch(
                session, kind=ImportKind.SERVICES, file_name="s.xls", author=author
            )
            first, second = uuid.uuid4(), uuid.uuid4()
            await imports.put_ref(session, "service", "10875993", first, batch)
            assert await imports.get_ref(session, "service", "10875993") == first
            await imports.put_ref(session, "service", "10875993", second, batch)
            await imports.put_ref(session, "master", "1575963", first, None)
            assert await imports.get_refs(session, "service") == {"10875993": second}
            await imports.drop_refs(session, batch)
            assert await imports.get_ref(session, "service", "10875993") is None
            # Ссылка без пакета откатом не удаляется
            assert await imports.get_ref(session, "master", "1575963") == first
            await imports.delete_ref(session, "master", "1575963")
            assert await imports.get_refs(session, "master") == {}
            await imports.finish_batch(session, batch, stats={"created": 1}, errors=[])
            assert batch.stats == {"created": 1}
            await session.rollback()
    finally:
        await engine.dispose()
