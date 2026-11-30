"""Мастер в нескольких филиалах (docs/multi-branch-masters.md): дорога, подтверждение,
слоты, онлайн-запись и сетевой лок."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from tests.conftest import Api, Salon, phone, setup_shifts

DAY = date.today() + timedelta(days=3)


def at(hour: int, minute: int = 0, day: date = DAY) -> str:
    return datetime(day.year, day.month, day.day, hour, minute).isoformat()


@dataclass
class World:
    api: Api
    su: str
    a: Salon  # «район»
    b: Salon  # «місто»
    master: dict[str, Any]
    local: dict[str, Any]  # мастер только филиала B
    svc_a: dict[str, Any]
    svc_b: dict[str, Any]

    def record(
        self, salon: Salon, hour: int, minute: int = 0, expect: int = 201, **extra: Any
    ) -> Any:
        svc = self.svc_a if salon is self.a else self.svc_b
        return self.api.post(
            "/records",
            token=self.su,
            salon=salon.id,
            expect=expect,
            json={
                "newClient": {"name": "Клієнт", "phone": phone()},
                "masterId": self.master["id"],
                "serviceIds": [svc["id"]],
                "startAt": at(hour, minute),
                **extra,
            },
        )

    def raw(self, method: str, path: str, salon: Salon, **kw: Any) -> Any:
        return self.api.client.request(
            method,
            "/api/admin/v1" + path,
            headers={"Authorization": f"Bearer {self.su}", "X-Salon-Id": salon.id},
            **kw,
        )

    def slots(self, salon: Salon) -> list[str]:
        svc = self.svc_a if salon is self.a else self.svc_b
        return [
            s["label"]
            for s in self.api.get(
                f"/slots?service_id={svc['id']}&date={DAY}&master_id={self.master['id']}",
                prefix=f"/api/booking/{salon.slug}",
            )
        ]

    def cancel(self, salon: Salon, record_id: str) -> None:
        self.api.post(
            f"/records/{record_id}/status",
            token=self.su,
            salon=salon.id,
            json={"status": "cancelled"},
        )


@pytest.fixture(scope="module")
def w(api: Api, new_salon: Salon, second_salon: Salon) -> World:
    a, b = new_salon, second_salon
    su = b.su

    api.patch("/settings/salon", token=su, salon=a.id, json={"shortLabel": "район"})
    api.patch("/settings/salon", token=su, salon=b.id, json={"shortLabel": "місто"})

    master, _ = a.create_staff(firstName="Дар'я", commissionPercent=60)
    local, _ = b.create_staff(firstName="Олена")
    candidates = api.get("/network/masters/candidates", token=su, salon=b.id)
    assert master["id"] in {c["id"] for c in candidates}
    api.post(f"/network/masters/{master['id']}/attach", token=su, salon=b.id, expect=201, json={})
    api.post(f"/network/masters/{master['id']}/attach", token=su, salon=b.id, expect=409, json={})

    for salon in (a, b):
        setup_shifts(
            salon,
            [master["id"]],
            DAY,
            DAY,
            start="09:00",
            end="20:00",
            break_start=None,
            break_end=None,
        )
    setup_shifts(
        b, [local["id"]], DAY, DAY, start="09:00", end="20:00", break_start=None, break_end=None
    )
    svc_a = api.post(
        "/services",
        token=su,
        salon=a.id,
        expect=201,
        json={"name": "Манікюр", "price": 500, "durationMinutes": 60, "masterIds": [master["id"]]},
    )
    svc_b = api.post(
        "/services",
        token=su,
        salon=b.id,
        expect=201,
        json={
            "name": "Манікюр",
            "price": 550,
            "durationMinutes": 60,
            "masterIds": [master["id"], local["id"]],
        },
    )
    return World(api, su, a, b, master, local, svc_a, svc_b)


def test_travel_defaults_and_settings(w: World) -> None:
    times = w.api.get("/network/travel-times", token=w.su, salon=w.a.id)
    row = next(t for t in times if t["salonId"] == w.b.id)
    assert row == {
        "salonId": w.b.id,
        "salonName": row["salonName"],
        "minutes": 15,
        "isDefault": True,
    }
    branches = {
        b["id"]: b["label"] for b in w.api.get("/network/branches", token=w.su, salon=w.a.id)
    }
    assert branches[w.a.id] == "район" and branches[w.b.id] == "місто"


def test_cross_branch_conflict_and_confirm(w: World) -> None:
    rec = w.record(w.a, 10)  # 10:00–11:00 в «районі»

    # 11:00 в «місті» — нужна дорога 15 минут
    response = w.raw(
        "POST",
        "/records",
        w.b,
        json={
            "newClient": {"name": "К", "phone": phone()},
            "masterId": w.master["id"],
            "serviceIds": [w.svc_b["id"]],
            "startAt": at(11),
        },
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "cross_branch_conflict"
    [conflict] = body["details"]["conflicts"]
    assert conflict["recordId"] == rec["id"] and conflict["salonLabel"] == "район"
    assert conflict["travelMinutes"] == 15

    # 11:15 — уже можно; «скоротити дорогу» — можно и в 11:00
    ok = w.record(w.b, 11, 15)
    w.cancel(w.b, ok["id"])
    waived = w.record(w.b, 11, travelWaived=True)
    assert waived["travelWaived"] is True
    w.cancel(w.b, waived["id"])

    # Внутри записи — только с подтверждением, и это пишется в журнал
    w.record(w.b, 10, 30, expect=409)
    forced = w.record(w.b, 10, 30, confirmCrossBranch=True)
    audit = w.api.get("/audit?entity=record&perPage=200", token=w.su, salon=w.b.id)
    [created] = [i for i in audit if i["entityId"] == forced["id"]]
    assert created["details"]["crossBranchOverride"][1][0]["recordId"] == rec["id"]
    for r in (forced, rec):
        w.cancel(w.b if r is forced else w.a, r["id"])


def test_same_branch_back_to_back_and_other_master(w: World) -> None:
    first = w.record(w.a, 12)
    second = w.record(w.a, 13)  # встык в своём филиале — без дороги
    # Другой мастер филиала B не затронут
    w.api.post(
        "/records",
        token=w.su,
        salon=w.b.id,
        expect=201,
        json={
            "newClient": {"name": "К", "phone": phone()},
            "masterId": w.local["id"],
            "serviceIds": [w.svc_b["id"]],
            "startAt": at(12),
        },
    )
    for r in (first, second):
        w.cancel(w.a, r["id"])


def test_slots_reflect_other_branch_and_cancel_frees(w: World) -> None:
    before = w.slots(w.b)
    assert "14:00" in before and "16:00" in before
    rec = w.record(w.a, 15)  # 15:00–16:00 → закрыто 14:45–16:15 в «місті»
    after = w.slots(w.b)
    assert "14:00" not in after  # 14:00–15:00 задевает дорогу
    assert "13:45" in after
    assert "16:00" not in after and "16:15" in after
    # Сам филиал A не страдает от дороги
    assert "16:00" in w.slots(w.a)

    # Онлайн-запись в занятое с учётом дороги время — 409
    w.api.post(
        "/records",
        prefix=f"/api/booking/{w.b.slug}",
        expect=409,
        json={
            "master_id": w.master["id"],
            "service_id": w.svc_b["id"],
            "start_at": at(16),
            "client_name": "Онлайн",
            "client_phone": phone(),
        },
    )

    w.cancel(w.a, rec["id"])
    assert "14:00" in w.slots(w.b) and "16:00" in w.slots(w.b)

    # Восстановление отменённой записи поверх занятости в другом филиале
    blocker = w.record(w.b, 15)
    response = w.raw("POST", f"/records/{rec['id']}/status", w.a, json={"status": "scheduled"})
    assert response.status_code == 409 and response.json()["code"] == "cross_branch_conflict"
    w.api.post(
        f"/records/{rec['id']}/status",
        token=w.su,
        salon=w.a.id,
        json={"status": "scheduled", "confirmCrossBranch": True},
    )
    for salon, r in ((w.a, rec), (w.b, blocker)):
        w.cancel(salon, r["id"])


def test_reschedule_checks_other_branch(w: World) -> None:
    rec_a = w.record(w.a, 17)
    rec_b = w.record(w.b, 9)
    response = w.raw("PATCH", f"/records/{rec_b['id']}", w.b, json={"startAt": at(17, 30)})
    assert response.status_code == 409
    # Перенос с подтверждением + «скоротити дорогу» отдельно
    response = w.raw("PATCH", f"/records/{rec_b['id']}", w.b, json={"startAt": at(18)})
    assert response.status_code == 409  # 18:00 < 18:15
    moved = w.api.patch(
        f"/records/{rec_b['id']}",
        token=w.su,
        salon=w.b.id,
        json={"startAt": at(18), "travelWaived": True},
    )
    assert moved["startAt"].startswith(str(DAY)) and moved["travelWaived"] is True
    # Снять «скоротити дорогу» нельзя, пока конфликт
    response = w.raw("PATCH", f"/records/{rec_b['id']}", w.b, json={"travelWaived": False})
    assert response.status_code == 409
    for salon, r in ((w.a, rec_a), (w.b, rec_b)):
        w.cancel(salon, r["id"])


def test_travel_settings_change_rule(w: World) -> None:
    w.api.call(
        "PUT",
        "/network/travel-times",
        token=w.su,
        salon=w.a.id,
        json={"items": [{"salonId": w.b.id, "minutes": 30}]},
    )
    rec = w.record(w.a, 10)
    w.record(w.b, 11, 15, expect=409)  # теперь нужно 30 минут
    # Своё время у мастера важнее
    w.api.call(
        "PUT",
        f"/network/masters/{w.master['id']}/travel",
        token=w.su,
        salon=w.b.id,
        json={"items": [{"salonId": w.a.id, "minutes": 5}]},
    )
    travel = w.api.get(f"/network/masters/{w.master['id']}/travel", token=w.su, salon=w.a.id)
    assert travel == [
        {"salonId": w.b.id, "salonName": travel[0]["salonName"], "minutes": 5, "salonMinutes": 30}
    ]
    ok = w.record(w.b, 11, 5)
    # Сброс
    w.api.call(
        "PUT",
        f"/network/masters/{w.master['id']}/travel",
        token=w.su,
        salon=w.b.id,
        json={"items": [{"salonId": w.a.id, "minutes": None}]},
    )
    w.api.call(
        "PUT",
        "/network/travel-times",
        token=w.su,
        salon=w.a.id,
        json={"items": [{"salonId": w.b.id, "minutes": None}]},
    )
    w.cancel(w.a, rec["id"])
    w.cancel(w.b, ok["id"])


def test_concurrent_online_bookings_in_two_branches(w: World) -> None:
    """Два клиента одновременно записываются к мастеру в разные филиалы на одно время."""

    def book(salon: Salon, svc: dict[str, Any], hour: int) -> tuple[int, Salon, str | None]:
        response = w.api.client.post(
            f"/api/booking/{salon.slug}/records",
            json={
                "master_id": w.master["id"],
                "service_id": svc["id"],
                "start_at": at(hour),
                "client_name": "Онлайн",
                "client_phone": phone(),
            },
        )
        record_id = response.json().get("record_id") if response.status_code == 201 else None
        return response.status_code, salon, record_id

    for hour in (9, 12, 15, 18):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(lambda args: book(*args), [(w.a, w.svc_a, hour), (w.b, w.svc_b, hour)])
            )
        assert sorted(code for code, _, _ in results) == [201, 409], (hour, results)
        for _, salon, record_id in results:
            if record_id:
                w.cancel(salon, record_id)


def test_blocks_and_master_day(w: World) -> None:
    rec_a = w.record(w.a, 10)
    rec_b = w.record(w.b, 12, travelWaived=True)

    blocks = w.api.get(f"/network/blocks?dateFrom={DAY}", token=w.su, salon=w.b.id)
    [block] = [b for b in blocks if b["recordId"] == rec_a["id"]]
    assert block["masterId"] == w.master["id"] and block["salonLabel"] == "район"
    assert block["travelMinutes"] == 15 and block["canOpen"] is True
    assert not any(b["recordId"] == rec_b["id"] for b in blocks)  # свои записи — не блоки
    other = w.api.get(f"/network/blocks?dateFrom={DAY}", token=w.su, salon=w.a.id)
    [back] = [b for b in other if b["recordId"] == rec_b["id"]]
    assert back["travelMinutes"] == 0 and back["salonLabel"] == "місто"
    # Блоки не содержат клиента и услуги
    assert "clientName" not in back

    day = w.api.get(f"/network/masters/{w.master['id']}/day?date={DAY}", token=w.su, salon=w.a.id)
    assert {b["label"] for b in day["branches"]} == {"район", "місто"}
    by_id = {r["recordId"]: r for r in day["records"]}
    assert by_id[rec_a["id"]]["isCurrentSalon"] is True
    assert by_id[rec_b["id"]]["isCurrentSalon"] is False
    assert by_id[rec_b["id"]]["services"] == ["Манікюр"]
    starts = [r["startAt"] for r in day["records"]]
    assert starts == sorted(starts)

    w.cancel(w.a, rec_a["id"])
    blocks = w.api.get(f"/network/blocks?dateFrom={DAY}", token=w.su, salon=w.b.id)
    assert not any(b["recordId"] == rec_a["id"] for b in blocks)
    w.cancel(w.b, rec_b["id"])


def test_busy_changed_event_for_other_branches(w: World) -> None:
    from workers.tasks.notify import MASTER_BUSY_CHANGED, _busy_changed_envelopes

    envelope = {
        "event_id": "e1",
        "event_type": "record.updated",
        "occurred_at": "2026-12-01T10:00:00+00:00",
        "salon_id": w.a.id,
        "payload": {
            "master_id": w.master["id"],
            "previous_master_id": w.local["id"],
            "start_at": f"{DAY}T08:00:00+00:00",
            "previous_start_at": f"{DAY}T07:00:00+00:00",
        },
    }
    [(salon_id, extra)] = _busy_changed_envelopes(envelope)
    assert salon_id == w.b.id and extra["event_type"] == MASTER_BUSY_CHANGED
    # Оба мастера работают в «місті» — его журнал перечитывает обе колонки
    assert extra["payload"]["master_ids"] == sorted([w.master["id"], w.local["id"]])
    assert extra["payload"]["source_salon_id"] == w.a.id
    assert extra["payload"]["dates"] == [str(DAY)]
    envelope["event_type"] = "review.created"
    assert _busy_changed_envelopes(envelope) == []


def test_merge_masters(w: World) -> None:
    # Как после импорта Altegio: один человек — профиль в каждом филиале
    target, _ = w.a.create_staff(firstName="Марія", lastName="К.")
    source, _ = w.b.create_staff(firstName="Марія", phone="+380671112233")
    setup_shifts(
        w.b, [source["id"]], DAY, DAY, start="09:00", end="20:00", break_start=None, break_end=None
    )
    setup_shifts(
        w.a, [target["id"]], DAY, DAY, start="09:00", end="20:00", break_start=None, break_end=None
    )
    svc = w.api.post(
        "/services",
        token=w.su,
        salon=w.b.id,
        expect=201,
        json={
            "name": "Фарбування",
            "price": 900,
            "durationMinutes": 60,
            "masterIds": [source["id"]],
        },
    )
    rec = w.api.post(
        "/records",
        token=w.su,
        salon=w.b.id,
        expect=201,
        json={
            "newClient": {"name": "К", "phone": phone()},
            "masterId": source["id"],
            "serviceIds": [svc["id"]],
            "startAt": at(10),
        },
    )

    # Оба профиля в одном салоне — нельзя
    response = w.raw(
        "POST",
        "/network/masters/merge",
        w.a,
        json={"sourceId": target["id"], "targetId": w.master["id"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "merge_failed"

    result = w.api.post(
        "/network/masters/merge",
        token=w.su,
        salon=w.a.id,
        json={"sourceId": source["id"], "targetId": target["id"]},
    )
    assert result["salons"] == [w.b.id] and result["records"] == 1

    # Запись, смена и услуга в «місті» теперь у target; source исчез из персонала
    moved = w.api.get(f"/records/{rec['id']}", token=w.su, salon=w.b.id)
    assert moved["master"]["id"] == target["id"]
    staff_b = {s["id"] for s in w.api.get("/staff", token=w.su, salon=w.b.id)}
    assert target["id"] in staff_b and source["id"] not in staff_b
    profile = w.api.get(f"/staff/{target['id']}", token=w.su, salon=w.a.id)
    assert profile["phone"] == target["phone"]  # своё не перетирается
    # Запись в «місті» закрывает время target в «районі»
    blocks = w.api.get(f"/network/blocks?dateFrom={DAY}", token=w.su, salon=w.a.id)
    assert any(b["recordId"] == rec["id"] and b["masterId"] == target["id"] for b in blocks)
    slots = w.api.get(
        f"/masters/{target['id']}/slots?date={DAY}&serviceIds={svc['id']}",
        token=w.su,
        salon=w.b.id,
    )
    assert "10:00" not in {s["label"] for s in slots}

    # Повторно — source уже склеен
    response = w.raw(
        "POST",
        "/network/masters/merge",
        w.a,
        json={"sourceId": source["id"], "targetId": target["id"]},
    )
    assert response.status_code == 409
    w.cancel(w.b, rec["id"])


def test_service_links_and_network_booking(w: World) -> None:
    booking = {"prefix": f"/api/booking/{w.a.slug}"}
    query = f"service_id={w.svc_a['id']}&master_id={w.master['id']}"
    # Без связки — только свой филиал
    only = w.api.get(f"/network-slots?{query}&date={DAY}", **booking)
    assert [o["salon"]["slug"] for o in only] == [w.a.slug]

    services_b = w.api.get(f"/network/branches/{w.b.id}/services", token=w.su, salon=w.a.id)
    assert w.svc_b["id"] in {s["id"] for s in services_b}
    # Нельзя связать со своим салоном или с чужой услугой
    bad = w.raw(
        "PUT",
        f"/network/services/{w.svc_a['id']}/links",
        w.a,
        json={"links": [{"salonId": w.a.id, "serviceId": w.svc_a["id"]}]},
    )
    assert bad.status_code == 422
    bad = w.raw(
        "PUT",
        f"/network/services/{w.svc_a['id']}/links",
        w.a,
        json={"links": [{"salonId": w.b.id, "serviceId": w.svc_a["id"]}]},
    )
    assert bad.status_code == 422

    links = w.api.call(
        "PUT",
        f"/network/services/{w.svc_a['id']}/links",
        token=w.su,
        salon=w.a.id,
        json={"links": [{"salonId": w.b.id, "serviceId": w.svc_b["id"]}]},
    )
    assert links[0]["serviceId"] == w.svc_b["id"] and float(links[0]["price"]) == 550
    # Связка симметрична
    back = w.api.get(f"/network/services/{w.svc_b['id']}/links", token=w.su, salon=w.b.id)
    assert [x["serviceId"] for x in back] == [w.svc_a["id"]]

    rec = w.record(w.a, 10)
    options = w.api.get(f"/network-slots?{query}&date={DAY}", **booking)
    by_slug = {o["salon"]["slug"]: o for o in options}
    assert set(by_slug) == {w.a.slug, w.b.slug}
    here, there = by_slug[w.a.slug], by_slug[w.b.slug]
    assert here["current"] is True and there["current"] is False
    assert there["service_id"] == w.svc_b["id"] and float(there["price"]) == 550
    assert there["salon"]["short_label"] == "місто"
    labels_b = {s["label"] for s in there["slots"]}
    assert "11:00" not in labels_b and "11:15" in labels_b  # дорога после записи в «районі»
    assert "10:00" not in {s["label"] for s in here["slots"]}

    days = w.api.get(f"/network-availability?{query}&month={DAY:%Y-%m}", **booking)
    assert {d["salon_slug"] for d in days} == {w.a.slug, w.b.slug}
    assert all(str(DAY) in d["dates"] for d in days)

    # Запись в другой филиал — обычным POST выбранного филиала
    created = w.api.post(
        "/records",
        prefix=f"/api/booking/{w.b.slug}",
        expect=201,
        json={
            "master_id": w.master["id"],
            "service_id": there["service_id"],
            "start_at": at(11, 15),
            "client_name": "Онлайн",
            "client_phone": phone(),
        },
    )
    w.cancel(w.b, created["record_id"])
    w.cancel(w.a, rec["id"])

    # Снять связку
    assert (
        w.api.call(
            "PUT",
            f"/network/services/{w.svc_b['id']}/links",
            token=w.su,
            salon=w.b.id,
            json={"links": []},
        )
        == []
    )
    assert w.api.get(f"/network/services/{w.svc_a['id']}/links", token=w.su, salon=w.a.id) == []


def test_payroll_by_branch(w: World) -> None:
    def pay_visit(salon: Salon, hour: int) -> None:
        reg = w.api.post(
            "/finances/cash-registers",
            token=w.su,
            salon=salon.id,
            expect=201,
            json={"name": f"Каса {hour}"},
        )
        pm = w.api.post(
            "/finances/payment-methods",
            token=w.su,
            salon=salon.id,
            expect=201,
            json={"name": f"Картка {hour}", "type": "card", "cashRegisterId": reg["id"]},
        )
        rec = w.record(salon, hour, travelWaived=True)
        w.api.post(f"/records/{rec['id']}/complete", token=w.su, salon=salon.id, json={})
        w.api.post(
            f"/records/{rec['id']}/payment",
            token=w.su,
            salon=salon.id,
            json={"payments": [{"paymentMethodId": pm["id"], "amount": float(rec["totalAmount"])}]},
        )

    pay_visit(w.a, 9)  # 500 в «районі»
    pay_visit(w.b, 10)  # 550 в «місті»
    pay_visit(w.b, 11)  # 550

    today = date.today()
    period = (
        f"dateFrom={today - timedelta(days=1)}T00:00:00&dateTo={DAY + timedelta(days=1)}T00:00:00"
    )
    rows = w.api.get(f"/reports/payroll?{period}", token=w.su, salon=w.a.id)
    [row] = [r for r in rows if r["masterId"] == w.master["id"]]
    by_salon = {b["salonId"]: b for b in row["branches"]}
    assert set(by_salon) == {w.a.id, w.b.id}
    a, b = by_salon[w.a.id], by_salon[w.b.id]
    assert (
        a["visits"],
        float(a["revenue"]),
        float(a["commissionPercent"]),
        float(a["payout"]),
    ) == (
        1,
        500,
        60,
        300,
    )
    assert (b["visits"], float(b["revenue"]), float(b["payout"])) == (2, 1100, 660)
    assert (row["visits"], float(row["revenue"]), float(row["payout"])) == (3, 1600, 960)

    # Только суперюзер
    _, adm = w.a.create_staff("administrator")
    response = w.api.client.get(
        f"/api/admin/v1/reports/payroll?{period}",
        headers={"Authorization": f"Bearer {adm}", "X-Salon-Id": w.a.id},
    )
    assert response.status_code == 403
