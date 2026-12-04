"""Запись без клиента; фото услуг

Revision ID: d7f9b1c3e5a6
Revises: c5e7a9b1d3f4
Create Date: 2026-12-04 12:00:00

ВАЖНО: миграция прогоняется на все шард-БД неатомарно — она обязана быть
backward-compatible (expand → migrate → contract).

Expand-only: records.client_id / client_name / client_phone становятся nullable
(старый код всегда их заполняет); services.photo_urls — с серверным значением
по умолчанию, старый код её не читает.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "d7f9b1c3e5a6"
down_revision: str | Sequence[str] | None = "c5e7a9b1d3f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("records", "client_id", existing_type=sa.Uuid(), nullable=True)
    op.alter_column("records", "client_name", existing_type=sa.String(255), nullable=True)
    op.alter_column("records", "client_phone", existing_type=sa.String(32), nullable=True)
    op.add_column(
        "services",
        sa.Column("photo_urls", JSONB(), server_default="[]", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("services", "photo_urls")
    # Записи без клиента при откате удалить нельзя молча — откат упадёт, если они есть
    op.alter_column("records", "client_phone", existing_type=sa.String(32), nullable=False)
    op.alter_column("records", "client_name", existing_type=sa.String(255), nullable=False)
    op.alter_column("records", "client_id", existing_type=sa.Uuid(), nullable=False)
