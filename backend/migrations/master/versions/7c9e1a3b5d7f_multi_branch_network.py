"""Сеть филиалов: время на дорогу, переопределения мастера, связки услуг, склейка мастеров

Revision ID: 7c9e1a3b5d7f
Revises: 6b8d0f2a4c6e
Create Date: 2026-11-30 12:00:00

Expand-only (multi-branch-masters.md): новые таблицы и nullable masters.merged_into_id —
код до выкатки их не знает.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7c9e1a3b5d7f"
down_revision: str | Sequence[str] | None = "6b8d0f2a4c6e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pair_checks() -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint("salon_a_id < salon_b_id", name="ordered_pair"),
        sa.CheckConstraint("minutes >= 0 AND minutes <= 240", name="minutes_range"),
    ]


def upgrade() -> None:
    op.add_column("masters", sa.Column("merged_into_id", sa.Uuid(), nullable=True))
    op.create_table(
        "salon_travel_times",
        sa.Column("salon_a_id", sa.Uuid(), sa.ForeignKey("salons.id"), nullable=False),
        sa.Column("salon_b_id", sa.Uuid(), sa.ForeignKey("salons.id"), nullable=False),
        sa.Column("minutes", sa.SmallInteger(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        *_pair_checks(),
        sa.PrimaryKeyConstraint("salon_a_id", "salon_b_id"),
    )
    op.create_table(
        "master_travel_overrides",
        sa.Column("master_id", sa.Uuid(), sa.ForeignKey("masters.id"), nullable=False),
        sa.Column("salon_a_id", sa.Uuid(), sa.ForeignKey("salons.id"), nullable=False),
        sa.Column("salon_b_id", sa.Uuid(), sa.ForeignKey("salons.id"), nullable=False),
        sa.Column("minutes", sa.SmallInteger(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        *_pair_checks(),
        sa.PrimaryKeyConstraint("master_id", "salon_a_id", "salon_b_id"),
    )
    op.create_table(
        "service_links",
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("salon_id", sa.Uuid(), sa.ForeignKey("salons.id"), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("service_id"),
    )
    op.create_index(
        "ix_service_links_group_salon", "service_links", ["group_id", "salon_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_service_links_group_salon", table_name="service_links")
    op.drop_table("service_links")
    op.drop_table("master_travel_overrides")
    op.drop_table("salon_travel_times")
    op.drop_column("masters", "merged_into_id")
