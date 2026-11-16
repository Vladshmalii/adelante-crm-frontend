"""Журнал финансовых операций: импорт из Altegio и экспорт в его формате.

backend/docs/altegio-finances.md. Файлы собираются в тесте через openpyxl с заголовками
Altegio; данные обезличены.
"""

import io
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook

from tests.conftest import Salon, phone

HEADER = [
    "Дата",
    "№ документа",
    "Контрагент",
    "Призначення",
    "Каса",
    "Коментар",
    "Автор",
    "Сума, ₴",
    "Залишок в касі, ₴",
    "Послуга/Товар",
]


@dataclass
class Op:
    """Строка журнала в хронологии; остаток считается по кассе сам."""

    date: str
    register: str
    amount: float
    purpose: str
    service: str = ""
    comment: str = ""
    counterparty: str = ""
    document: str = ""
    author: str = "Адмін"


def _rows(ops: list[Op], openings: dict[str, float]) -> list[list[Any]]:
    """Строки как в выгрузке Altegio: по убыванию даты, внизу — итог без даты."""
    balances = dict(openings)
    rows = []
    for op in ops:
        balances[op.register] = round(balances.get(op.register, 0) + op.amount, 2)
        rows.append(
            [
                op.date,
                op.document or None,
                op.counterparty or None,
                op.purpose,
                op.register,
                op.comment or None,
                op.author,
                op.amount,
                balances[op.register],
                op.service or None,
            ]
        )
    rows.reverse()
    rows.append([None, None, None, None, None, None, None, sum(o.amount for o in ops), None, None])
    return rows


def _xlsx(rows: list[list[Any]], header: list[str] = HEADER) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(header)
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _files(content: bytes, name: str = "journal.xlsx") -> dict[str, Any]:
    return {"file": (name, content, "application/octet-stream")}


def _preview(s: Salon, content: bytes, **kw: Any) -> dict[str, Any]:
    return s.api.post(
        "/finances/journal/import/preview", token=s.su, salon=s.id, files=_files(content), **kw
    )


def _import(
    s: Salon, content: bytes, options: dict[str, Any] | None = None, **kw: Any
) -> dict[str, Any]:
    data = {"options": json.dumps(options)} if options is not None else None
    return s.api.post(
        "/finances/journal/import",
        token=s.su,
        salon=s.id,
        files=_files(content),
        data=data,
        **kw,
    )


def _registers(s: Salon) -> dict[str, dict[str, Any]]:
    return {r["name"]: r for r in s.api.get("/finances/cash-registers", token=s.su, salon=s.id)}


def _ops(s: Salon, query: str) -> list[dict[str, Any]]:
    return s.api.get(f"/finances/operations?perPage=200&{query}", token=s.su, salon=s.id)


def _export(s: Salon, date_from: str, date_to: str) -> Any:
    return s.api.get(
        f"/finances/journal/export?dateFrom={date_from}T00:00:00&dateTo={date_to}T00:00:00",
        token=s.su,
        salon=s.id,
    )


def _sheet(response: Any) -> list[list[Any]]:
    ws = load_workbook(io.BytesIO(response.content)).active
    return [list(r) for r in ws.iter_rows(values_only=True)]


def _register(s: Salon, name: str) -> dict[str, Any]:
    return s.api.post(
        "/finances/cash-registers", token=s.su, salon=s.id, expect=201, json={"name": name}
    )


@pytest.fixture(scope="module")
def s(new_salon: Salon) -> Salon:
    return new_salon


# Основной сценарий: касса A с начальным остатком, касса B новая
A, B = "Каса A1", "Термінал B1"
MAIN = [
    Op(
        "2026-03-02 09:00:00",
        A,
        400,
        "Надання послуг",
        service="Стрижка чоловіча",
        counterparty="Клієнт 1",
        document="1001",
    ),
    Op(
        "2026-03-02 09:00:00",
        A,
        -5.2,
        "Комісія за еквайринг",
        comment="Автоматично",
        document="1001",
    ),
    Op("2026-03-02 10:00:00", A, -200, "Переказ коштів", counterparty="Переказ коштів"),
    Op("2026-03-02 10:00:00", B, 200, "Переказ коштів", counterparty="Переказ коштів"),
    Op(
        "2026-03-03 12:00:00",
        B,
        -100,
        "Зв&#039;язок - Інтернет, телефон (Витрати)",
        comment="рахунок\nза березень",
    ),
    Op("2026-03-03 13:00:00", B, 50, "Доходи"),
    Op("2026-03-04 11:00:00", A, 120, "Продаж товарів", service="Шампунь, 250 мл"),
]
MAIN_OPENINGS = {A: 1000, B: 0}


def test_preview_writes_nothing(s: Salon) -> None:
    existing = _register(s, "каса a1")  # совпадение по названию без учёта регистра
    before = _ops(s, "dateFrom=2026-03-01T00:00:00&dateTo=2026-04-01T00:00:00")
    data = _preview(s, _xlsx(_rows(MAIN, MAIN_OPENINGS)))

    assert data["periodFrom"].startswith("2026-03-02T07:00:00")  # 09:00 Киев = 07:00 UTC
    assert data["transfers"] == 1
    assert data["operations"] == 6
    assert data["duplicates"] == 0
    assert data["errors"] == []
    regs = {r["name"]: r for r in data["registers"]}
    assert regs[A]["rows"] == 4
    assert regs[A]["match"] == {"registerId": existing["id"], "name": "каса a1"}
    assert Decimal(regs[A]["fileOpening"]) == 1000
    assert Decimal(regs[A]["fileClosing"]) == Decimal("1314.80")
    assert Decimal(regs[A]["adjustment"]) == 1000
    assert regs[A]["chainErrors"] == 0
    assert regs[A]["negativeOpening"] is False
    assert regs[B]["match"] is None
    assert Decimal(regs[B]["fileOpening"]) == 0 and Decimal(regs[B]["adjustment"]) == 0
    purposes = {p["name"]: p for p in data["purposes"]}
    assert purposes["Надання послуг"]["category"] == "services"
    assert purposes["Продаж товарів"]["category"] == "sales"
    assert purposes["Доходи"]["category"] == "Доходи"
    internet = purposes["Зв'язок - Інтернет, телефон (Витрати)"]
    assert internet["type"] == "expense" and internet["newCategory"] is True
    assert Decimal(internet["amount"]) == -100
    assert "Переказ коштів" not in purposes

    assert _ops(s, "dateFrom=2026-03-01T00:00:00&dateTo=2026-04-01T00:00:00") == before
    assert s.api.get("/imports?kind=finances", token=s.su, salon=s.id) == []
    assert B not in _registers(s)


def test_import_and_existing_views(s: Salon) -> None:
    content = _xlsx(_rows(MAIN, MAIN_OPENINGS))
    result = _import(s, content, {"registers": {B: None}, "alignBalances": True})
    assert result["operations"] == 6
    assert result["transfers"] == 1
    assert result["createdRegisters"] == 1
    # «Зв'язок…»; «Комісія за еквайринг» уже есть в справочнике по умолчанию
    assert result["createdCategories"] == 1
    assert result["adjustments"] == 1
    assert result["errors"] == []

    regs = _registers(s)
    # Баланс на конец периода равен остатку последней строки файла
    assert Decimal(regs["каса a1"]["balance"]) == Decimal("1314.80")
    assert Decimal(regs[B]["balance"]) == 150

    ops = _ops(s, "dateFrom=2026-03-01T00:00:00&dateTo=2026-04-01T00:00:00")
    assert len(ops) == 7
    assert all(o["importBatchId"] == result["batchId"] for o in ops)
    transfer = next(o for o in ops if o["type"] == "transfer")
    assert transfer["cashRegister"]["name"] == "каса a1"
    assert transfer["targetCashRegister"]["name"] == B
    assert transfer["counterparty"] is None
    service = next(o for o in ops if o["category"] == "services")
    assert service["paymentMethod"] is None and service["recordId"] is None
    assert service["counterparty"] == "Клієнт 1" and service["documentNumber"] == "1001"
    assert service["description"] == "Стрижка чоловіча"
    internet = next(o for o in ops if o["category"].startswith("Зв'язок"))
    assert internet["description"] == "\nрахунок\nза березень"
    adjustment = next(o for o in ops if o["category"] == "Коригування залишку (імпорт)")
    assert adjustment["type"] == "income" and Decimal(adjustment["amount"]) == 1000
    assert adjustment["date"].startswith("2026-03-02T06:59:59")
    categories = [
        c["name"] for c in s.api.get("/finances/expense-categories", token=s.su, salon=s.id)
    ]
    assert "Зв'язок - Інтернет, телефон (Витрати)" in categories
    assert "Комісія за еквайринг" in categories

    # Существующие места не падают на операциях без метода оплаты и записи
    period = "dateFrom=2026-03-01T00:00:00&dateTo=2026-04-01T00:00:00"
    dash = s.api.get(f"/finances/dashboard?{period}", token=s.su, salon=s.id)
    assert Decimal(dash["totalRevenue"]) == 400 + 50 + 120 + 1000
    assert Decimal(dash["totalExpenses"]) == Decimal("105.20")
    master, _ = s.create_staff()
    s.api.get(f"/finances/dashboard?{period}&masterId={master['id']}", token=s.su, salon=s.id)
    _ops(s, f"{period}&masterId={master['id']}")
    assert s.api.get(f"/finances/export?{period}", token=s.su, salon=s.id).content[:2] == b"PK"
    s.api.get(f"/reports/summary?{period}", token=s.su, salon=s.id)
    s.api.get(f"/reports/revenue?{period}", token=s.su, salon=s.id)
    s.api.get(f"/reports/services?{period}", token=s.su, salon=s.id)
    s.api.get(f"/reports/staff?{period}", token=s.su, salon=s.id)
    assert s.api.get(f"/reports/export?{period}", token=s.su, salon=s.id).content[:2] == b"PK"

    history = s.api.get("/imports?kind=finances", token=s.su, salon=s.id)
    assert history[0]["id"] == result["batchId"]
    assert history[0]["stats"]["operations"] == 6

    # Повторный импорт того же файла — всё в дублях
    again = _import(s, content)
    assert again["operations"] == 0 and again["adjustments"] == 0
    assert again["duplicates"] == 7
    assert again["createdRegisters"] == 0 and again["createdCategories"] == 0
    assert len(_ops(s, "dateFrom=2026-03-01T00:00:00&dateTo=2026-04-01T00:00:00")) == 7
    preview = _preview(s, content)
    assert preview["duplicates"] == 7 and preview["operations"] == 0
    assert all(not r["hasOwnOperationsInPeriod"] for r in preview["registers"])


def test_transfer_without_pair_and_chain_break(s: Salon) -> None:
    reg = "Каса C"
    rows = _rows(
        [
            Op("2026-04-02 09:00:00", reg, 100, "Доходи"),
            Op("2026-04-02 10:00:00", reg, -30, "Переказ коштів"),
            Op("2026-04-02 11:00:00", reg, -10, "Інші витрати"),
        ],
        {reg: 500},
    )
    rows[0][8] = 999  # разрыв цепочки на последней строке (в файле — первая)
    data = _preview(s, _xlsx(rows))
    assert data["errors"] == ["Рядок 3: переказ без пари"]
    register = data["registers"][0]
    assert register["chainErrors"] == 1 and register["chainErrorRows"] == [2]

    result = _import(s, _xlsx(rows), {"alignBalances": False})
    assert result["operations"] == 2 and result["adjustments"] == 0
    assert result["errors"] == ["Рядок 3: переказ без пари"]
    assert Decimal(_registers(s)[reg]["balance"]) == 90


def test_identical_rows_and_zero_amount(s: Salon) -> None:
    reg = "Каса D"
    same = Op("2026-05-02 09:00:00", reg, -5.2, "Комісія за еквайринг", comment="Авто")
    rows = _rows([same, same, Op("2026-05-02 10:00:00", reg, 0, "Доходи")], {reg: 0})
    result = _import(s, _xlsx(rows), {"alignBalances": False})
    assert result["operations"] == 2
    assert result["errors"] == ["Рядок 2: нульова сума"]
    assert _import(s, _xlsx(rows))["duplicates"] == 2


def test_rollback(s: Salon) -> None:
    reg = _register(s, "Каса E")
    rows = _rows(
        [
            Op("2026-06-02 09:00:00", "Каса E", 300, "Надання послуг"),
            Op("2026-06-02 10:00:00", "Каса E", -50, "Нова категорія витрат"),
        ],
        {"Каса E": 700},
    )
    result = _import(s, _xlsx(rows))
    assert Decimal(_registers(s)["Каса E"]["balance"]) == 950
    batch = result["batchId"]

    s.api.post(f"/finances/imports/{batch}/rollback", token=s.su, salon=s.id)
    assert Decimal(_registers(s)["Каса E"]["balance"]) == 0
    assert _ops(s, f"cashRegisterId={reg['id']}") == []
    history = s.api.get("/imports?kind=finances", token=s.su, salon=s.id)
    assert next(h for h in history if h["id"] == batch)["status"] == "rolled_back"
    # Категория осталась, касса тоже
    categories = [
        c["name"] for c in s.api.get("/finances/expense-categories", token=s.su, salon=s.id)
    ]
    assert "Нова категорія витрат" in categories
    s.api.post(f"/finances/imports/{batch}/rollback", token=s.su, salon=s.id, expect=409)
    s.api.post(f"/finances/imports/{uuid.uuid4()}/rollback", token=s.su, salon=s.id, expect=404)

    # После отката тот же файл импортируется заново
    assert _import(s, _xlsx(rows))["operations"] == 2


def _paid_record(s: Salon, method: dict[str, Any], when: datetime) -> dict[str, Any]:
    master, _ = s.create_staff(firstName="Майстер")
    svc = s.api.post(
        "/services",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Манікюр", "price": 300, "durationMinutes": 30},
    )
    rec = s.api.post(
        "/records",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "newClient": {"name": "Олена", "phone": phone()},
            "masterId": master["id"],
            "serviceIds": [svc["id"]],
            "startAt": when.isoformat(),
        },
    )
    s.api.post(f"/records/{rec['id']}/complete", token=s.su, salon=s.id, json={})
    s.api.post(
        f"/records/{rec['id']}/payment",
        token=s.su,
        salon=s.id,
        json={"payments": [{"paymentMethodId": method["id"], "amount": 300}]},
    )
    return rec


def test_export(s: Salon) -> None:
    cash = _register(s, "Каса F")
    card = _register(s, "Термінал F")
    method = s.api.post(
        "/finances/payment-methods",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Готівка F", "type": "cash", "cashRegisterId": cash["id"]},
    )
    # До периода: +1000 в кассе
    s.api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "income",
            "amount": 1000,
            "date": "2026-07-01T10:00:00",
            "cashRegisterId": cash["id"],
        },
    )
    # В периоде: оплата визита, перевод, расход без категории
    _paid_record(s, method, datetime(2026, 7, 10, 12, 0))
    s.api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "transfer",
            "amount": 100,
            "date": "2026-07-11T09:00:00",
            "cashRegisterId": cash["id"],
            "targetCashRegisterId": card["id"],
        },
    )
    s.api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "expense",
            "amount": 20,
            "date": "2026-07-12T09:00:00",
            "cashRegisterId": card["id"],
            "description": "кава",
        },
    )

    # Чек визита датируется моментом оплаты — период до завтра
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    response = _export(s, "2026-07-05", tomorrow)
    assert "_05_07_2026_" in response.headers["content-disposition"]
    rows = _sheet(response)
    assert rows[0] == HEADER
    body = [r for r in rows[1:] if r[4] in ("Каса F", "Термінал F")]
    assert [(r[3], r[4], r[7], r[8]) for r in body] == [
        ("Надання послуг", "Каса F", 300, 1200),
        ("Інші витрати", "Термінал F", -20, 80),
        ("Переказ коштів", "Термінал F", 100, 100),
        ("Переказ коштів", "Каса F", -100, 900),
    ]
    assert [r[0] for r in body[1:]] == [
        "2026-07-12 09:00:00",
        "2026-07-11 09:00:00",
        "2026-07-11 09:00:00",
    ]
    visit = body[0]
    assert visit[2] == "Олена" and visit[9] == "Манікюр" and visit[1]  # № чека
    assert body[2][2] == "Переказ коштів"
    assert body[1][5] == "кава"

    # Экспорт → импорт в тот же салон ничего не создаёт
    content = response.content
    preview = _preview(s, content)
    assert preview["operations"] == 0
    assert all(Decimal(r["adjustment"]) == 0 for r in preview["registers"])
    assert all(not r["hasOwnOperationsInPeriod"] for r in preview["registers"])
    result = _import(s, content)
    assert result["operations"] == 0 and result["adjustments"] == 0
    assert result["createdRegisters"] == 0 and result["createdCategories"] == 0


def test_imported_operations_export_as_in_file(s: Salon) -> None:
    reg = "Каса G"
    ops = [
        Op(
            "2026-08-02 09:00:00",
            reg,
            400,
            "Надання послуг",
            service="Стрижка",
            document="77",
            counterparty="Клієнт 2",
            comment="без запису",
        ),
        Op("2026-08-02 09:00:00", reg, -5.2, "Комісія за еквайринг", comment="Авто", document="77"),
        Op("2026-08-02 09:00:00", reg, -2.6, "Комісія за еквайринг", comment="Авто", document="77"),
        Op("2026-08-03 10:00:00", reg, -60, "Закупівля товарів", service="Олія, 100 мл"),
        Op("2026-08-03 11:00:00", reg, 75, "Оренда (Доходи)"),
    ]
    rows = _rows(ops, {reg: 0})
    _import(s, _xlsx(rows))
    exported = _sheet(_export(s, "2026-08-01", "2026-09-01"))[1:]
    expected = [
        [
            r[0],
            r[1] or "",
            r[2] or "",
            r[3],
            r[4],
            r[5] or "",
            r[6],
            r[7],
            r[8],
            r[9] or "",
        ]
        for r in rows[:-1]
    ]
    actual = [[v if v is not None else "" for v in r] for r in exported if r[4] == reg]
    assert actual == expected


def test_bad_files_and_access(s: Salon) -> None:
    content = _xlsx([["2026-03-02 09:00:00", "x"]], header=["Дата", "Щось"])
    s.api.post(
        "/finances/journal/import/preview",
        token=s.su,
        salon=s.id,
        files=_files(content),
        expect=422,
    )
    s.api.post(
        "/finances/journal/import/preview",
        token=s.su,
        salon=s.id,
        files=_files(b"garbage"),
        expect=422,
    )
    good = _xlsx(_rows([Op("2026-09-02 09:00:00", "Каса H", 10, "Доходи")], {}))
    _import(s, good, {"registers": {"Каса H": str(uuid.uuid4())}}, expect=422)
    _, adm = s.create_staff("administrator")
    s.api.post(
        "/finances/journal/import/preview", token=adm, salon=s.id, files=_files(good), expect=403
    )
    s.api.post("/finances/journal/import", token=adm, salon=s.id, files=_files(good), expect=403)
    s.api.get(
        "/finances/journal/export?dateFrom=2026-09-01T00:00:00&dateTo=2026-10-01T00:00:00",
        token=adm,
        salon=s.id,
        expect=403,
    )
    s.api.post(f"/finances/imports/{uuid.uuid4()}/rollback", token=adm, salon=s.id, expect=403)


def test_alignment_with_operations_before_period(s: Salon) -> None:
    reg = _register(s, "Каса I")
    s.api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "income",
            "amount": 300,
            "date": "2026-09-20T10:00:00",
            "cashRegisterId": reg["id"],
        },
    )
    # В файле на начало периода 250 — выравнивание расходом на 50
    rows = _rows([Op("2026-10-02 09:00:00", "Каса I", 100, "Доходи")], {"Каса I": 250})
    preview = _preview(s, _xlsx(rows))
    register = preview["registers"][0]
    assert Decimal(register["currentOpening"]) == 300 and Decimal(register["adjustment"]) == -50
    assert Decimal(preview["openingBalances"][reg["id"]]) == 300
    result = _import(s, _xlsx(rows))
    assert result["adjustments"] == 1
    assert Decimal(_registers(s)["Каса I"]["balance"]) == 350
    names = [c["name"] for c in s.api.get("/finances/expense-categories", token=s.su, salon=s.id)]
    assert "Коригування залишку (імпорт)" in names


def test_own_operation_in_period_warning(s: Salon) -> None:
    reg = _register(s, "Каса J")
    s.api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "income",
            "amount": 10,
            "date": "2026-10-10T10:00:00",
            "cashRegisterId": reg["id"],
        },
    )
    rows = _rows(
        [
            Op("2026-10-09 09:00:00", "Каса J", 100, "Доходи"),
            Op("2026-10-11 09:00:00", "Каса J", 100, "Доходи"),
        ],
        {},
    )
    register = _preview(s, _xlsx(rows))["registers"][0]
    assert register["hasOwnOperationsInPeriod"] is True
    assert register["match"]["registerId"] == reg["id"]


def test_negative_opening_is_aligned_as_is(s: Salon) -> None:
    reg = "Карта K"
    rows = _rows([Op("2026-10-20 09:00:00", reg, 100, "Доходи")], {reg: -21564.19})
    register = _preview(s, _xlsx(rows))["registers"][0]
    assert register["negativeOpening"] is True
    assert Decimal(register["adjustment"]) == Decimal("-21564.19")
    result = _import(s, _xlsx(rows))
    assert result["adjustments"] == 1
    assert Decimal(_registers(s)[reg]["balance"]) == Decimal("-21464.19")
