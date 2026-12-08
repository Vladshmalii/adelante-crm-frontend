"""Настройки уровня сети: токен Telegram-бота из CRM

Revision ID: 9d1f3b5c7e2a
Revises: 7c9e1a3b5d7f
Create Date: 2026-12-08 18:00:00

Expand-only: новая таблица, старый код её не знает (токен берёт из окружения).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "9d1f3b5c7e2a"
down_revision: str | Sequence[str] | None = "7c9e1a3b5d7f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "network_settings",
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("network_settings")
