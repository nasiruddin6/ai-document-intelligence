"""Persist cross-document verification snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "c11000000011"
down_revision = "b10000000010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("comparisons",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column("compared_document_id", sa.Uuid(), nullable=False),
        sa.Column("verification_status", sa.String(10), nullable=False),
        sa.Column("review_required", sa.Boolean(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("rules", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_comparisons"),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], ondelete="CASCADE",
                                name="fk_comparisons_source_document_id_documents"),
        sa.ForeignKeyConstraint(["compared_document_id"], ["documents.id"], ondelete="CASCADE",
                                name="fk_comparisons_compared_document_id_documents"),
        sa.CheckConstraint("source_document_id <> compared_document_id",
                           name="ck_comparisons_different_documents"),
        sa.CheckConstraint("verification_status IN ('matched', 'conflict', 'incomplete', "
                           "'unrelated', 'ambiguous')", name="ck_comparisons_verification_status"),
    )
    op.create_index("ix_comparisons_source_document_id_created_at", "comparisons",
                    ["source_document_id", "created_at"])
    op.create_index("ix_comparisons_compared_document_id", "comparisons", ["compared_document_id"])


def downgrade():
    op.drop_table("comparisons")
