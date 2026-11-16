"""Каталог услуг: импорт из Altegio и экспорт в его формате (docs/altegio-services.md).

Импорт двухфазный: preview разбирает файл и ничего не пишет, commit получает
тот же файл и решения администратора (цена «від»/«до», пропущенные категории,
сопоставление мастеров). Повторный импорт того же файла идемпотентен —
соответствия хранятся в external_refs. Права — администратор.
"""

import enum
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import Field, ValidationError
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin.deps import CurrentAuthor
from app.api.admin.services import (
    SYSTEM_CATEGORY,
    _validate_masters,
    category_sort_key,
    system_category,
)
from app.api.schemas import ApiModel, Envelope
from app.api.security import AdminUser, require_salon_access
from app.models.master import Master, master_salons
from app.models.shard import (
    AuditAction,
    ImportKind,
    Service,
    ServiceCategory,
    ServiceStatus,
    service_masters,
)
from app.services.audit import write_audit
from app.services.imports import delete_ref, finish_batch, get_refs, put_ref, start_batch
from app.services.spreadsheet import (
    SpreadsheetError,
    Table,
    cell_decimal,
    cell_id,
    cell_text,
    read_table,
    xlsx_response,
)
from app.services.text import uk_sort_key
from app.tenancy.deps import MasterSession, SalonId, TenantSession

router = APIRouter(
    prefix="/services", tags=["services"], dependencies=[Depends(require_salon_access)]
)

COL_CATEGORY = "Категорія"
COL_ID = "ID"
COL_NAME = "Назва"
COL_RECEIPT_NAME = "Назва в чеку"
COL_ONLINE_NAME = "Назва послуги для онлайн-запису"
COL_PRICE_FROM = "Ціна від"
COL_PRICE_TO = "Ціна до"
COL_API_ID = "API_ID"
COL_DESCRIPTION = "Опис"
COL_MASTERS = "ID спеціалістів"
COL_DURATION = "Тривалість"

HEADERS = [
    COL_CATEGORY,
    COL_ID,
    COL_NAME,
    COL_RECEIPT_NAME,
    COL_ONLINE_NAME,
    COL_PRICE_FROM,
    COL_PRICE_TO,
    COL_API_ID,
    COL_DESCRIPTION,
    COL_MASTERS,
    COL_DURATION,
]
REQUIRED = (COL_CATEGORY, COL_ID, COL_NAME, COL_PRICE_FROM, COL_MASTERS, COL_DURATION)
DEFAULT_MASTERS = "За замовчуванням"
MASTER_SEPARATOR = "##"
NOT_SERVICES_FILE = "Файл не схожий на вигрузку послуг з Altegio"

CENT = Decimal("0.01")
MAX_PRICE = Decimal("99999999.99")  # Numeric(10, 2)
MAX_NAME = 255
MAX_CATEGORY = 128
MAX_DESCRIPTION = 2000

# Категория «схоже на матеріали»: не меньше 3 услуг, из них ≥ 80% с нулевой длительностью
MATERIALS_MIN_SERVICES = 3
MATERIALS_SHARE = Decimal("0.8")

REF_SERVICE = "service"
REF_CATEGORY = "service_category"
REF_MASTER = "master"


class ServicesImportWarning(enum.StrEnum):
    ZERO_DURATION = "zero_duration"
    PRICE_RANGE = "price_range"
    ONLINE_NAME_DIFFERS = "online_name_differs"
    MASTER_OVERRIDES = "master_overrides"


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


# --- Разбор файла -----------------------------------------------------------------


@dataclass
class Variant:
    """Строка услуги: «За замовчуванням» (master_ids пуст) или группа мастеров."""

    row: int
    master_ids: list[str]
    price_from: Decimal
    price_to: Decimal
    minutes: int

    def same_terms(self, other: "Variant") -> bool:
        return (self.price_from, self.price_to, self.minutes) == (
            other.price_from,
            other.price_to,
            other.minutes,
        )


@dataclass
class ParsedService:
    external_id: str
    name: str
    category: str
    online_name: str
    description: str | None
    default: Variant
    groups: list[Variant]

    @property
    def master_ids(self) -> list[str]:
        """Все мастера услуги, в порядке появления, без повторов."""
        return list(dict.fromkeys(m for g in self.groups for m in g.master_ids))

    @property
    def overrides(self) -> list[Variant]:
        """Группы, у которых цена или длительность отличаются от базовых."""
        return [g for g in self.groups if not g.same_terms(self.default)]

    @property
    def warnings(self) -> list[ServicesImportWarning]:
        result = []
        if self.default.minutes == 0:
            result.append(ServicesImportWarning.ZERO_DURATION)
        if self.default.price_from != self.default.price_to:
            result.append(ServicesImportWarning.PRICE_RANGE)
        if self.online_name and self.online_name != self.name:
            result.append(ServicesImportWarning.ONLINE_NAME_DIFFERS)
        if self.overrides:
            result.append(ServicesImportWarning.MASTER_OVERRIDES)
        return result


@dataclass
class _Row:
    number: int
    external_id: str
    name: str
    category: str
    online_name: str
    description: str | None
    variant: Variant
    is_default: bool


def _price(value: Any, column: str, number: int) -> Decimal | None:
    try:
        price = cell_decimal(value)
    except ValueError:
        raise ValueError(f"Рядок {number}: «{column}» — не число") from None
    if price is None:
        return None
    if price < 0:
        raise ValueError(f"Рядок {number}: «{column}» не може бути від'ємною")
    if price > MAX_PRICE:
        raise ValueError(f"Рядок {number}: «{column}» — занадто велике число")
    return price.quantize(CENT, ROUND_HALF_UP)


def _minutes(value: Any, number: int) -> int:
    try:
        seconds = cell_decimal(value)
    except ValueError:
        seconds = None
    if seconds is None or seconds < 0:
        raise ValueError(f"Рядок {number}: «{COL_DURATION}» — не число")
    return int((seconds / 60).quantize(Decimal(1), ROUND_HALF_UP))


def _master_ids(value: Any) -> list[str] | None:
    """None — строка «За замовчуванням», иначе ID мастеров."""
    text = cell_text(value)
    if text.casefold() == DEFAULT_MASTERS.casefold():
        return None
    if isinstance(value, float | int):
        return [cell_id(value)]
    return [part.strip() for part in text.split(MASTER_SEPARATOR) if part.strip()]


def _parse_row(row: Any) -> _Row:
    number = row.number
    external_id = cell_id(row.get(COL_ID))
    name = cell_text(row.get(COL_NAME))
    if not external_id or not name:
        raise ValueError(f"Рядок {number}: порожня «{COL_NAME}» або «{COL_ID}»")
    price_from = _price(row.get(COL_PRICE_FROM), COL_PRICE_FROM, number)
    if price_from is None:
        raise ValueError(f"Рядок {number}: «{COL_PRICE_FROM}» — не число")
    price_to = _price(row.get(COL_PRICE_TO), COL_PRICE_TO, number)
    minutes = _minutes(row.get(COL_DURATION), number)
    masters = _master_ids(row.get(COL_MASTERS))
    if masters == []:
        raise ValueError(f"Рядок {number}: порожня «{COL_MASTERS}»")
    description = cell_text(row.get(COL_DESCRIPTION))[:MAX_DESCRIPTION] or None
    return _Row(
        number=number,
        external_id=external_id,
        name=name,
        category=cell_text(row.get(COL_CATEGORY)) or SYSTEM_CATEGORY,
        online_name=cell_text(row.get(COL_ONLINE_NAME)),
        description=description,
        variant=Variant(
            row=number,
            master_ids=masters or [],
            price_from=price_from,
            price_to=price_to if price_to is not None else price_from,
            minutes=minutes,
        ),
        is_default=masters is None,
    )


def parse_services(table: Table) -> tuple[list[ParsedService], list[str]]:
    """Строки → услуги (по ID). Ошибочные строки и услуги — в список ошибок."""
    try:
        table.require(*REQUIRED)
    except SpreadsheetError:
        raise HTTPException(422, NOT_SERVICES_FILE) from None

    errors: list[str] = []
    grouped: dict[str, list[_Row]] = {}
    for raw in table.rows:
        try:
            row = _parse_row(raw)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        grouped.setdefault(row.external_id, []).append(row)

    services: list[ParsedService] = []
    for external_id, rows in grouped.items():
        defaults = [r for r in rows if r.is_default]
        title = f"Послуга «{rows[0].name}» (ID {external_id})"
        if not defaults:
            errors.append(f"{title}: немає рядка «{DEFAULT_MASTERS}»")
            continue
        if len(defaults) > 1:
            errors.append(f"{title}: кілька рядків «{DEFAULT_MASTERS}»")
            continue
        base = defaults[0]
        if len(base.name) > MAX_NAME:
            errors.append(f"{title}: назва довша за {MAX_NAME} символів")
            continue
        if len(base.category) > MAX_CATEGORY:
            errors.append(f"{title}: назва категорії довша за {MAX_CATEGORY} символів")
            continue
        services.append(
            ParsedService(
                external_id=external_id,
                name=base.name,
                category=base.category,
                online_name=base.online_name,
                description=base.description,
                default=base.variant,
                groups=[r.variant for r in rows if not r.is_default],
            )
        )
    return services, errors


async def _read(file: UploadFile) -> tuple[list[ParsedService], list[str]]:
    try:
        table = read_table(await file.read())
    except SpreadsheetError as exc:
        raise HTTPException(422, str(exc)) from None
    return parse_services(table)


# --- Сопоставление с каталогом ----------------------------------------------------


@dataclass
class Catalog:
    """Каталог салона и внешние ссылки — для сопоставления без запросов в цикле."""

    services: dict[uuid.UUID, Service]
    categories: dict[uuid.UUID, ServiceCategory]
    service_refs: dict[str, uuid.UUID]
    category_refs: dict[str, uuid.UUID]
    master_refs: dict[str, uuid.UUID]
    active_masters: set[uuid.UUID]
    services_by_name: dict[str, Service] = field(default_factory=dict)
    categories_by_name: dict[str, ServiceCategory] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for service in sorted(self.services.values(), key=lambda s: str(s.id)):
            if service.status != ServiceStatus.ARCHIVED:
                self.services_by_name.setdefault(service.name.lower(), service)
        for category in self.categories.values():
            self.categories_by_name[category.name.lower()] = category

    def match(
        self, parsed: ParsedService, claimed: set[uuid.UUID]
    ) -> tuple[Service | None, Literal["ref", "uuid", "name"] | None]:
        """external_refs → ID как UUID нашей услуги → название среди неархивных.

        Найденная по ссылке или UUID архивная услуга возвращается как есть: импорт её
        пропускает (архивировали намеренно), по названию замену не ищем.
        """
        ref = self.service_refs.get(parsed.external_id)
        service = self.services.get(ref) if ref else None
        if service is not None and service.id not in claimed:
            return service, "ref"
        own_id = _as_uuid(parsed.external_id)
        service = self.services.get(own_id) if own_id else None
        if service is not None and service.id not in claimed:
            return service, "uuid"
        service = self.services_by_name.get(parsed.name.lower())
        if service is not None and service.id not in claimed:
            return service, "name"
        return None, None

    def category(self, name: str) -> ServiceCategory | None:
        ref = self.category_refs.get(name.lower())
        category = self.categories.get(ref) if ref else None
        return category or self.categories_by_name.get(name.lower())

    def mapped_master(self, external_id: str) -> uuid.UUID | None:
        """Сохранённое сопоставление или UUID нашего мастера; только активные в салоне."""
        ref = self.master_refs.get(external_id)
        if ref in self.active_masters:
            return ref
        own_id = _as_uuid(external_id)
        return own_id if own_id in self.active_masters else None


async def _active_masters(master_session: AsyncSession, salon_id: uuid.UUID) -> set[uuid.UUID]:
    return set(
        await master_session.scalars(
            select(master_salons.c.master_id)
            .join(Master, Master.id == master_salons.c.master_id)
            .where(
                master_salons.c.salon_id == salon_id,
                master_salons.c.is_active.is_(True),
                Master.is_active.is_(True),
            )
        )
    )


async def _catalog(
    tenant_session: AsyncSession, master_session: AsyncSession, salon_id: uuid.UUID
) -> Catalog:
    return Catalog(
        services={s.id: s for s in await tenant_session.scalars(select(Service))},
        categories={c.id: c for c in await tenant_session.scalars(select(ServiceCategory))},
        service_refs=await get_refs(tenant_session, REF_SERVICE),
        category_refs=await get_refs(tenant_session, REF_CATEGORY),
        master_refs=await get_refs(tenant_session, REF_MASTER),
        active_masters=await _active_masters(master_session, salon_id),
    )


# --- Preview ----------------------------------------------------------------------


class ServicesImportCategoryOut(ApiModel):
    name: str
    services_count: int
    existing_category_id: uuid.UUID | None
    # Все услуги категории с нулевой длительностью — похоже на материалы
    looks_like_materials: bool


class ServicesImportMatchOut(ApiModel):
    service_id: uuid.UUID
    name: str
    by: Literal["ref", "uuid", "name"]
    # Услуга в архиве — импорт её пропускает: не обновляет и не создаёт новую
    archived: bool = False


class ServicesImportOverrideOut(ApiModel):
    master_external_ids: list[str]
    price_from: Decimal
    price_to: Decimal
    duration_minutes: int


class ServicesImportServiceOut(ApiModel):
    external_id: str
    name: str
    category: str
    price_from: Decimal
    price_to: Decimal
    # Как в файле, после округления; 0 заменяется при импорте (zeroDurationMinutes)
    duration_minutes: int
    description: str | None
    master_external_ids: list[str]
    master_overrides: list[ServicesImportOverrideOut]
    # null — услуга будет создана
    match: ServicesImportMatchOut | None
    warnings: list[ServicesImportWarning]


class ServicesImportMasterOut(ApiModel):
    external_id: str
    services_count: int
    categories: list[str]
    sample_services: list[str]
    mapped_master_id: uuid.UUID | None


class ServicesImportPreviewOut(ApiModel):
    categories: list[ServicesImportCategoryOut]
    services: list[ServicesImportServiceOut]
    masters: list[ServicesImportMasterOut]
    errors: list[str]


def _looks_like_materials(items: list[ParsedService]) -> bool:
    """Почти все услуги категории без длительности — это материалы, а не услуги.

    В выгрузке заказчика в «Фарби» 32 из 34 позиций с нулевой длительностью,
    поэтому порог — доля, а не «все». Категории из одной-двух услуг не помечаются:
    «Солярій» с единственной услугой нулевой длительности — не материалы.
    """
    zero = sum(1 for s in items if s.default.minutes == 0)
    return len(items) >= MATERIALS_MIN_SERVICES and zero >= len(items) * MATERIALS_SHARE


def _categories_out(
    services: list[ParsedService], catalog: Catalog
) -> list[ServicesImportCategoryOut]:
    by_category: dict[str, list[ParsedService]] = {}
    for parsed in services:
        by_category.setdefault(parsed.category, []).append(parsed)
    result = []
    for name, items in by_category.items():
        existing = catalog.category(name)
        result.append(
            ServicesImportCategoryOut(
                name=name,
                services_count=len(items),
                existing_category_id=existing.id if existing else None,
                looks_like_materials=_looks_like_materials(items),
            )
        )
    return result


def _masters_out(
    services: Iterable[ParsedService], catalog: Catalog
) -> list[ServicesImportMasterOut]:
    stats: dict[str, ServicesImportMasterOut] = {}
    for parsed in services:
        for external_id in parsed.master_ids:
            item = stats.get(external_id)
            if item is None:
                item = stats[external_id] = ServicesImportMasterOut(
                    external_id=external_id,
                    services_count=0,
                    categories=[],
                    sample_services=[],
                    mapped_master_id=catalog.mapped_master(external_id),
                )
            item.services_count += 1
            if parsed.category not in item.categories:
                item.categories.append(parsed.category)
            if len(item.sample_services) < 3:
                item.sample_services.append(parsed.name)
    return sorted(stats.values(), key=lambda m: -m.services_count)


@router.post("/import/altegio/preview", response_model=Envelope[ServicesImportPreviewOut])
async def preview_altegio_import(
    file: UploadFile,
    _admin: AdminUser,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
) -> Envelope[ServicesImportPreviewOut]:
    """Разбор файла и сопоставление с каталогом. Ничего не пишет в БД."""
    services, errors = await _read(file)
    catalog = await _catalog(tenant_session, master_session, salon_id)
    claimed: set[uuid.UUID] = set()
    services_out = []
    for parsed in services:
        service, by = catalog.match(parsed, claimed)
        if service is not None:
            claimed.add(service.id)
        services_out.append(
            ServicesImportServiceOut(
                external_id=parsed.external_id,
                name=parsed.name,
                category=parsed.category,
                price_from=parsed.default.price_from,
                price_to=parsed.default.price_to,
                duration_minutes=parsed.default.minutes,
                description=parsed.description,
                master_external_ids=parsed.master_ids,
                master_overrides=[
                    ServicesImportOverrideOut(
                        master_external_ids=g.master_ids,
                        price_from=g.price_from,
                        price_to=g.price_to,
                        duration_minutes=g.minutes,
                    )
                    for g in parsed.overrides
                ],
                match=(
                    ServicesImportMatchOut(
                        service_id=service.id,
                        name=service.name,
                        by=by,
                        archived=service.status == ServiceStatus.ARCHIVED,
                    )
                    if service is not None and by is not None
                    else None
                ),
                warnings=parsed.warnings,
            )
        )
    return Envelope(
        data=ServicesImportPreviewOut(
            categories=_categories_out(services, catalog),
            services=services_out,
            masters=_masters_out(services, catalog),
            errors=errors,
        )
    )


# --- Commit -----------------------------------------------------------------------


class PriceSource(enum.StrEnum):
    FROM = "from"
    TO = "to"


class ServicesImportOptionsIn(ApiModel):
    price_source: PriceSource = PriceSource.FROM
    # Названия категорий из файла, услуги которых не импортируются
    skip_categories: list[str] = Field(default_factory=list)
    # ID мастера в Altegio → наш мастер; нет ключа или null — не привязывать
    masters: dict[str, uuid.UUID | None] = Field(default_factory=dict)
    zero_duration_minutes: int = Field(default=15, ge=5, le=480)


class ServicesImportResultOut(ApiModel):
    batch_id: uuid.UUID
    created_services: int
    updated_services: int
    created_categories: int
    # Снятые категории и архивные услуги
    skipped_services: int
    # Из них архивные: найдены по ссылке или UUID, но в архиве
    archived_services: int
    linked_masters: int
    errors: list[str]


def _options(raw: str) -> ServicesImportOptionsIn:
    try:
        return ServicesImportOptionsIn.model_validate_json(raw or "{}")
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise HTTPException(422, f"Некоректні параметри імпорту: {details}") from None


async def _resolve_category(
    tenant_session: AsyncSession, catalog: Catalog, name: str
) -> tuple[ServiceCategory, bool]:
    """Категория по ссылке или названию; нет — создаётся. Второе — создана ли."""
    category = catalog.category(name)
    created = False
    if category is None:
        if name.lower() == SYSTEM_CATEGORY.lower():
            category = await system_category(tenant_session)
        else:
            category = ServiceCategory(name=name, is_system=False)
            tenant_session.add(category)
            await tenant_session.flush()
            created = True
        catalog.categories[category.id] = category
        catalog.categories_by_name[category.name.lower()] = category
    catalog.category_refs[name.lower()] = category.id
    return category, created


@router.post("/import/altegio", response_model=Envelope[ServicesImportResultOut])
async def commit_altegio_import(
    file: UploadFile,
    _admin: AdminUser,
    author: CurrentAuthor,
    salon_id: SalonId,
    master_session: MasterSession,
    tenant_session: TenantSession,
    options: Annotated[str, Form(description="ServicesImportOptionsIn как JSON-строка")] = "{}",
) -> Envelope[ServicesImportResultOut]:
    """Импорт каталога: одна транзакция шарда, пакет import_batches(kind=services)."""
    opts = _options(options)
    services, errors = await _read(file)
    await _validate_masters(
        master_session, salon_id, list({m for m in opts.masters.values() if m is not None})
    )
    catalog = await _catalog(tenant_session, master_session, salon_id)
    batch = await start_batch(
        tenant_session, kind=ImportKind.SERVICES, file_name=file.filename, author=author
    )

    skip = {name.strip().lower() for name in opts.skip_categories}
    created = updated = created_categories = skipped = archived = linked = 0
    claimed: set[uuid.UUID] = set()
    for parsed in services:
        if parsed.category.lower() in skip:
            skipped += 1
            continue
        service, _by = catalog.match(parsed, claimed)
        if service is not None:
            claimed.add(service.id)
            if service.status == ServiceStatus.ARCHIVED:
                # Архивировали намеренно: не трогаем, мастеров не привязываем, ссылку не удаляем
                skipped += 1
                archived += 1
                continue
        category, category_created = await _resolve_category(
            tenant_session, catalog, parsed.category
        )
        created_categories += category_created
        await put_ref(tenant_session, REF_CATEGORY, parsed.category.lower(), category.id, batch)

        base = parsed.default
        fields = {
            "name": parsed.name,
            "category_id": category.id,
            "description": parsed.description,
            "price": base.price_to if opts.price_source == PriceSource.TO else base.price_from,
            "duration_minutes": base.minutes or opts.zero_duration_minutes,
        }
        if service is None:
            service = Service(**fields, status=ServiceStatus.ACTIVE)
            tenant_session.add(service)
            await tenant_session.flush()
            catalog.services[service.id] = service
            created += 1
            existing: set[uuid.UUID] = set()
        else:
            for name, value in fields.items():
                setattr(service, name, value)
            updated += 1
            existing = set(
                await tenant_session.scalars(
                    select(service_masters.c.master_id).where(
                        service_masters.c.service_id == service.id
                    )
                )
            )
        claimed.add(service.id)
        if _as_uuid(parsed.external_id) is None:
            await put_ref(tenant_session, REF_SERVICE, parsed.external_id, service.id, batch)

        # Мастера из файла добавляются, уже привязанные не снимаются
        wanted = {m for e in parsed.master_ids if (m := opts.masters.get(e)) is not None}
        for master_id in sorted(wanted - existing):
            await tenant_session.execute(
                insert(service_masters).values(service_id=service.id, master_id=master_id)
            )
            linked += 1

    # Сопоставление мастеров запоминается; ключ-UUID не сохраняется, null — удаляет
    file_masters = dict.fromkeys(m for s in services for m in s.master_ids)
    for external_id in file_masters:
        if _as_uuid(external_id) is not None:
            continue
        mapped = opts.masters.get(external_id)
        if mapped is not None:
            await put_ref(tenant_session, REF_MASTER, external_id, mapped, batch)
        else:
            await delete_ref(tenant_session, REF_MASTER, external_id)

    await finish_batch(
        tenant_session,
        batch,
        stats={
            "created": created,
            "updated": updated,
            "categories": created_categories,
            "skipped": skipped,
            "archived": archived,
            "masters": linked,
        },
        errors=errors,
    )
    write_audit(
        tenant_session,
        entity="service",
        entity_id="import",
        entity_name=f"Імпорт послуг з Altegio: створено {created}, оновлено {updated}",
        action=AuditAction.CREATED,
        author_id=author.id,
        author_name=author.name,
        details={"created": [None, created], "updated": [None, updated]},
    )
    return Envelope(
        data=ServicesImportResultOut(
            batch_id=batch.id,
            created_services=created,
            updated_services=updated,
            created_categories=created_categories,
            skipped_services=skipped,
            archived_services=archived,
            linked_masters=linked,
            errors=errors,
        )
    )


# --- Экспорт ----------------------------------------------------------------------


def _external(value: str) -> int | str:
    """Числовой ID Altegio — числом, как в его выгрузке; UUID — строкой."""
    return int(value) if value.isdigit() else value


def _reverse(refs: dict[str, uuid.UUID]) -> dict[uuid.UUID, str]:
    result: dict[uuid.UUID, str] = {}
    for external_id, internal_id in sorted(refs.items()):
        result.setdefault(internal_id, external_id)
    return result


def _export_row(
    category: ServiceCategory, service: Service, external_id: int | str, masters: int | str
) -> list[Any]:
    """Строка в порядке HEADERS; названия «в чеку» и «для онлайн-запису» — те же."""
    return [
        category.name,
        external_id,
        service.name,
        service.name,
        service.name,
        service.price,
        service.price,
        None,
        service.description,
        masters,
        service.duration_minutes * 60,
    ]


@router.get(
    "/export/altegio",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def export_altegio(_admin: AdminUser, tenant_session: TenantSession) -> StreamingResponse:
    """Каталог в формате выгрузки Altegio (.xlsx): активные и неактивные услуги."""
    categories = sorted(
        await tenant_session.scalars(select(ServiceCategory)), key=category_sort_key
    )
    services = list(
        await tenant_session.scalars(
            select(Service).where(Service.status != ServiceStatus.ARCHIVED)
        )
    )
    links: dict[uuid.UUID, list[uuid.UUID]] = {}
    for service_id, master_id in (
        await tenant_session.execute(
            select(service_masters.c.service_id, service_masters.c.master_id)
        )
    ).all():
        links.setdefault(service_id, []).append(master_id)
    service_ids = _reverse(await get_refs(tenant_session, REF_SERVICE))
    master_ids = _reverse(await get_refs(tenant_session, REF_MASTER))

    by_category: dict[uuid.UUID, list[Service]] = {}
    for service in services:
        by_category.setdefault(service.category_id, []).append(service)

    rows: list[list[Any]] = []
    for category in categories:
        for service in sorted(by_category.get(category.id, []), key=lambda s: uk_sort_key(s.name)):
            external_id = _external(service_ids.get(service.id, str(service.id)))
            rows.append(_export_row(category, service, external_id, DEFAULT_MASTERS))
            masters = sorted(master_ids.get(m, str(m)) for m in links.get(service.id, []))
            if len(masters) == 1:
                rows.append(_export_row(category, service, external_id, _external(masters[0])))
            elif masters:
                rows.append(
                    _export_row(category, service, external_id, MASTER_SEPARATOR.join(masters))
                )
    return xlsx_response("Worksheet", HEADERS, rows, "services.xlsx")
