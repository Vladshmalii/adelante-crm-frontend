"""Импорт из Altegio: пакеты, внешние ссылки, колонки журналов склада и финансов

Revision ID: a1c3e5f7b9d2
Revises: 8d0b2c4e6f1a
Create Date: 2026-11-16 22:00:00

ВАЖНО: миграция прогоняется на все шард-БД неатомарно — она обязана быть
backward-compatible (expand → migrate → contract).

Expand-only (altegio-import-base.md, раздел 1): две новые таблицы и nullable-колонки;
affects_stock — NOT NULL с server default true, старый код её не читает.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1c3e5f7b9d2"
down_revision: str | Sequence[str] | None = "8d0b2c4e6f1a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCE = sa.Enum("altegio", name="importsource", native_enum=False, length=16)


def upgrade() -> None:
    op.create_table(
        "import_batches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source", SOURCE, nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "services", "inventory", "finances", name="importkind", native_enum=False, length=32
            ),
            nullable=False,
        ),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "completed", "rolled_back", name="importbatchstatus", native_enum=False, length=16
            ),
            nullable=False,
        ),
        sa.Column("stats", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("errors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("period_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("period_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("author_name", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rolled_back_by_id", sa.Uuid(), nullable=True),
        sa.Column("rolled_back_by_name", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_batches")),
    )
    op.create_index(
        "ix_import_batches_kind_created_at", "import_batches", ["kind", "created_at"], unique=False
    )

    op.create_table(
        "external_refs",
        sa.Column("source", SOURCE, nullable=False),
        sa.Column("entity", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("internal_id", sa.Uuid(), nullable=False),
        sa.Column("import_batch_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["import_batch_id"],
            ["import_batches.id"],
            name=op.f("fk_external_refs_import_batch_id_import_batches"),
        ),
        sa.PrimaryKeyConstraint("source", "entity", "external_id", name=op.f("pk_external_refs")),
    )
    op.create_index(
        "ix_external_refs_entity_internal_id",
        "external_refs",
        ["entity", "internal_id"],
        unique=False,
    )

    op.add_column("stock_movements", sa.Column("counterparty", sa.String(length=255)))
    op.add_column("stock_movements", sa.Column("cost_amount", sa.Numeric(precision=12, scale=2)))
    op.add_column("stock_movements", sa.Column("external_purpose", sa.String(length=64)))
    op.add_column("stock_movements", sa.Column("import_batch_id", sa.Uuid()))
    op.add_column(
        "stock_movements",
        sa.Column("affects_stock", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_foreign_key(
        op.f("fk_stock_movements_import_batch_id_import_batches"),
        "stock_movements",
        "import_batches",
        ["import_batch_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_stock_movements_import_batch_id"), "stock_movements", ["import_batch_id"]
    )

    op.add_column("finance_operations", sa.Column("counterparty", sa.String(length=255)))
    op.add_column("finance_operations", sa.Column("document_number", sa.String(length=64)))
    op.add_column("finance_operations", sa.Column("import_batch_id", sa.Uuid()))
    op.create_foreign_key(
        op.f("fk_finance_operations_import_batch_id_import_batches"),
        "finance_operations",
        "import_batches",
        ["import_batch_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_finance_operations_import_batch_id"), "finance_operations", ["import_batch_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_finance_operations_import_batch_id"), table_name="finance_operations")
    op.drop_constraint(
        op.f("fk_finance_operations_import_batch_id_import_batches"),
        "finance_operations",
        type_="foreignkey",
    )
    op.drop_column("finance_operations", "import_batch_id")
    op.drop_column("finance_operations", "document_number")
    op.drop_column("finance_operations", "counterparty")

    op.drop_index(op.f("ix_stock_movements_import_batch_id"), table_name="stock_movements")
    op.drop_constraint(
        op.f("fk_stock_movements_import_batch_id_import_batches"),
        "stock_movements",
        type_="foreignkey",
    )
    op.drop_column("stock_movements", "affects_stock")
    op.drop_column("stock_movements", "import_batch_id")
    op.drop_column("stock_movements", "external_purpose")
    op.drop_column("stock_movements", "cost_amount")
    op.drop_column("stock_movements", "counterparty")

    op.drop_index("ix_external_refs_entity_internal_id", table_name="external_refs")
    op.drop_table("external_refs")
    op.drop_index("ix_import_batches_kind_created_at", table_name="import_batches")
    op.drop_table("import_batches")
