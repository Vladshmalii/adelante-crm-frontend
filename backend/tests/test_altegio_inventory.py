"""Журнал складских операций из Altegio: импорт как истории, откат, экспорт.

backend/docs/altegio-inventory.md. Файлы обезличенные, собираются openpyxl с заголовками Altegio.
"""

import io
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest
from openpyxl import Workbook, load_workbook

from app.models.shard import MovementType, ProductUnit
from app.services import inventory_journal as journal
from app.services.spreadsheet import SpreadsheetError, read_table
from tests.conftest import Salon
from tests.loyalty_world import Place, new_client, setup_place

TZ = ZoneInfo("Europe/Kyiv")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _row(
    when: str,
    product: str,
    purpose: str,
    qty: float,
    balance: float,
    *,
    unit: str = "шт.",
    cost: float | None = None,
    counterparty: str | None = None,
    comment: str | None = None,
    warehouse: str = "Склад центр",
    sale_qty: float | None = None,
    sale_unit: str | None = None,
) -> list[Any]:
    return [
        when,
        counterparty,
        purpose,
        warehouse,
        comment,
        product,
        qty if sale_qty is None else sale_qty,
        sale_unit or unit,
        qty,
        unit,
        cost,
        balance,
    ]


def _xlsx(rows: list[list[Any]], header: list[str] | None = None) -> bytes:
    wb = Workbook()
    wb.active.append(header or journal.COLUMNS)
    for row in rows:
        wb.active.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _files(content: bytes, name: str = "Складські_операції.xlsx") -> dict[str, Any]:
    return {"file": (name, content, XLSX)}


def _qty(value: Any) -> Decimal:
    return Decimal(str(value))


def _name(base: str) -> str:
    return f"{base} {uuid.uuid4().hex[:6]}"


@dataclass
class World:
    s: Salon
    place: Place
    adm: str
    mst: str

    def preview(self, content: bytes, warehouse: str | None = None, expect: int = 200) -> Any:
        return self.s.api.post(
            "/inventory/journal/import/preview",
            token=self.adm,
            salon=self.s.id,
            files=_files(content),
            data={"warehouse": warehouse} if warehouse else {},
            expect=expect,
        )

    def commit(self, content: bytes, expect: int = 200, **options: Any) -> Any:
        return self.s.api.post(
            "/inventory/journal/import",
            token=self.adm,
            salon=self.s.id,
            files=_files(content),
            data={"options": json.dumps(options)},
            expect=expect,
        )

    def rollback(self, batch_id: str, expect: int = 200) -> Any:
        return self.s.api.post(
            f"/inventory/imports/{batch_id}/rollback",
            token=self.adm,
            salon=self.s.id,
            expect=expect,
        )

    def product(self, **body: Any) -> dict[str, Any]:
        body.setdefault("sku", f"T-{uuid.uuid4().hex[:8]}")
        return self.s.api.post(
            "/inventory/products", token=self.adm, salon=self.s.id, expect=201, json=body
        )

    def get_product(self, product_id: str) -> dict[str, Any]:
        return self.s.api.get(f"/inventory/products/{product_id}", token=self.adm, salon=self.s.id)

    def by_name(self, name: str) -> list[dict[str, Any]]:
        return [
            p
            for p in self.s.api.get(
                f"/inventory/products?includeInactive=true&query={quote(name)}",
                token=self.adm,
                salon=self.s.id,
            )
            if p["name"] == name
        ]

    def movements(self, product_id: str) -> list[dict[str, Any]]:
        return self.s.api.get(
            f"/inventory/products/{product_id}/movements?perPage=200",
            token=self.adm,
            salon=self.s.id,
        )

    def export(self, date_from: datetime, date_to: datetime) -> Any:
        return self.s.api.get(
            f"/inventory/journal/export?dateFrom={quote(date_from.isoformat())}"
            f"&dateTo={quote(date_to.isoformat())}",
            token=self.adm,
            salon=self.s.id,
        )


@pytest.fixture(scope="module")
def w(new_salon: Salon) -> World:
    s = new_salon
    place = setup_place(s.api, s.id, s.su)
    _, adm = s.create_staff("administrator")
    _, mst = s.create_staff()
    return World(s, place, adm, mst)


# --- Разбор файла (без БД) ------------------------------------------------------


def test_parse_rows_keys_and_errors() -> None:
    content = _xlsx(
        [
            _row("2026-10-05 10:00:00", "Шапочка", "Продаж товару", -2, 3, cost=2),
            _row("2026-10-05 10:00:00", "шапочка", "Продаж товару", -2.0, 1, cost=2),
            _row("2026-10-04 09:00", "Фарба", "Списання матеріалів", -6.5, 93.5, unit="г"),
            _row("2026-10-03 09:00", "Фарба", "Переміщення", 100, 100, unit="г", cost=-50),
            _row("2026-10-03 09:00", "Фарба", "Прихід товару", 0, 100, unit="г"),
            _row("не дата", "Фарба", "Прихід товару", 1, 100, unit="г"),
            _row("2026-10-03 09:00", "Фарба", "Прихід товару", 1, 100, unit="бочка"),
            _row("2026-10-03 09:00", "Крем", "Продаж товару", -1, 1, sale_qty=-2),
        ]
    )
    rows, errors = journal.parse(read_table(content))
    assert [r.number for r in rows] == [2, 3, 4, 5, 9]
    assert len(errors) == 3 and errors[0].startswith("Рядок 6:")
    first, second, materials, unknown, cream = rows
    # Одинаковые строки (регистр названия и -2.0 не важны) — разные ключи #1 и #2
    assert first.key.split("#")[0] == second.key.split("#")[0]
    assert (first.key[-2:], second.key[-2:]) == ("#1", "#2")
    assert first.type == MovementType.SALE and first.created_at.hour == 7  # UTC
    assert materials.type == MovementType.WRITE_OFF and materials.unit == ProductUnit.G
    assert unknown.type == MovementType.RECEIPT and not unknown.known_purpose
    assert unknown.cost_amount == Decimal("50.00")
    assert cream.sale_differs and not first.sale_differs
    assert journal.latest([materials, unknown]) is materials

    with pytest.raises(SpreadsheetError, match="не схожий"):
        journal.parse(read_table(_xlsx([], header=["Назва", "Артикул"])))


# --- Предпросмотр -------------------------------------------------------------------


def test_preview_writes_nothing(w: World) -> None:
    found = w.product(name=_name("Шампунь"))
    grams = w.product(name=_name("Пудра"))  # штучный товар, в файле — граммы
    new = _name("Маска")
    content = _xlsx(
        [
            _row("2026-10-06 12:00", found["name"].upper(), "Продаж товару", -1, 4, cost=100),
            _row("2026-10-05 12:00", found["name"], "Прихід товару", 5, 5, cost=500),
            _row("2026-10-05 13:00", grams["name"], "Списання матеріалів", -3, 10, unit="г"),
            _row("2026-10-05 11:00", new, "Продаж товару", -2, -3.5, cost=40, sale_qty=-1),
            _row("2026-10-04 11:00", new, "Прихід товару", 1, -1.5, cost=30),
        ]
    )
    preview = w.preview(content)
    assert preview["warehouses"] == [{"name": "Склад центр", "rows": 5}]
    assert preview["warehouse"] == "Склад центр"
    assert {p["name"]: p["rows"] for p in preview["purposes"]} == {
        "Продаж товару": 2,
        "Прихід товару": 2,
        "Списання матеріалів": 1,
    }
    assert preview["movements"] == 4 and preview["duplicates"] == 0
    assert len(preview["errors"]) == 1 and "одиниця" in preview["errors"][0]
    by_name = {p["name"].lower(): p for p in preview["products"]}

    matched = by_name[found["name"].lower()]
    assert matched["match"] == {
        "productId": found["id"],
        "name": found["name"],
        "by": "name",
        "isActive": True,
        "restore": False,
    }
    assert _qty(matched["fileQuantity"]) == 4 and _qty(matched["newQuantity"]) == 4
    assert _qty(matched["currentQuantity"]) == 0 and matched["warnings"] == []

    conflict = by_name[grams["name"].lower()]
    assert conflict["warnings"] == ["unit_conflict"]
    assert _qty(conflict["newQuantity"]) == 0

    created = by_name[new.lower()]
    assert created["match"] is None and created["unit"] == "pcs"
    assert _qty(created["fileQuantity"]) == Decimal("-3.5") and _qty(created["newQuantity"]) == 0
    assert created["warnings"] == ["negative_balance", "sale_units_differ"]

    # Ничего не записано
    assert w.by_name(new) == []
    assert w.movements(found["id"]) == []
    w.s.api.post(
        "/inventory/journal/import/preview",
        token=w.adm,
        salon=w.s.id,
        files=_files(_xlsx([["x"]], header=["Назва", "Артикул"])),
        expect=422,
    )


# --- Импорт ---------------------------------------------------------------------


def test_commit_keeps_history_without_balances(w: World) -> None:
    found = w.product(name=_name("Лак"), quantity=7)
    new = _name("Бальзам")
    content = _xlsx(
        [
            _row(
                "2026-10-06 12:00",
                new,
                "Продаж товару",
                -1,
                8,
                cost=220,
                counterparty="Покупець",
            ),
            _row(
                "2026-10-05 12:00",
                new,
                "Прихід товару",
                10,
                9,
                cost=1620,
                counterparty="Постачальник",
                comment="Накладна 1",
            ),
            _row("2026-10-05 12:00", found["name"], "Списання товару", -2, 1),
        ]
    )
    report = w.commit(content, updateBalances=False)
    assert report["movements"] == 3 and report["createdProducts"] == 1
    assert report["adjustedProducts"] == 0 and report["errors"] == []

    assert _qty(w.get_product(found["id"])["quantity"]) == 7
    [created] = w.by_name(new)
    assert created["sku"].startswith("ALT-") and created["unit"] == "pcs"
    assert created["category"]["name"] == "Без категорії"
    assert _qty(created["quantity"]) == 0
    assert _qty(created["costPrice"]) == 162  # из «Прихід товару»: 1620 / 10
    history = w.movements(created["id"])
    assert [(m["type"], m["affectsStock"]) for m in history] == [
        ("sale", False),
        ("receipt", False),
    ]
    receipt = history[1]
    assert receipt["counterparty"] == "Постачальник" and receipt["reason"] == "Накладна 1"
    assert _qty(receipt["costAmount"]) == 1620 and receipt["externalPurpose"] == "Прихід товару"
    assert _qty(receipt["quantityAfter"]) == 9 and receipt["importBatchId"] == report["batchId"]
    assert receipt["createdAt"].startswith("2026-10-05T09:00")

    batches = w.s.api.get("/imports?kind=inventory", token=w.adm, salon=w.s.id)
    batch = next(b for b in batches if b["id"] == report["batchId"])
    assert batch["stats"] == {
        "movements": 3,
        "duplicates": 0,
        "createdProducts": 1,
        "adjustedProducts": 0,
        "restoredProducts": 0,
    }
    assert batch["periodFrom"].startswith("2026-10-05") and batch["periodTo"].startswith(
        "2026-10-06"
    )

    # Повторный импорт — всё дубли
    again = w.commit(content, updateBalances=False)
    assert again["movements"] == 0 and again["duplicates"] == 3 and again["createdProducts"] == 0
    assert len(w.movements(created["id"])) == 2


def test_identical_rows_in_one_file(w: World) -> None:
    name = _name("Шапочка")
    same = _row("2026-10-07 10:30", name, "Продаж товару", -2, 5, cost=2)
    report = w.commit(_xlsx([same, same]), updateBalances=False)
    assert report["movements"] == 2 and report["duplicates"] == 0
    [product] = w.by_name(name)
    assert len(w.movements(product["id"])) == 2


def test_update_balances(w: World) -> None:
    empty = w.product(name=_name("Крем"))  # без движений
    stocked = w.product(name=_name("Гель"), quantity=3)  # приход сегодня — после периода файла
    negative = _name("Ватні диски")
    content = _xlsx(
        [
            _row("2026-10-08 10:00", empty["name"], "Прихід товару", 6, 6),
            _row("2026-10-08 10:00", stocked["name"], "Прихід товару", 6, 9),
            _row("2026-10-08 11:00", negative, "Списання матеріалів", -40, -32.11),
            _row("2026-10-08 10:00", negative, "Прихід товару", 2, 7.89),
        ]
    )
    preview = w.preview(content)
    by_name = {p["name"]: p for p in preview["products"]}
    assert by_name[stocked["name"]]["warnings"] == ["changed_after_period"]
    assert _qty(by_name[stocked["name"]]["newQuantity"]) == 3

    report = w.commit(content)
    assert report["adjustedProducts"] == 1 and report["createdProducts"] == 1
    assert _qty(w.get_product(empty["id"])["quantity"]) == 6
    assert _qty(w.get_product(stocked["id"])["quantity"]) == 3
    [created] = w.by_name(negative)
    assert _qty(created["quantity"]) == 0  # -32.11 → 0, выравнивать нечего
    history = w.movements(created["id"])
    assert _qty(history[0]["quantityAfter"]) == Decimal("-32.11")
    alignment = w.movements(empty["id"])[0]
    assert alignment["type"] == "adjustment" and alignment["affectsStock"] is True
    assert alignment["importBatchId"] == report["batchId"] and _qty(alignment["delta"]) == 6

    # Будущие даты: товар со старыми движениями выравнивается, а не пропускается
    future = _xlsx([_row("2030-01-01 10:00", stocked["name"], "Списання товару", -1, 10)])
    assert w.commit(future)["adjustedProducts"] == 1
    assert _qty(w.get_product(stocked["id"])["quantity"]) == 10


def test_warehouse_choice(w: World) -> None:
    a, b = _name("Склад-товар А"), _name("Склад-товар Б")
    content = _xlsx(
        [
            _row("2026-10-09 10:00", a, "Прихід товару", 1, 1, warehouse="Склад 1"),
            _row("2026-10-09 10:00", b, "Прихід товару", 1, 1, warehouse="Склад 2"),
            _row("2026-10-09 11:00", b, "Прихід товару", 1, 2, warehouse="Склад 2"),
        ]
    )
    preview = w.preview(content)
    assert preview["warehouses"] == [
        {"name": "Склад 2", "rows": 2},
        {"name": "Склад 1", "rows": 1},
    ]
    assert preview["warehouse"] == "Склад 2"
    assert [p["name"] for p in preview["products"]] == [b]
    assert [p["name"] for p in w.preview(content, "Склад 1")["products"]] == [a]
    w.preview(content, "Склад 3", expect=422)

    report = w.commit(content, warehouse="Склад 1", updateBalances=False)
    assert report["movements"] == 1
    assert len(w.by_name(a)) == 1 and w.by_name(b) == []


# --- Откат ------------------------------------------------------------------------


def test_rollback(w: World) -> None:
    existing = w.product(name=_name("Тонер"))
    new = _name("Олія")
    content = _xlsx(
        [
            _row("2026-10-10 10:00", existing["name"], "Прихід товару", 5, 5, cost=50),
            _row("2026-10-10 10:00", new, "Прихід товару", 2, 2, cost=20),
        ]
    )
    report = w.commit(content)
    assert report["adjustedProducts"] == 2
    [created] = w.by_name(new)
    assert _qty(created["quantity"]) == 2

    w.s.api.post(
        "/inventory/journal/import/preview",
        token=w.mst,
        salon=w.s.id,
        files=_files(content),
        expect=403,
    )
    w.s.api.post(f"/inventory/imports/{report['batchId']}/rollback", token=w.mst, salon=w.s.id,
                 expect=403)  # fmt: skip

    result = w.rollback(report["batchId"])
    assert result == {"movements": 2, "alignments": 2, "deactivatedProducts": 1}
    assert _qty(w.get_product(existing["id"])["quantity"]) == 0
    assert w.get_product(existing["id"])["isActive"] is True
    created = w.get_product(created["id"])
    assert created["isActive"] is False and _qty(created["quantity"]) == 0
    history = w.movements(existing["id"])
    assert [(m["type"], m["affectsStock"]) for m in history] == [
        ("adjustment", True),
        ("adjustment", True),
    ]
    assert all(
        m["importBatchId"] is None or m["importBatchId"] == report["batchId"] for m in history
    )
    w.rollback(report["batchId"], expect=409)
    batches = w.s.api.get("/imports?kind=inventory", token=w.adm, salon=w.s.id)
    assert next(b for b in batches if b["id"] == report["batchId"])["status"] == "rolled_back"

    # Повторный импорт после отката снова импортирует историю (ссылки удалены)
    again = w.commit(content, updateBalances=False)
    assert again["movements"] == 2 and again["duplicates"] == 0


def test_rollback_shortage(w: World) -> None:
    product = w.product(name=_name("Фольга"))
    report = w.commit(_xlsx([_row("2026-10-11 10:00", product["name"], "Прихід товару", 5, 5)]))
    w.s.api.post(
        f"/inventory/products/{product['id']}/movements",
        token=w.adm,
        salon=w.s.id,
        expect=201,
        json={"type": "write_off", "quantity": 4},
    )
    w.rollback(report["batchId"], expect=409)
    assert _qty(w.get_product(product["id"])["quantity"]) == 1
    assert len(w.movements(product["id"])) == 3  # история, выравнивание, списание — на месте


# --- Исторические движения в существующем коде -----------------------------------


def test_historical_movement_cannot_be_cancelled(w: World) -> None:
    name = _name("Пінка")
    w.commit(_xlsx([_row("2026-10-12 10:00", name, "Списання матеріалів", -1, 4)]))
    [product] = w.by_name(name)
    historical = next(m for m in w.movements(product["id"]) if not m["affectsStock"])
    client = new_client(w.place)
    record = w.place.record(client, w.place.service(100))
    w.s.api.delete(
        f"/records/{record['id']}/consumables/{historical['id']}",
        token=w.adm,
        salon=w.s.id,
        expect=409,
    )
    assert w.s.api.get(f"/records/{record['id']}/consumables", token=w.adm, salon=w.s.id) == []


# --- Экспорт ---------------------------------------------------------------------


def _sheet(response: Any) -> list[list[Any]]:
    ws = load_workbook(io.BytesIO(response.content)).active
    return [list(r) for r in ws.iter_rows(values_only=True)]


def test_export(w: World) -> None:
    api, s = w.s.api, w.s
    start = datetime.now(TZ) - timedelta(minutes=1)
    product = w.product(name=_name("Сироватка"), quantity=10, costPrice=12, salePrice=30)
    client = new_client(w.place, "Олена")
    record = w.place.record(client, w.place.service(100))
    api.post(
        f"/records/{record['id']}/consumables",
        token=w.adm,
        salon=s.id,
        expect=201,
        json={"items": [{"productId": product["id"], "quantity": 2}]},
    )
    api.post(
        "/finances/receipts",
        token=w.adm,
        salon=s.id,
        expect=201,
        json={
            "clientId": client,
            "payments": [{"paymentMethodId": w.place.methods["cash"]["id"], "amount": 30}],
            "products": [{"productId": product["id"], "mode": "volume", "quantity": 1}],
        },
    )
    # Себестоимость в карточке меняется — у продажи остаётся снимок из строки чека
    api.patch(
        f"/inventory/products/{product['id']}", token=w.adm, salon=s.id, json={"costPrice": 15}
    )
    imported = _name("Скраб")
    w.commit(
        _xlsx(
            [
                _row(
                    "2026-10-13 10:00",
                    imported,
                    "Переміщення",
                    3,
                    3,
                    cost=33,
                    counterparty="Склад 2",
                )
            ]
        ),
        updateBalances=False,
    )

    response = w.export(start, datetime.now(TZ) + timedelta(minutes=1))
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    rows = _sheet(response)
    assert rows[0] == journal.COLUMNS
    mine = [r for r in rows[1:] if r[5] == product["name"]]
    # Новые сверху: продажа, списание по записи, начальный приход
    assert [r[2] for r in mine] == ["Продаж товару", "Списання матеріалів", "Прихід товару"]
    sale, materials, receipt = mine
    assert sale[1] == "Олена" and sale[6] == sale[8] == -1 and sale[7] == "шт."
    assert sale[10] == 12  # строка чека: 1 × 12
    assert materials[1] == "Олена" and materials[10] == 30  # 2 × текущие 15
    assert receipt[9] == "шт." and receipt[11] == 10
    assert sale[3] == materials[3] and sale[3]  # склад — название салона

    old = w.export(datetime(2026, 10, 13, tzinfo=TZ), datetime(2026, 10, 14, tzinfo=TZ))
    history = [r for r in _sheet(old)[1:] if r[5] == imported]
    assert history == [
        [
            "2026-10-13 10:00:00",
            "Склад 2",
            "Переміщення",
            history[0][3],
            None,
            imported,
            3,
            "шт.",
            3,
            "шт.",
            33,
            3,
        ]
    ]
    w.s.api.get("/inventory/journal/export?dateFrom=2026-10-01&dateTo=2026-11-01",
                token=w.mst, salon=w.s.id, expect=403)  # fmt: skip


def test_export_then_import_creates_nothing(w: World) -> None:
    w.product(name=_name("Шампунь круг"), quantity=4)
    response = w.export(datetime(2026, 1, 1, tzinfo=TZ), datetime.now(TZ) + timedelta(days=1))
    content = response.content
    before = w.s.api.get("/inventory/summary", token=w.adm, salon=w.s.id)
    preview = w.preview(content)
    assert preview["movements"] == 0, [p for p in preview["products"] if p["match"] is None]
    report = w.commit(content)
    assert report["movements"] == 0 and report["createdProducts"] == 0
    assert report["adjustedProducts"] == 0 and report["duplicates"] > 0
    assert w.s.api.get("/inventory/summary", token=w.adm, salon=w.s.id) == before


# --- Восстановление карточек, деактивированных откатом --------------------------


def test_reimport_restores_rolled_back_products(w: World) -> None:
    name = _name("Сіль")
    content = _xlsx([_row("2026-10-14 10:00", name, "Прихід товару", 4, 4, cost=40)])
    first = w.commit(content)
    [product] = w.by_name(name)
    w.rollback(first["batchId"])
    assert w.get_product(product["id"])["isActive"] is False

    [planned] = w.preview(content)["products"]
    assert planned["match"]["isActive"] is False and planned["match"]["restore"] is True
    assert _qty(planned["newQuantity"]) == 4

    report = w.commit(content)
    assert report["restoredProducts"] == 1 and report["createdProducts"] == 0
    assert report["adjustedProducts"] == 1 and report["movements"] == 1
    restored = w.get_product(product["id"])
    assert restored["isActive"] is True and _qty(restored["quantity"]) == 4
    assert len(w.by_name(name)) == 1  # без дубля карточки

    # Метка снята: после ручного удаления следующий импорт уже не восстанавливает
    w.s.api.delete(f"/inventory/products/{product['id']}", token=w.adm, salon=w.s.id, expect=204)
    later = _xlsx([_row("2026-10-15 10:00", name, "Прихід товару", 1, 5)])
    [planned] = w.preview(later)["products"]
    assert planned["match"]["restore"] is False
    assert w.commit(later)["restoredProducts"] == 0
    assert w.get_product(product["id"])["isActive"] is False


def test_manually_deleted_product_is_not_restored(w: World) -> None:
    product = w.product(name=_name("Мило"))
    w.s.api.delete(f"/inventory/products/{product['id']}", token=w.adm, salon=w.s.id, expect=204)
    content = _xlsx([_row("2026-10-16 10:00", product["name"], "Прихід товару", 3, 3)])
    [planned] = w.preview(content)["products"]
    assert planned["match"]["isActive"] is False and planned["match"]["restore"] is False
    assert _qty(planned["newQuantity"]) == 0
    report = w.commit(content)
    assert report["movements"] == 1 and report["restoredProducts"] == 0
    assert report["adjustedProducts"] == 0
    got = w.get_product(product["id"])
    assert got["isActive"] is False and _qty(got["quantity"]) == 0

    # Деактивирован откатом, потом восстановлен и удалён вручную — тоже не восстанавливается
    name = _name("Пемза")
    first = w.commit(_xlsx([_row("2026-10-16 11:00", name, "Прихід товару", 2, 2)]))
    [created] = w.by_name(name)
    w.rollback(first["batchId"])
    w.s.api.patch(
        f"/inventory/products/{created['id']}", token=w.adm, salon=w.s.id, json={"isActive": True}
    )
    w.s.api.delete(f"/inventory/products/{created['id']}", token=w.adm, salon=w.s.id, expect=204)
    again = w.commit(_xlsx([_row("2026-10-16 11:00", name, "Прихід товару", 2, 2)]))
    assert again["restoredProducts"] == 0
    assert w.get_product(created["id"])["isActive"] is False
