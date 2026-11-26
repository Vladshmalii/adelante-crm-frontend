"""Мягкое удаление финансовых операций: finance_operations.deleted_at

Revision ID: b4d6f8a0c2e3
Revises: a1c3e5f7b9d2
Create Date: 2026-11-26 12:00:00

ВАЖНО: миграция прогоняется на все шард-БД неатомарно — она обязана быть
backward-compatible (expand → migrate → contract).

Expand-only: nullable-колонка; старый код её не читает и удалённых операций не создаёт.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4d6f8a0c2e3"
down_revision: str | Sequence[str] | None = "a1c3e5f7b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "finance_operations",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("finance_operations", "deleted_at")
