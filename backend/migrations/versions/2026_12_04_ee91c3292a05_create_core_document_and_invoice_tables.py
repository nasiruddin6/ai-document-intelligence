"""Create core document and invoice tables.

Tables: documents, extracted_texts, invoices, invoice_line_items,
validation_errors, processing_history. See docs/database/schema.md.

Every child table references its parent with ON DELETE CASCADE, so deleting
a document removes all data derived from it. Downgrade drops the tables (and
their data) in reverse dependency order.

Revision ID: ee91c3292a05
Revises: 482723fcc0a1
Create Date: 2026-12-04 18:41:29.402188+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "ee91c3292a05"
down_revision: str | Sequence[str] | None = "482723fcc0a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("stored_filename", sa.String(length=255), nullable=False),
        sa.Column(
            "file_type",
            sa.Enum(
                "pdf",
                "jpg",
                "png",
                "tiff",
                "xlsx",
                "xls",
                "csv",
                name="file_type",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("mime_type", sa.String(length=127), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False, comment="Size in bytes"),
        sa.Column(
            "file_hash", sa.CHAR(length=64), nullable=False, comment="SHA-256, lowercase hex"
        ),
        sa.Column(
            "processing_status",
            sa.Enum(
                "uploaded",
                "queued",
                "processing",
                "completed",
                "failed",
                name="processing_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="uploaded",
            nullable=False,
        ),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "file_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_documents_file_hash_sha256_hex")
        ),
        sa.CheckConstraint("file_size > 0", name=op.f("ck_documents_file_size_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("file_hash", name=op.f("uq_documents_file_hash")),
        sa.UniqueConstraint("stored_filename", name=op.f("uq_documents_stored_filename")),
    )
    op.create_index(
        "ix_documents_processing_status_uploaded_at",
        "documents",
        ["processing_status", "uploaded_at"],
        unique=False,
    )
    op.create_index("ix_documents_uploaded_at", "documents", ["uploaded_at"], unique=False)
    op.create_table(
        "extracted_texts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("extracted_content", sa.Text(), nullable=False),
        sa.Column(
            "extraction_method",
            sa.Enum(
                "native_text",
                "ocr",
                "spreadsheet",
                name="extraction_method",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "ocr_confidence",
            sa.Numeric(precision=5, scale=2),
            nullable=True,
            comment="Tesseract mean confidence 0-100; NULL unless OCR",
        ),
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english', coalesce(extracted_content, ''))", persisted=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "ocr_confidence IS NULL OR (ocr_confidence >= 0 AND ocr_confidence <= 100)",
            name=op.f("ck_extracted_texts_ocr_confidence_range"),
        ),
        sa.CheckConstraint(
            "page_number >= 1", name=op.f("ck_extracted_texts_page_number_positive")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_extracted_texts_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extracted_texts")),
        sa.UniqueConstraint(
            "document_id",
            "page_number",
            "extraction_method",
            name=op.f("uq_extracted_texts_document_id_page_number_extraction_method"),
        ),
    )
    op.create_index(
        "ix_extracted_texts_search_vector",
        "extracted_texts",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_table(
        "invoices",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_number", sa.String(length=100), nullable=True),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("supplier_name", sa.String(length=255), nullable=True),
        sa.Column("customer_name", sa.String(length=255), nullable=True),
        sa.Column("subtotal", sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column("tax", sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column("total", sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column("currency", sa.CHAR(length=3), nullable=True, comment="ISO 4217, e.g. USD"),
        sa.Column(
            "confidence_score",
            sa.Numeric(precision=5, scale=4),
            nullable=True,
            comment="Extraction confidence 0-1",
        ),
        sa.Column("review_required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("raw_extraction", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_invoices_currency_iso4217")),
        sa.CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 1",
            name=op.f("ck_invoices_confidence_score_range"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_invoices_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoices")),
        sa.UniqueConstraint(
            "document_id", "invoice_number", name=op.f("uq_invoices_document_id_invoice_number")
        ),
    )
    op.create_index("ix_invoices_invoice_date", "invoices", ["invoice_date"], unique=False)
    op.create_index("ix_invoices_invoice_number", "invoices", ["invoice_number"], unique=False)
    op.create_index(
        "ix_invoices_review_required",
        "invoices",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("review_required"),
    )
    op.create_index(
        "ix_invoices_supplier_name_trgm",
        "invoices",
        ["supplier_name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"supplier_name": "gin_trgm_ops"},
    )
    op.create_table(
        "processing_history",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column(
            "operation",
            sa.Enum(
                "upload",
                "text_extraction",
                "ocr",
                "invoice_extraction",
                "validation",
                "embedding",
                "comparison",
                name="operation",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "started",
                "succeeded",
                "failed",
                name="status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="started",
            nullable=False,
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("celery_task_id", sa.String(length=155), nullable=True),
        sa.CheckConstraint(
            "(status = 'started') = (completed_at IS NULL)",
            name=op.f("ck_processing_history_completed_at_matches_status"),
        ),
        sa.CheckConstraint(
            "status <> 'failed' OR error_message IS NOT NULL",
            name=op.f("ck_processing_history_failed_has_error_message"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_processing_history_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_processing_history")),
    )
    op.create_index(
        "ix_processing_history_celery_task_id",
        "processing_history",
        ["celery_task_id"],
        unique=False,
    )
    op.create_index(
        "ix_processing_history_document_id_started_at",
        "processing_history",
        ["document_id", "started_at"],
        unique=False,
    )
    op.create_table(
        "invoice_line_items",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("unit_price", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("tax", sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column("line_total", sa.Numeric(precision=18, scale=2), nullable=True),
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
        sa.CheckConstraint(
            "line_number >= 1", name=op.f("ck_invoice_line_items_line_number_positive")
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_invoice_line_items_invoice_id_invoices"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_line_items")),
        sa.UniqueConstraint(
            "invoice_id", "line_number", name=op.f("uq_invoice_line_items_invoice_id_line_number")
        ),
    )
    op.create_table(
        "validation_errors",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("line_item_id", sa.Uuid(), nullable=True),
        sa.Column(
            "field_name", sa.String(length=100), nullable=False, comment="e.g. total, line_total"
        ),
        sa.Column(
            "error_type",
            sa.String(length=50),
            nullable=False,
            comment="Rule code, e.g. TOTAL_MISMATCH",
        ),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "severity",
            sa.Enum(
                "info",
                "warning",
                "error",
                name="severity",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("expected_value", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("actual_value", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("resolved", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "resolved = (resolved_at IS NOT NULL)",
            name=op.f("ck_validation_errors_resolved_matches_resolved_at"),
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_validation_errors_invoice_id_invoices"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["line_item_id"],
            ["invoice_line_items.id"],
            name=op.f("fk_validation_errors_line_item_id_invoice_line_items"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_validation_errors")),
    )
    op.create_index(
        "ix_validation_errors_invoice_id_resolved",
        "validation_errors",
        ["invoice_id", "resolved"],
        unique=False,
    )
    op.create_index(
        "ix_validation_errors_line_item_id", "validation_errors", ["line_item_id"], unique=False
    )
    op.create_index(
        "ix_validation_errors_open_by_severity",
        "validation_errors",
        ["severity"],
        unique=False,
        postgresql_where=sa.text("NOT resolved"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_validation_errors_open_by_severity",
        table_name="validation_errors",
        postgresql_where=sa.text("NOT resolved"),
    )
    op.drop_index("ix_validation_errors_line_item_id", table_name="validation_errors")
    op.drop_index("ix_validation_errors_invoice_id_resolved", table_name="validation_errors")
    op.drop_table("validation_errors")
    op.drop_table("invoice_line_items")
    op.drop_index("ix_processing_history_document_id_started_at", table_name="processing_history")
    op.drop_index("ix_processing_history_celery_task_id", table_name="processing_history")
    op.drop_table("processing_history")
    op.drop_index(
        "ix_invoices_supplier_name_trgm",
        table_name="invoices",
        postgresql_using="gin",
        postgresql_ops={"supplier_name": "gin_trgm_ops"},
    )
    op.drop_index(
        "ix_invoices_review_required",
        table_name="invoices",
        postgresql_where=sa.text("review_required"),
    )
    op.drop_index("ix_invoices_invoice_number", table_name="invoices")
    op.drop_index("ix_invoices_invoice_date", table_name="invoices")
    op.drop_table("invoices")
    op.drop_index(
        "ix_extracted_texts_search_vector", table_name="extracted_texts", postgresql_using="gin"
    )
    op.drop_table("extracted_texts")
    op.drop_index("ix_documents_uploaded_at", table_name="documents")
    op.drop_index("ix_documents_processing_status_uploaded_at", table_name="documents")
    op.drop_table("documents")
