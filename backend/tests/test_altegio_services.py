"""Каталог услуг: импорт из Altegio (preview + commit) и экспорт в его формате.

backend/docs/altegio-services.md
"""

import io
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook

from app.api.admin.services_altegio import HEADERS
from tests.conftest import SUPERUSER_EMAIL, Api, Salon

FIXTURES = Path(__file__).parent / "fixtures" / "altegio"
SERVICES_XLS = (FIXTURES / "services.xls").read_bytes()
DEFAULT = "За замовчуванням"


def _fresh_salon(api: Api) -> Salon:
    """Салон с пустым каталогом — для тестов на весь файл образца."""
    import conftest  # модуль, загруженный pytest: в копии tests.conftest нет контейнеров

    import cli

    slug = "s" + uuid.uuid4().hex[:8]
    conftest._create_salon(slug)
    cli.administrator_add_salon(SUPERUSER_EMAIL, salon=[slug])
    su = api.login(SUPERUSER_EMAIL)
    return Salon(id=api.salon_id(su, slug), slug=slug, su=su, api=api)


def _xlsx(rows: list[list[Any]], headers: list[str] = HEADERS) -> bytes:
    wb = Workbook()
    wb.active.append(headers)
    for row in rows:
        wb.active.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _row(
    ext_id: Any,
    name: str,
    masters: Any = DEFAULT,
    *,
    category: str = "Тест",
    price_from: Any = 100,
    price_to: Any = None,
    seconds: Any = 3600,
    online: str | None = None,
    description: str | None = None,
) -> list[Any]:
    return [
        category,
        ext_id,
        name,
        name,
        online or name,
        price_from,
        price_from if price_to is None else price_to,
        0,
        description,
        masters,
        seconds,
    ]


def _files(content: bytes, name: str = "services.xls") -> dict[str, Any]:
    return {"file": (name, content, "application/octet-stream")}


def _preview(s: Salon, content: bytes, token: str | None = None, expect: int = 200) -> Any:
    return s.api.post(
        "/services/import/altegio/preview",
        token=token or s.su,
        salon=s.id,
        files=_files(content),
        expect=expect,
    )


def _commit(
    s: Salon, content: bytes, token: str | None = None, expect: int = 200, **options: Any
) -> Any:
    return s.api.post(
        "/services/import/altegio",
        token=token or s.su,
        salon=s.id,
        files=_files(content),
        data={"options": json.dumps(options)},
        expect=expect,
    )


def _services(s: Salon) -> dict[str, dict[str, Any]]:
    items = s.api.get("/services", token=s.su, salon=s.id)
    return {i["name"]: i for i in items}


def _export(s: Salon, token: str | None = None, expect: int = 200) -> Any:
    return s.api.get("/services/export/altegio", token=token or s.su, salon=s.id, expect=expect)


# --- Preview ----------------------------------------------------------------------


def test_preview_sample_file_writes_nothing(api: Api) -> None:
    s = _fresh_salon(api)
    data = _preview(s, SERVICES_XLS)
    assert len(data["services"]) == 138
    assert len(data["masters"]) == 32
    assert data["errors"] == []
    counts = [m["servicesCount"] for m in data["masters"]]
    assert counts == sorted(counts, reverse=True)
    assert all(m["mappedMasterId"] is None for m in data["masters"])
    assert len(data["masters"][0]["sampleServices"]) == 3

    categories = {c["name"]: c for c in data["categories"]}
    assert len(categories) == 13
    assert categories["Фарби"]["servicesCount"] == 34
    assert categories["Фарби"]["looksLikeMaterials"] is True
    assert categories["Перукарські послуги для жінок"]["looksLikeMaterials"] is False
    # Одна услуга с нулевой длительностью — не материалы
    assert categories["Солярій"]["looksLikeMaterials"] is False
    assert all(c["existingCategoryId"] is None for c in categories.values())

    by_name = {svc["name"]: svc for svc in data["services"]}
    paint = by_name["Крем-фарба ColorING (1:1.5)"]
    assert paint["priceFrom"] == "6.50"
    assert paint["durationMinutes"] == 0
    assert "zero_duration" in paint["warnings"]

    haircut = by_name["Стрижка складна (каре, каскад, асиметрія)"]
    assert haircut["externalId"] == "10875992"
    assert (haircut["priceFrom"], haircut["priceTo"], haircut["durationMinutes"]) == (
        "400.00",
        "600.00",
        60,
    )
    assert haircut["match"] is None
    assert set(haircut["masterExternalIds"]) == {
        "1575963",
        "1959009",
        "1907364",
        "3103697",
        "1959209",
        "2526510",
        "2637624",
    }
    assert {"price_range", "master_overrides"} <= set(haircut["warnings"])
    # Строка 1907364##3103697 совпадает с базовой — не индивидуальная цена
    overrides = {tuple(o["masterExternalIds"]) for o in haircut["masterOverrides"]}
    assert ("1959209",) in overrides
    assert ("1907364", "3103697") not in overrides
    assert sum(1 for svc in data["services"] if svc["masterOverrides"]) == 69

    # Ничего не записано
    assert _services(s) == {}
    assert api.get("/imports?kind=services", token=s.su, salon=s.id) == []
    assert [c["name"] for c in api.get("/services/categories", token=s.su, salon=s.id)] == ["Інше"]


def test_preview_bad_files(new_salon: Salon) -> None:
    s = new_salon
    response = _preview(s, _xlsx([["x"]], headers=["Назва", "Ціна"]), expect=422)
    assert response["message"] == "Файл не схожий на вигрузку послуг з Altegio"
    _preview(s, b"garbage", expect=422)

    content = _xlsx(
        [
            # Нет строки «За замовчуванням»
            _row(1, "Без базової", "111"),
            # Две строки «За замовчуванням»
            _row(2, "Дві базові"),
            _row(2, "Дві базові"),
            # Ошибочные строки
            _row(3, "Ціна текстом", price_from="багато"),
            _row(4, "", seconds=60),
            _row(5, "Від'ємна", price_from=-1),
            _row(6, "Тривалість", seconds="довго"),
            _row(7, "Нормальна", online="Інша назва", price_to=150),
        ]
    )
    data = _preview(s, content)
    assert [svc["name"] for svc in data["services"]] == ["Нормальна"]
    assert set(data["services"][0]["warnings"]) == {"online_name_differs", "price_range"}
    errors = data["errors"]
    assert "Рядок 5: «Ціна від» — не число" in errors
    assert "Рядок 6: порожня «Назва» або «ID»" in errors
    assert "Рядок 7: «Ціна від» не може бути від'ємною" in errors
    assert "Рядок 8: «Тривалість» — не число" in errors
    assert "Послуга «Без базової» (ID 1): немає рядка «За замовчуванням»" in errors
    assert "Послуга «Дві базові» (ID 2): кілька рядків «За замовчуванням»" in errors
    # Ошибки строк приходят и в ответе commit, услуга с ошибкой пропускается
    result = _commit(s, content)
    assert result["createdServices"] == 1
    assert len(result["errors"]) == 6


# --- Commit -----------------------------------------------------------------------


def test_commit_sample_twice(api: Api) -> None:
    s = _fresh_salon(api)
    m1, _ = s.create_staff()
    m2, _ = s.create_staff()
    options = {
        "skipCategories": ["Фарби"],
        "masters": {"1575963": m1["id"], "1959009": m2["id"], "1541406": m1["id"]},
    }
    first = _commit(s, SERVICES_XLS, **options)
    assert first["createdServices"] == 104
    assert first["updatedServices"] == 0
    assert first["skippedServices"] == 34
    assert first["createdCategories"] == 12
    assert first["linkedMasters"] > 0

    services = _services(s)
    assert len(services) == 104
    haircut = services["Стрижка складна (каре, каскад, асиметрія)"]
    assert haircut["price"] == "400.00"
    assert haircut["durationMinutes"] == 60
    assert haircut["status"] == "active"
    assert haircut["category"]["name"] == "Перукарські послуги для жінок"
    assert {m["id"] for m in haircut["masters"]} == {m1["id"], m2["id"]}

    batches = api.get("/imports?kind=services", token=s.su, salon=s.id)
    assert batches[0]["id"] == first["batchId"]
    assert batches[0]["stats"]["created"] == 104

    # Сопоставление запоминается, услуги находятся по ссылке
    data = _preview(s, SERVICES_XLS)
    masters = {m["externalId"]: m["mappedMasterId"] for m in data["masters"]}
    assert masters["1575963"] == m1["id"]
    assert masters["1959009"] == m2["id"]
    assert masters["1907364"] is None
    matched = [svc for svc in data["services"] if svc["category"] != "Фарби"]
    assert {svc["match"]["by"] for svc in matched} == {"ref"}
    categories = {c["name"]: c for c in data["categories"]}
    assert categories["Візаж"]["existingCategoryId"] is not None

    # Повтор: дублей нет, цена «до», снятое сопоставление удаляется, связи остаются
    second = _commit(
        s, SERVICES_XLS, priceSource="to", skipCategories=["Фарби"], masters={"1575963": m1["id"]}
    )
    assert (second["createdServices"], second["updatedServices"]) == (0, 104)
    assert second["createdCategories"] == 0
    assert second["linkedMasters"] == 0
    services = _services(s)
    assert len(services) == 104
    haircut = services["Стрижка складна (каре, каскад, асиметрія)"]
    assert haircut["price"] == "600.00"
    assert {m["id"] for m in haircut["masters"]} == {m1["id"], m2["id"]}
    masters = {m["externalId"]: m["mappedMasterId"] for m in _preview(s, SERVICES_XLS)["masters"]}
    assert masters["1575963"] == m1["id"]
    assert masters["1959009"] is None

    audit = api.get("/audit?entity=service", token=s.su, salon=s.id)
    assert any(
        a["entityName"] == "Імпорт послуг з Altegio: створено 104, оновлено 0" for a in audit
    )


def test_match_by_name_uuid_and_category_ref(new_salon: Salon) -> None:
    s = new_salon
    tag = uuid.uuid4().hex[:6]
    category_id = s.service_category(f"Брови {tag}")
    own = s.api.post(
        "/services",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": f"Корекція {tag}", "price": 100, "categoryId": category_id, "color": "#f00"},
    )
    s.api.patch(f"/services/{own['id']}", token=s.su, salon=s.id, json={"status": "inactive"})

    # По названию без учёта регистра; категория — по названию
    content = _xlsx([_row(f"A{tag}", f"КОРЕКЦІЯ {tag}", category=f"брови {tag}", price_from=250)])
    data = _preview(s, content)
    assert data["services"][0]["match"] == {
        "serviceId": own["id"],
        "name": f"Корекція {tag}",
        "by": "name",
        "archived": False,
    }
    assert data["categories"][0]["existingCategoryId"] == category_id
    result = _commit(s, content)
    assert (result["createdServices"], result["updatedServices"]) == (0, 1)
    assert result["createdCategories"] == 0
    service = _services(s)[f"КОРЕКЦІЯ {tag}"]
    assert service["price"] == "250.00"
    assert service["color"] == "#f00"
    assert service["status"] == "inactive"  # статус не трогается

    # Переименованная категория находится по ссылке, услуга — по ссылке
    s.api.patch(
        f"/services/categories/{category_id}",
        token=s.su,
        salon=s.id,
        json={"name": f"Брови нові {tag}"},
    )
    content = _xlsx([_row(f"A{tag}", f"Інша назва {tag}", category=f"Брови {tag}")])
    data = _preview(s, content)
    assert data["services"][0]["match"]["by"] == "ref"
    assert data["categories"][0]["existingCategoryId"] == category_id
    result = _commit(s, content)
    assert (result["createdServices"], result["createdCategories"]) == (0, 0)
    assert _services(s)[f"Інша назва {tag}"]["category"]["id"] == category_id

    # ID — UUID нашей услуги
    content = _xlsx([_row(own["id"], f"Третя назва {tag}")])
    assert _preview(s, content)["services"][0]["match"]["by"] == "uuid"
    _commit(s, content)
    assert _services(s)[f"Третя назва {tag}"]["id"] == own["id"]

    # Архивная по UUID находится, но пропускается; по названию архивные не ищутся
    s.api.delete(f"/services/{own['id']}", token=s.su, salon=s.id)
    content = _xlsx([_row(own["id"], f"Третя назва {tag}")])
    match = _preview(s, content)["services"][0]["match"]
    assert (match["by"], match["archived"]) == ("uuid", True)
    content = _xlsx([_row(f"B{tag}", f"Третя назва {tag}")])
    assert _preview(s, content)["services"][0]["match"] is None


def test_archived_service_is_skipped(new_salon: Salon) -> None:
    s = new_salon
    tag = uuid.uuid4().hex[:6]
    master, _ = s.create_staff()
    name = f"Архівна {tag}"
    rows = [_row(f"R{tag}", name, price_from=300), _row(f"R{tag}", name, 7001)]
    first = _commit(s, _xlsx(rows))
    assert first["createdServices"] == 1
    service_id = _services(s)[name]["id"]
    s.api.delete(f"/services/{service_id}", token=s.su, salon=s.id)

    # Повторный импорт с новой ценой и мастером: услуга не меняется, новой нет
    rows = [_row(f"R{tag}", name, price_from=999), _row(f"R{tag}", name, 7001)]
    content = _xlsx(rows)
    match = _preview(s, content)["services"][0]["match"]
    assert match == {"serviceId": service_id, "name": name, "by": "ref", "archived": True}
    result = _commit(s, content, masters={"7001": master["id"]})
    assert (result["createdServices"], result["updatedServices"]) == (0, 0)
    assert (result["skippedServices"], result["archivedServices"]) == (1, 1)
    assert result["linkedMasters"] == 0
    assert name not in _services(s)
    archived = {a["id"]: a for a in s.api.get("/services?status=archived", token=s.su, salon=s.id)}[
        service_id
    ]
    assert archived["price"] == "300.00"
    assert archived["masters"] == []
    # Ссылка сохранилась — третий импорт снова находит ту же архивную услугу
    assert _preview(s, content)["services"][0]["match"]["serviceId"] == service_id


def test_zero_duration_skip_and_master_checks(new_salon: Salon) -> None:
    s = new_salon
    tag = uuid.uuid4().hex[:6]
    master, _ = s.create_staff()
    content = _xlsx(
        [
            _row(f"Z{tag}", f"Фарба {tag}", seconds=0, category=f"Матеріали {tag}"),
            _row(f"Z{tag}", f"Фарба {tag}", "9001##9002", seconds=0, category=f"Матеріали {tag}"),
            _row(f"Y{tag}", f"Оксид {tag}", seconds=0, category=f"Матеріали {tag}"),
            _row(f"X{tag}", f"Шампунь {tag}", seconds=0, category=f"Матеріали {tag}"),
            _row(f"N{tag}", f"Нормальна {tag}", seconds=2700, category=f"Послуги {tag}"),
            _row(f"N{tag}", f"Нормальна {tag}", 9001, seconds=2700, category=f"Послуги {tag}"),
        ]
    )
    data = _preview(s, content)
    categories = {c["name"]: c["looksLikeMaterials"] for c in data["categories"]}
    assert categories == {f"Матеріали {tag}": True, f"Послуги {tag}": False}

    # Мастер не из салона — 422, ничего не создано
    _commit(s, content, masters={"9001": str(uuid.uuid4())}, expect=422)
    assert f"Нормальна {tag}" not in _services(s)
    _commit(s, content, zeroDurationMinutes=1, expect=422)

    result = _commit(s, content, skipCategories=[f"Послуги {tag}"], zeroDurationMinutes=10)
    assert (result["createdServices"], result["skippedServices"]) == (3, 1)
    services = _services(s)
    assert services[f"Фарба {tag}"]["durationMinutes"] == 10
    assert f"Нормальна {tag}" not in services

    # Мастер из файла добавляется, уже привязанные не снимаются
    other, _ = s.create_staff()
    s.api.post(
        "/services",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": f"нормальна {tag}", "price": 1, "masterIds": [other["id"]]},
    )
    result = _commit(s, content, masters={"9001": master["id"]})
    assert result["linkedMasters"] == 2
    service = _services(s)[f"Нормальна {tag}"]
    assert service["durationMinutes"] == 45
    assert {m["id"] for m in service["masters"]} == {master["id"], other["id"]}


# --- Экспорт ----------------------------------------------------------------------


def _catalog(s: Salon) -> list[tuple[Any, ...]]:
    return sorted(
        (
            svc["category"]["name"],
            svc["name"],
            svc["price"],
            svc["durationMinutes"],
            svc["description"],
        )
        for svc in _services(s).values()
    )


def test_export_round_trip(api: Api) -> None:
    s = _fresh_salon(api)
    m1, mtoken = s.create_staff()
    _commit(s, SERVICES_XLS, masters={"1575963": m1["id"]})
    own = api.post(
        "/services",
        token=s.su,
        salon=s.id,
        expect=201,
        json={"name": "Своя послуга", "price": 50, "durationMinutes": 30, "masterIds": [m1["id"]]},
    )

    response = _export(s)
    assert "services.xlsx" in response.headers["content-disposition"]
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet.title == "Worksheet"
    rows = list(sheet.iter_rows(values_only=True))
    assert list(rows[0]) == HEADERS
    haircut = [r for r in rows if r[2] == "Стрижка складна (каре, каскад, асиметрія)"]
    assert haircut[0][1] == 10875992
    assert haircut[0][9] == DEFAULT
    assert haircut[0][10] == 3600
    assert haircut[1][9] == 1575963  # Altegio ID мастера из external_refs
    mine = [r for r in rows if r[2] == "Своя послуга"]
    assert mine[0][1] == own["id"]
    assert mine[1][9] == 1575963
    assert sum(1 for r in rows if r[9] == DEFAULT) == 139

    # Тот же салон: ничего не создаётся
    data = _preview(s, response.content)
    assert all(svc["match"] is not None for svc in data["services"])
    masters = {m["externalId"]: m["mappedMasterId"] for m in data["masters"]}
    assert masters == {"1575963": m1["id"]}
    result = _commit(s, response.content, masters=masters)
    assert (result["createdServices"], result["updatedServices"]) == (0, 139)
    assert result["createdCategories"] == 0
    assert len(_services(s)) == 139

    # Новый салон: тот же каталог
    other = _fresh_salon(api)
    result = _commit(other, response.content)
    assert result["createdServices"] == 139
    assert _catalog(other) == _catalog(s)

    # Мастер — 403
    _export(s, token=mtoken, expect=403)


def test_permissions(new_salon: Salon) -> None:
    s = new_salon
    _, master = s.create_staff()
    _, admin = s.create_staff("administrator")
    content = _xlsx([_row("P1", "Права")])
    _preview(s, content, token=master, expect=403)
    _commit(s, content, token=master, expect=403)
    _export(s, token=master, expect=403)
    _preview(s, content, token=admin)
    _export(s, token=admin)


@pytest.mark.parametrize("value", ["{", '{"priceSource": "avg"}'])
def test_bad_options(new_salon: Salon, value: str) -> None:
    s = new_salon
    s.api.post(
        "/services/import/altegio",
        token=s.su,
        salon=s.id,
        files=_files(_xlsx([_row("O1", "Опції")])),
        data={"options": value},
        expect=422,
    )
