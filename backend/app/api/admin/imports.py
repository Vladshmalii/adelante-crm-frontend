"""История импортов салона (altegio-import-base.md, раздел 4).

Откат — в доменных роутерах (inventory, finances): у каждого своя логика.
Права: история финансов — суперюзер, остальное — администратор.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.schemas import ApiModel, Envelope, PersonRef, page_meta
from app.api.security import AdminUser, forbidden, require_salon_access
from app.models.shard import ImportBatch, ImportBatchStatus, ImportKind
from app.tenancy.deps import TenantSession

router = APIRouter(
    prefix="/imports", tags=["imports"], dependencies=[Depends(require_salon_access)]
)


class ImportBatchOut(ApiModel):
    id: uuid.UUID
    kind: ImportKind
    file_name: str
    status: ImportBatchStatus
    stats: dict[str, Any]
    errors: list[str]
    period_from: datetime | None
    period_to: datetime | None
    author: PersonRef
    created_at: datetime
    rolled_back_at: datetime | None
    rolled_back_by: PersonRef | None


def import_batch_out(batch: ImportBatch) -> ImportBatchOut:
    return ImportBatchOut(
        id=batch.id,
        kind=batch.kind,
        file_name=batch.file_name,
        status=batch.status,
        stats=batch.stats or {},
        errors=batch.errors or [],
        period_from=batch.period_from,
        period_to=batch.period_to,
        author=PersonRef(
            id=str(batch.author_id) if batch.author_id else None, name=batch.author_name
        ),
        created_at=batch.created_at,
        rolled_back_at=batch.rolled_back_at,
        rolled_back_by=(
            PersonRef(
                id=str(batch.rolled_back_by_id) if batch.rolled_back_by_id else None,
                name=batch.rolled_back_by_name,
            )
            if batch.rolled_back_at
            else None
        ),
    )


@router.get("", response_model=Envelope[list[ImportBatchOut]])
async def list_imports(
    user: AdminUser,
    tenant_session: TenantSession,
    kind: ImportKind,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(alias="perPage", ge=1, le=100)] = 20,
) -> Envelope[list[ImportBatchOut]]:
    if kind == ImportKind.FINANCES and not user.is_superuser:
        raise forbidden()
    query = select(ImportBatch).where(ImportBatch.kind == kind)
    total = await tenant_session.scalar(select(func.count()).select_from(query.subquery()))
    batches = await tenant_session.scalars(
        query.order_by(ImportBatch.created_at.desc(), ImportBatch.id)
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    return Envelope(
        data=[import_batch_out(b) for b in batches],
        meta=page_meta(page, per_page, total or 0),
    )
