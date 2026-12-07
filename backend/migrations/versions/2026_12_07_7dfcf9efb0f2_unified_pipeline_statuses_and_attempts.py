"""Unified pipeline: new statuses, the "pipeline" history step, attempt tracking.

* ``documents.processing_status`` gains ``extracted`` and ``review_required``
  (the column grows from VARCHAR(10) to VARCHAR(15) for ``review_required``).
* ``processing_history.operation`` gains ``pipeline`` (one row per attempt).
* ``documents`` gains ``processing_attempts``, ``processing_started_at``,
  ``last_error_code`` and ``last_error_retryable`` for retries and for
  claiming a document exactly once.

Additive: no row is deleted or changed on upgrade.

Downgrade note: documents in the new statuses go back to ``processing``
(what the extraction services left behind before this revision), and
``pipeline`` history rows are deleted because the old CHECK does not allow
them.

Revision ID: 7dfcf9efb0f2
Revises: 02d92312381a
Create Date: 2026-12-07 21:19:53.880296+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7dfcf9efb0f2"
down_revision: str | Sequence[str] | None = "02d92312381a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATUSES = ("uploaded", "queued", "processing", "completed", "failed")
NEW_STATUSES = (
    "uploaded",
    "queued",
    "processing",
    "extracted",
    "review_required",
    "completed",
    "failed",
)
OLD_OPERATIONS = (
    "upload",
    "text_extraction",
    "ocr",
    "invoice_extraction",
    "validation",
    "embedding",
    "comparison",
)
NEW_OPERATIONS = ("upload", "pipeline", *OLD_OPERATIONS[1:])


def _in_list(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    # Constraint names come from the naming convention: ck_<table>_<name>.
    op.drop_constraint(op.f("ck_documents_processing_status"), "documents", type_="check")
    op.alter_column(
        "documents",
        "processing_status",
        existing_type=sa.String(length=10),
        type_=sa.String(length=15),
        existing_nullable=False,
        existing_server_default=sa.text("'uploaded'::character varying"),
    )
    op.create_check_constraint(
        "processing_status", "documents", _in_list("processing_status", NEW_STATUSES)
    )

    op.drop_constraint(op.f("ck_processing_history_operation"), "processing_history", type_="check")
    op.create_check_constraint(
        "operation", "processing_history", _in_list("operation", NEW_OPERATIONS)
    )

    op.add_column(
        "documents",
        sa.Column("processing_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "documents", sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("documents", sa.Column("last_error_code", sa.String(length=64), nullable=True))
    op.add_column("documents", sa.Column("last_error_retryable", sa.Boolean(), nullable=True))
    op.create_check_constraint(
        "processing_attempts_non_negative", "documents", "processing_attempts >= 0"
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_documents_processing_attempts_non_negative"), "documents", type_="check"
    )
    op.drop_column("documents", "last_error_retryable")
    op.drop_column("documents", "last_error_code")
    op.drop_column("documents", "processing_started_at")
    op.drop_column("documents", "processing_attempts")

    op.drop_constraint(op.f("ck_processing_history_operation"), "processing_history", type_="check")
    op.execute("DELETE FROM processing_history WHERE operation = 'pipeline'")
    op.create_check_constraint(
        "operation", "processing_history", _in_list("operation", OLD_OPERATIONS)
    )

    op.drop_constraint(op.f("ck_documents_processing_status"), "documents", type_="check")
    op.execute(
        "UPDATE documents SET processing_status = 'processing' "
        "WHERE processing_status IN ('extracted', 'review_required')"
    )
    op.alter_column(
        "documents",
        "processing_status",
        existing_type=sa.String(length=15),
        type_=sa.String(length=10),
        existing_nullable=False,
        existing_server_default=sa.text("'uploaded'::character varying"),
    )
    op.create_check_constraint(
        "processing_status", "documents", _in_list("processing_status", OLD_STATUSES)
    )
