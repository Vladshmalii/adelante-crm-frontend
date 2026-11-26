"""Финансы: фильтры по мастеру записи и локации, редактирование касс, выключенные кассы."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from tests.conftest import Salon, phone


@dataclass
class World:
    s: Salon
    m1: dict[str, Any]
    m2: dict[str, Any]
    center: dict[str, Any]
    mall: dict[str, Any]
    cash_center: dict[str, Any]
    cash_mall: dict[str, Any]
    period: str


def _paid_record(
    s: Salon,
    master: dict[str, Any],
    service: dict[str, Any],
    method: dict[str, Any],
    when: datetime,
) -> dict[str, Any]:
    rec = s.api.post(
        "/records",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "newClient": {"name": "Клієнт", "phone": phone()},
            "masterId": master["id"],
            "serviceIds": [service["id"]],
            "startAt": when.isoformat(),
        },
    )
    s.api.post(f"/records/{rec['id']}/complete", token=s.su, salon=s.id, json={})
    s.api.post(
        f"/records/{rec['id']}/payment",
        token=s.su,
        salon=s.id,
        json={"payments": [{"paymentMethodId": method["id"], "amount": float(rec["totalAmount"])}]},
    )
    return rec


@pytest.fixture(scope="module")
def w(new_salon: Salon) -> World:
    s = new_salon
    m1, _ = s.create_staff(firstName="Анна")
    m2, _ = s.create_staff(firstName="Богдана")
    svc = s.api.post(
        "/services",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Стрижка", "price": 300, "durationMinutes": 30},
    )
    center = s.api.post(
        "/finances/cash-registers",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Центр", "location": "Центр"},
    )
    mall = s.api.post(
        "/finances/cash-registers",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "ТЦ", "location": "ТЦ Океан"},
    )
    cash_center = s.api.post(
        "/finances/payment-methods",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Готівка", "type": "cash", "cashRegisterId": center["id"]},
    )
    cash_mall = s.api.post(
        "/finances/payment-methods",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Картка", "type": "card", "cashRegisterId": mall["id"]},
    )
    base = datetime.combine(date.today() - timedelta(days=2), datetime.min.time()).replace(hour=10)
    _paid_record(s, m1, svc, cash_center, base)
    _paid_record(s, m2, svc, cash_mall, base + timedelta(hours=1))
    s.api.post(
        "/finances/receipts",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "clientName": "Продаж",
            "payments": [{"paymentMethodId": cash_center["id"], "amount": 50}],
        },
    )
    period = f"dateFrom={date.today() - timedelta(days=7)}T00:00:00&dateTo={date.today() + timedelta(days=1)}T00:00:00"
    return World(s, m1, m2, center, mall, cash_center, cash_mall, period)


def test_filter_by_record_master(w: World) -> None:
    api, s = w.s.api, w.s
    ops = api.get(f"/finances/operations?masterId={w.m1['id']}", token=s.su, salon=s.id)
    assert [float(o["amount"]) for o in ops] == [300.0]
    receipts = api.get(f"/finances/receipts?masterId={w.m2['id']}", token=s.su, salon=s.id)
    assert len(receipts) == 1 and receipts[0]["cashRegister"]["name"] == "ТЦ"
    dash = api.get(f"/finances/dashboard?{w.period}&masterId={w.m1['id']}", token=s.su, salon=s.id)
    assert float(dash["totalRevenue"]) == 300  # ручной чек без записи не попадает
    all_dash = api.get(f"/finances/dashboard?{w.period}", token=s.su, salon=s.id)
    assert float(all_dash["totalRevenue"]) == 650


def test_filter_by_location(w: World) -> None:
    api, s = w.s.api, w.s
    assert api.get("/finances/locations", token=s.su, salon=s.id) == ["ТЦ Океан", "Центр"]
    ops = api.get("/finances/operations?location=Центр", token=s.su, salon=s.id)
    assert sorted(float(o["amount"]) for o in ops) == [50.0, 300.0]
    dash = api.get(f"/finances/dashboard?{w.period}&location=ТЦ Океан", token=s.su, salon=s.id)
    assert float(dash["totalRevenue"]) == 300
    assert [t["name"] for t in dash["topServices"]] == ["Стрижка"]
    export = api.get(f"/finances/export?{w.period}&location=Центр", token=s.su, salon=s.id)
    assert export.content[:2] == b"PK"


def test_patch_cash_register(w: World) -> None:
    api, s = w.s.api, w.s
    updated = api.patch(
        f"/finances/cash-registers/{w.center['id']}",
        token=s.su,
        salon=s.id,
        json={"name": "Центр (рецепція)", "location": "  "},
    )
    assert updated["name"] == "Центр (рецепція)" and updated["location"] is None
    assert float(updated["balance"]) == 350
    api.patch(
        f"/finances/cash-registers/{w.center['id']}",
        token=s.su,
        salon=s.id,
        expect=422,
        json={"name": None},
    )
    assert api.get("/finances/locations", token=s.su, salon=s.id) == ["ТЦ Океан"]


def test_inactive_register_is_blocked(w: World) -> None:
    api, s = w.s.api, w.s
    spare = api.post(
        "/finances/cash-registers", token=s.su, salon=s.id, expect=201, json={"name": "Резерв"}
    )
    method = api.post(
        "/finances/payment-methods",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Резерв", "type": "cash", "cashRegisterId": spare["id"]},
    )
    api.patch(
        f"/finances/cash-registers/{spare['id']}", token=s.su, salon=s.id, json={"isActive": False}
    )
    api.post(
        "/finances/payment-methods",
        token=s.su,
        salon=s.id,
        expect=422,
        json={"name": "Ще", "type": "cash", "cashRegisterId": spare["id"]},
    )
    api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=422,
        json={
            "type": "expense",
            "amount": 10,
            "date": "2026-09-01T10:00:00",
            "cashRegisterId": spare["id"],
        },
    )
    api.post(
        "/finances/receipts",
        token=s.su,
        salon=s.id,
        expect=422,
        json={"payments": [{"paymentMethodId": method["id"], "amount": 10}]},
    )
    registers = api.get("/finances/cash-registers", token=s.su, salon=s.id)
    assert next(r for r in registers if r["id"] == spare["id"])["isActive"] is False


def test_finances_superuser_only(w: World) -> None:
    _, adm = w.s.create_staff("administrator")
    w.s.api.patch(
        f"/finances/cash-registers/{w.mall['id']}",
        token=adm,
        salon=w.s.id,
        expect=403,
        json={"name": "X"},
    )
    w.s.api.get("/finances/locations", token=adm, salon=w.s.id, expect=403)


def _register(s: Salon, name: str) -> dict[str, Any]:
    return s.api.post(
        "/finances/cash-registers", token=s.su, salon=s.id, expect=201, json={"name": name}
    )


def _balances(s: Salon) -> dict[str, float]:
    registers = s.api.get("/finances/cash-registers", token=s.su, salon=s.id)
    return {r["id"]: float(r["balance"]) for r in registers}


def test_transfer_between_registers(w: World) -> None:
    api, s = w.s.api, w.s
    src, dst = _register(s, "Сейф"), _register(s, "Рецепція")
    op = lambda **body: {"amount": 100, "date": "2026-10-01T10:00:00", **body}
    api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json=op(type="income", amount=500, cashRegisterId=src["id"]),
    )
    transfer = api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json=op(
            type="transfer", amount=200, cashRegisterId=src["id"], targetCashRegisterId=dst["id"]
        ),
    )
    assert transfer["targetCashRegister"]["name"] == "Рецепція"
    balances = _balances(s)
    assert (balances[src["id"]], balances[dst["id"]]) == (300, 200)

    # Перевод виден в обеих кассах
    for register in (src, dst):
        ops = api.get(
            f"/finances/operations?cashRegisterId={register['id']}&type=transfer",
            token=s.su,
            salon=s.id,
        )
        assert [o["id"] for o in ops] == [transfer["id"]]

    # Отмена перевода возвращает балансы
    api.patch(
        f"/finances/operations/{transfer['id']}",
        token=s.su,
        salon=s.id,
        json={"status": "cancelled"},
    )
    balances = _balances(s)
    assert (balances[src["id"]], balances[dst["id"]]) == (500, 0)

    for bad in (
        op(type="transfer", cashRegisterId=src["id"]),
        op(type="transfer", cashRegisterId=src["id"], targetCashRegisterId=src["id"]),
        op(type="income", cashRegisterId=src["id"], targetCashRegisterId=dst["id"]),
    ):
        api.post("/finances/operations", token=s.su, salon=s.id, expect=422, json=bad)


def test_expense_categories(w: World) -> None:
    api, s = w.s.api, w.s
    defaults = api.get("/finances/expense-categories", token=s.su, salon=s.id)
    assert "Оренда" in [c["name"] for c in defaults]

    created = api.post(
        "/finances/expense-categories",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "  Квіти на рецепцію "},
    )
    assert created["name"] == "Квіти на рецепцію"
    api.post(
        "/finances/expense-categories",
        token=s.su,
        salon=s.id,
        expect=409,
        json={"name": "квіти на рецепцію"},
    )

    register = _register(s, "Витрати")
    expense = api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "expense",
            "amount": 150,
            "date": "2026-10-01T10:00:00",
            "cashRegisterId": register["id"],
            "category": "КВІТИ на рецепцію",
        },
    )
    assert expense["category"] == "Квіти на рецепцію"
    assert _balances(s)[register["id"]] == -150
    api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=422,
        json={
            "type": "expense",
            "amount": 1,
            "date": "2026-10-01T10:00:00",
            "category": "Немає такої",
        },
    )

    # Переименование переписывает категорию в проведённых расходах
    api.patch(
        f"/finances/expense-categories/{created['id']}",
        token=s.su,
        salon=s.id,
        json={"name": "Квіти"},
    )
    ops = api.get(f"/finances/operations?cashRegisterId={register['id']}", token=s.su, salon=s.id)
    assert [o["category"] for o in ops] == ["Квіти"]

    # Удаление не трогает историю
    api.delete(f"/finances/expense-categories/{created['id']}", token=s.su, salon=s.id, expect=204)
    names = [c["name"] for c in api.get("/finances/expense-categories", token=s.su, salon=s.id)]
    assert "Квіти" not in names
    ops = api.get(f"/finances/operations?cashRegisterId={register['id']}", token=s.su, salon=s.id)
    assert [o["category"] for o in ops] == ["Квіти"]


def test_edit_registers_delete_and_history(w: World) -> None:
    api, s = w.s.api, w.s
    old, new = _register(s, "Стара"), _register(s, "Нова")
    when = f"{date.today() - timedelta(days=1)}T12:00:00"
    revenue = lambda: float(
        api.get(f"/finances/dashboard?{w.period}", token=s.su, salon=s.id)["totalRevenue"]
    )
    before = revenue()
    op = api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"type": "income", "amount": 100, "date": when, "cashRegisterId": old["id"]},
    )
    assert revenue() == before + 100

    # Касса и способ оплаты теперь редактируются
    edited = api.patch(
        f"/finances/operations/{op['id']}",
        token=s.su,
        salon=s.id,
        json={"amount": 150, "cashRegisterId": new["id"], "paymentMethodId": w.cash_center["id"]},
    )
    assert edited["cashRegister"]["name"] == "Нова"
    assert edited["paymentMethod"]["name"] == "Готівка"
    balances = _balances(s)
    assert (balances[old["id"]], balances[new["id"]]) == (0, 150)
    api.patch(
        f"/finances/operations/{op['id']}",
        token=s.su,
        salon=s.id,
        expect=422,
        json={"targetCashRegisterId": old["id"]},
    )

    # Удаление мягкое: пропадает из списка, балансов и дашборда
    api.delete(f"/finances/operations/{op['id']}", token=s.su, salon=s.id, expect=204)
    assert _balances(s)[new["id"]] == 0
    assert revenue() == before
    ops = api.get(f"/finances/operations?cashRegisterId={new['id']}", token=s.su, salon=s.id)
    assert ops == []
    api.patch(f"/finances/operations/{op['id']}", token=s.su, salon=s.id, expect=404, json={})
    api.delete(f"/finances/operations/{op['id']}", token=s.su, salon=s.id, expect=404)

    # История: новые шаги сверху, состояние после каждого шага
    history = api.get(f"/finances/operations/{op['id']}/history", token=s.su, salon=s.id)
    assert [(h["action"], float(h["amount"]), h["cashRegister"]) for h in history] == [
        ("deleted", 150, "Нова"),
        ("updated", 150, "Нова"),
        ("created", 100, "Стара"),
    ]
    assert all(h["type"] == "income" and h["author"]["name"] for h in history)
    assert history[1]["changes"]["cashRegister"] == ["Стара", "Нова"]


def test_transfer_registers_edit(w: World) -> None:
    api, s = w.s.api, w.s
    a, b, c = _register(s, "А"), _register(s, "Б"), _register(s, "В")
    transfer = api.post(
        "/finances/operations",
        token=s.su,
        salon=s.id,
        expect=201,
        json={
            "type": "transfer",
            "amount": 40,
            "date": "2026-10-01T10:00:00",
            "cashRegisterId": a["id"],
            "targetCashRegisterId": b["id"],
        },
    )
    for bad in ({"targetCashRegisterId": a["id"]}, {"cashRegisterId": None}):
        api.patch(
            f"/finances/operations/{transfer['id']}", token=s.su, salon=s.id, expect=422, json=bad
        )
    api.patch(
        f"/finances/operations/{transfer['id']}",
        token=s.su,
        salon=s.id,
        json={"targetCashRegisterId": c["id"]},
    )
    balances = _balances(s)
    assert (balances[a["id"]], balances[b["id"]], balances[c["id"]]) == (-40, 0, 40)
    history = api.get(f"/finances/operations/{transfer['id']}/history", token=s.su, salon=s.id)
    assert [h["targetCashRegister"] for h in history] == ["В", "Б"]


def test_receipt_operation_history_has_creation(w: World) -> None:
    api, s = w.s.api, w.s
    (op,) = api.get(f"/finances/operations?masterId={w.m1['id']}", token=s.su, salon=s.id)
    history = api.get(f"/finances/operations/{op['id']}/history", token=s.su, salon=s.id)
    assert [(h["action"], float(h["amount"])) for h in history] == [("created", 300)]
