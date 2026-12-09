"""Durable job outbox and background job history operation."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d12000000012"
down_revision = "c11000000011"
branch_labels = None
depends_on = None
OLD_OPERATIONS = ("upload", "pipeline", "text_extraction", "ocr", "invoice_extraction",
                  "validation", "embedding", "comparison")


def operations(values):
    op.drop_constraint(op.f("ck_processing_history_operation"), "processing_history", type_="check")
    op.create_check_constraint("operation", "processing_history",
        "operation IN (" + ", ".join(repr(value) for value in values) + ")")


def upgrade():
    operations((*OLD_OPERATIONS, "background_job"))
    op.create_table("background_jobs",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("status", sa.String(9), server_default="queued", nullable=False),
        sa.Column("active_key", sa.String(100), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.String(155), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("dispatch_error", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_background_jobs"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE",
                                name="fk_background_jobs_document_id_documents"),
        sa.UniqueConstraint("active_key", name="uq_background_jobs_active_key"),
        sa.UniqueConstraint("task_id", name="uq_background_jobs_task_id"),
        sa.CheckConstraint("kind IN ('document', 'ocr', 'extraction', 'validation', 'verification')",
                           name="ck_background_jobs_job_kind"),
        sa.CheckConstraint("status IN ('queued', 'running', 'retry', 'succeeded', 'failed')",
                           name="ck_background_jobs_job_status"),
    )
    op.create_index("ix_background_jobs_document_id_created_at", "background_jobs",
                    ["document_id", "created_at"])
    op.create_index("ix_background_jobs_pending", "background_jobs", ["status", "next_attempt_at"],
                    postgresql_where=sa.text("status IN ('queued', 'retry', 'running')"))


def downgrade():
    op.drop_table("background_jobs")
    op.execute("DELETE FROM processing_history WHERE operation = 'background_job'")
    operations(OLD_OPERATIONS)
