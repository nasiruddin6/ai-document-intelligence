"""Model behaviour against the real PostgreSQL test database.

Each test runs inside a transaction that is rolled back (see ``db_session``).
"""

import hashlib
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.db.session import Database
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    FileType,
    Invoice,
    InvoiceLineItem,
    InvoiceValidationError,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    Severity,
)

# ----------------------------------------------------------------------- builders


def make_document(**overrides: Any) -> Document:
    token = uuid.uuid4().hex
    values: dict[str, Any] = {
        "original_filename": "invoice-001.pdf",
        "stored_filename": f"{token}.pdf",
        "file_type": FileType.PDF,
        "mime_type": "application/pdf",
        "file_size": 12_345,
        "file_hash": hashlib.sha256(token.encode()).hexdigest(),
    }
    values.update(overrides)
    return Document(**values)


def make_invoice(document: Document, **overrides: Any) -> Invoice:
    values: dict[str, Any] = {
        "document": document,
        "invoice_number": "INV-001",
        "invoice_date": date(2026, 11, 30),
        "supplier_name": "Acme Supplies Ltd",
        "customer_name": "Globex Corporation",
        "subtotal": Decimal("100.00"),
        "tax": Decimal("15.00"),
        "total": Decimal("115.00"),
        "currency": "USD",
        "confidence_score": Decimal("0.9512"),
    }
    values.update(overrides)
    return Invoice(**values)


def expect_integrity_error(session: Session, constraint: str) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        session.flush()
    session.rollback()


def raw_insert_fails(session: Session, sql: str, params: dict[str, Any], constraint: str) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        session.execute(text(sql), params)
    session.rollback()


# ------------------------------------------------------------------ create & defaults


def test_document_gets_ids_defaults_and_server_timestamps(db_session: Session) -> None:
    document = make_document()
    db_session.add(document)
    db_session.flush()
    db_session.refresh(document)

    assert isinstance(document.id, uuid.UUID)
    assert document.processing_status is ProcessingStatus.UPLOADED
    assert isinstance(document.uploaded_at, datetime) and document.uploaded_at.tzinfo is not None
    assert document.updated_at is not None
    assert document.processed_at is None


def test_database_generates_uuid_when_inserting_without_orm(db_session: Session) -> None:
    new_id = db_session.execute(
        text(
            "INSERT INTO documents (original_filename, stored_filename, file_type, mime_type,"
            " file_size, file_hash) VALUES ('a.csv', 'x.csv', 'csv', 'text/csv', 10, :h)"
            " RETURNING id"
        ),
        {"h": "a" * 64},
    ).scalar_one()

    assert isinstance(new_id, uuid.UUID)


def test_full_document_graph_round_trips(db_session: Session) -> None:
    document = make_document()
    document.extracted_texts = [
        ExtractedText(
            page_number=2, extracted_content="Page two", extraction_method=ExtractionMethod.OCR
        ),
        ExtractedText(
            page_number=1,
            extracted_content="Page one",
            extraction_method=ExtractionMethod.NATIVE_TEXT,
        ),
    ]
    invoice = make_invoice(document)
    invoice.line_items = [
        InvoiceLineItem(
            line_number=2,
            description="Cable",
            quantity=Decimal("3"),
            unit_price=Decimal("10"),
            line_total=Decimal("30.00"),
        ),
        InvoiceLineItem(
            line_number=1,
            description="Adapter",
            quantity=Decimal("2.5"),
            unit_price=Decimal("28.0000"),
            line_total=Decimal("70.00"),
        ),
    ]
    invoice.validation_errors = [
        InvoiceValidationError(
            field_name="line_total",
            error_type="LINE_TOTAL_MISMATCH",
            message="2.5 x 28.00 = 70.00",
            severity=Severity.INFO,
            line_item=invoice.line_items[1],
        )
    ]
    document.processing_history = [
        ProcessingHistory(operation=ProcessingOperation.UPLOAD, status=OperationStatus.STARTED)
    ]
    db_session.add(document)
    db_session.commit()
    db_session.expunge_all()

    loaded = db_session.get(Document, document.id)
    assert loaded is not None
    assert [p.page_number for p in loaded.extracted_texts] == [1, 2]  # ordered
    assert len(loaded.invoices) == 1
    loaded_invoice = loaded.invoices[0]
    assert [li.line_number for li in loaded_invoice.line_items] == [1, 2]  # ordered
    assert loaded_invoice.validation_errors[0].line_item is loaded_invoice.line_items[0]
    assert loaded.processing_history[0].operation is ProcessingOperation.UPLOAD
    assert loaded_invoice.document is loaded


# ---------------------------------------------------------------------- Decimal money


def test_money_round_trips_exactly_as_decimal(db_session: Session) -> None:
    invoice = make_invoice(
        make_document(),
        subtotal=Decimal("0.10") + Decimal("0.20"),
        total=Decimal("9999999999999999.99"),  # original 16-digit integer capacity is preserved
    )
    db_session.add(invoice)
    db_session.flush()
    db_session.expire(invoice)

    assert invoice.subtotal == Decimal("0.30")  # a float would give 0.30000000000000004
    assert isinstance(invoice.subtotal, Decimal)
    assert invoice.total == Decimal("9999999999999999.99")


def test_quantity_and_unit_price_keep_four_decimals(db_session: Session) -> None:
    line = InvoiceLineItem(
        invoice=make_invoice(make_document()),
        line_number=1,
        description="Copper wire (kg)",
        quantity=Decimal("0.3333"),
        unit_price=Decimal("12.3456"),
    )
    db_session.add(line)
    db_session.flush()
    db_session.expire(line)

    assert line.quantity == Decimal("0.3333")
    assert line.unit_price == Decimal("12.3456")


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("10.005", "10.005"),
        ("10.1234", "10.1234"),
        ("10.12345", "10.1235"),
    ],
)
def test_money_preserves_four_decimals(db_session: Session, amount: str, expected: str) -> None:
    invoice = make_invoice(make_document(), total=Decimal(amount))
    db_session.add(invoice)
    db_session.flush()
    db_session.expire(invoice)

    assert invoice.total == Decimal(expected)


def test_money_overflow_is_rejected(db_session: Session) -> None:
    db_session.add(make_invoice(make_document(), total=Decimal("1E16")))
    with pytest.raises(DataError, match="numeric field overflow"):
        db_session.flush()
    db_session.rollback()


# ------------------------------------------------------------------ constraints


def test_duplicate_file_hash_is_rejected(db_session: Session) -> None:
    db_session.add(make_document(file_hash="b" * 64))
    db_session.flush()
    db_session.add(make_document(file_hash="b" * 64))

    expect_integrity_error(db_session, "uq_documents_file_hash")


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"file_hash": "NOT-A-HASH".ljust(64, "x")}, "ck_documents_file_hash_sha256_hex"),
        ({"file_hash": "A" * 64}, "ck_documents_file_hash_sha256_hex"),  # must be lowercase
        ({"file_size": 0}, "ck_documents_file_size_positive"),
    ],
)
def test_document_check_constraints(
    db_session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    db_session.add(make_document(**overrides))
    expect_integrity_error(db_session, constraint)


def test_invalid_enum_value_is_rejected_by_the_database(db_session: Session) -> None:
    document = make_document()
    db_session.add(document)
    db_session.flush()

    raw_insert_fails(
        db_session,
        "UPDATE documents SET processing_status = 'archived' WHERE id = :id",
        {"id": document.id},
        "ck_documents_processing_status",
    )


def test_invalid_enum_value_is_rejected_by_the_orm(db_session: Session) -> None:
    db_session.add(make_document(file_type="docx"))
    with pytest.raises(Exception, match="docx"):
        db_session.flush()
    db_session.rollback()


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"currency": "usd"}, "ck_invoices_currency_iso4217"),
        ({"currency": "US1"}, "ck_invoices_currency_iso4217"),
        ({"confidence_score": Decimal("1.0001")}, "ck_invoices_confidence_score_range"),
        ({"confidence_score": Decimal("-0.1")}, "ck_invoices_confidence_score_range"),
    ],
)
def test_invoice_check_constraints(
    db_session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    db_session.add(make_invoice(make_document(), **overrides))
    expect_integrity_error(db_session, constraint)


def test_invoice_fields_may_be_missing_after_extraction(db_session: Session) -> None:
    invoice = Invoice(document=make_document())
    db_session.add(invoice)
    db_session.flush()
    db_session.refresh(invoice)

    assert invoice.total is None
    assert invoice.review_required is False


def test_invoice_number_is_unique_per_document_but_nulls_are_allowed(
    db_session: Session,
) -> None:
    document = make_document()
    db_session.add_all(
        [
            make_invoice(document, invoice_number=None),
            make_invoice(document, invoice_number=None),
            make_invoice(make_document(), invoice_number="INV-001"),  # other document: fine
            make_invoice(document, invoice_number="INV-001"),
        ]
    )
    db_session.flush()

    db_session.add(make_invoice(document, invoice_number="INV-001"))
    expect_integrity_error(db_session, "uq_invoices_document_id_invoice_number")


def test_same_page_can_have_native_and_ocr_text_but_not_twice(db_session: Session) -> None:
    document = make_document()
    db_session.add_all(
        [
            ExtractedText(
                document=document,
                page_number=1,
                extracted_content="x",
                extraction_method=ExtractionMethod.NATIVE_TEXT,
            ),
            ExtractedText(
                document=document,
                page_number=1,
                extracted_content="x",
                extraction_method=ExtractionMethod.OCR,
                ocr_confidence=Decimal("87.5"),
            ),
        ]
    )
    db_session.flush()

    db_session.add(
        ExtractedText(
            document=document,
            page_number=1,
            extracted_content="again",
            extraction_method=ExtractionMethod.OCR,
        )
    )
    expect_integrity_error(db_session, "uq_extracted_texts_document_id_page_number")


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"page_number": 0}, "ck_extracted_texts_page_number_positive"),
        ({"ocr_confidence": Decimal("100.01")}, "ck_extracted_texts_ocr_confidence_range"),
    ],
)
def test_extracted_text_check_constraints(
    db_session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    values: dict[str, Any] = {
        "document": make_document(),
        "page_number": 1,
        "extracted_content": "x",
        "extraction_method": ExtractionMethod.OCR,
    }
    values.update(overrides)
    db_session.add(ExtractedText(**values))
    expect_integrity_error(db_session, constraint)


def test_line_numbers_are_unique_per_invoice(db_session: Session) -> None:
    invoice = make_invoice(make_document())
    db_session.add(InvoiceLineItem(invoice=invoice, line_number=1, description="a"))
    db_session.flush()
    db_session.add(InvoiceLineItem(invoice=invoice, line_number=1, description="b"))

    expect_integrity_error(db_session, "uq_invoice_line_items_invoice_id_line_number")


def test_resolved_flag_and_timestamp_must_agree(db_session: Session) -> None:
    invoice = make_invoice(make_document())

    def error(**overrides: Any) -> InvoiceValidationError:
        values: dict[str, Any] = {
            "invoice": invoice,
            "field_name": "total",
            "error_type": "TOTAL_MISMATCH",
            "message": "subtotal + tax != total",
            "severity": Severity.ERROR,
        }
        values.update(overrides)
        return InvoiceValidationError(**values)

    db_session.add(error())  # open
    db_session.add(error(resolved=True, resolved_at=func.now()))  # resolved
    db_session.flush()

    db_session.add(error(resolved=True))  # resolved without a timestamp
    expect_integrity_error(db_session, "ck_validation_errors_resolved_matches_resolved_at")


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        (
            {"status": OperationStatus.FAILED, "completed_at": func.now()},
            "ck_processing_history_failed_has_error_message",
        ),
        (
            {"status": OperationStatus.SUCCEEDED},
            "ck_processing_history_completed_at_matches_status",
        ),
        (
            {"status": OperationStatus.STARTED, "completed_at": func.now()},
            "ck_processing_history_completed_at_matches_status",
        ),
    ],
)
def test_processing_history_state_rules(
    db_session: Session, values: dict[str, Any], constraint: str
) -> None:
    db_session.add(
        ProcessingHistory(document=make_document(), operation=ProcessingOperation.OCR, **values)
    )
    expect_integrity_error(db_session, constraint)


def test_processing_history_valid_lifecycle(db_session: Session) -> None:
    step = ProcessingHistory(document=make_document(), operation=ProcessingOperation.OCR)
    db_session.add(step)
    db_session.flush()
    assert step.status is OperationStatus.STARTED

    step.status = OperationStatus.FAILED
    step.completed_at = func.now()
    step.error_message = "Tesseract exited with code 1"
    db_session.flush()
    db_session.refresh(step)

    assert step.completed_at is not None and step.completed_at >= step.started_at


# ---------------------------------------------------------------------- cascades


def _child_counts(session: Session) -> dict[str, int]:
    tables = [
        "extracted_texts",
        "invoices",
        "invoice_line_items",
        "validation_errors",
        "processing_history",
    ]
    return {t: session.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}  # noqa: S608


def _document_with_everything() -> Document:
    document = make_document()
    document.extracted_texts = [
        ExtractedText(
            page_number=1, extracted_content="x", extraction_method=ExtractionMethod.NATIVE_TEXT
        )
    ]
    invoice = make_invoice(document)
    line = InvoiceLineItem(line_number=1, description="Item")
    invoice.line_items = [line]
    invoice.validation_errors = [
        InvoiceValidationError(
            field_name="line_total",
            error_type="MISSING",
            message="m",
            severity=Severity.WARNING,
            line_item=line,
        )
    ]
    document.processing_history = [ProcessingHistory(operation=ProcessingOperation.UPLOAD)]
    return document


@pytest.fixture
def populated(db_session: Session) -> Iterator[Document]:
    document = _document_with_everything()
    db_session.add(document)
    db_session.flush()
    assert all(count == 1 for count in _child_counts(db_session).values())
    yield document


def test_deleting_document_via_orm_removes_all_derived_rows(
    db_session: Session, populated: Document
) -> None:
    db_session.delete(populated)
    db_session.flush()

    assert all(count == 0 for count in _child_counts(db_session).values())


def test_deleting_document_with_plain_sql_also_cascades(
    db_session: Session, populated: Document
) -> None:
    db_session.execute(text("DELETE FROM documents WHERE id = :id"), {"id": populated.id})

    assert all(count == 0 for count in _child_counts(db_session).values())


def test_removing_line_item_from_invoice_deletes_it_and_its_errors(
    db_session: Session, populated: Document
) -> None:
    invoice = populated.invoices[0]
    invoice.line_items.remove(invoice.line_items[0])  # delete-orphan
    db_session.flush()

    counts = _child_counts(db_session)
    assert counts["invoice_line_items"] == 0
    assert counts["validation_errors"] == 0  # line-level error went with its line
    assert counts["invoices"] == 1  # parent untouched


def test_deleting_invoice_keeps_document_and_pages(
    db_session: Session, populated: Document
) -> None:
    db_session.delete(populated.invoices[0])
    db_session.flush()

    counts = _child_counts(db_session)
    assert counts["invoices"] == counts["invoice_line_items"] == counts["validation_errors"] == 0
    assert counts["extracted_texts"] == 1
    assert counts["processing_history"] == 1


# ------------------------------------------------------------------ timestamps


def test_updated_at_changes_on_update(database: Database) -> None:
    """Uses real commits: now() is fixed within one transaction."""
    with database.session_scope() as session:
        document = make_document()
        session.add(document)
    try:
        with database.session_scope() as session:
            loaded = session.get(Document, document.id)
            assert loaded is not None
            before = loaded.updated_at
            loaded.processing_status = ProcessingStatus.QUEUED
        with database.session_scope() as session:
            reloaded = session.get(Document, document.id)
            assert reloaded is not None
            assert reloaded.updated_at > before
            assert reloaded.uploaded_at == document.uploaded_at or reloaded.uploaded_at <= before
    finally:
        with database.session_scope() as session:
            session.execute(text("DELETE FROM documents WHERE id = :id"), {"id": document.id})


# --------------------------------------------------------------- search support


def test_full_text_search_vector_is_generated_and_stemmed(db_session: Session) -> None:
    document = make_document()
    db_session.add(
        ExtractedText(
            document=document,
            page_number=1,
            extracted_content="Payment terms: all invoices are due within 30 days.",
            extraction_method=ExtractionMethod.NATIVE_TEXT,
        )
    )
    db_session.flush()

    hits = db_session.scalars(
        select(ExtractedText.document_id).where(
            ExtractedText.search_vector.bool_op("@@")(
                func.websearch_to_tsquery("english", "invoice due")
            )
        )
    ).all()

    assert hits == [document.id]  # "invoice" matched "invoices"


def test_supplier_name_supports_fuzzy_matching(db_session: Session) -> None:
    db_session.add(make_invoice(make_document(), supplier_name="ACME Supplies Limited"))
    db_session.flush()

    similarity = db_session.execute(
        select(func.similarity(Invoice.supplier_name, "Acme Supplies Ltd"))
    ).scalar_one()

    assert similarity > 0.5


def test_expected_indexes_exist(database: Database) -> None:
    inspector = inspect(database.engine)
    names = {
        ix["name"]
        for table in (
            "documents",
            "extracted_texts",
            "invoices",
            "validation_errors",
            "processing_history",
        )
        for ix in inspector.get_indexes(table)
    }

    assert {
        "ix_documents_processing_status_uploaded_at",
        "ix_extracted_texts_search_vector",
        "ix_invoices_supplier_name_trgm",
        "ix_invoices_review_required",
        "ix_validation_errors_open_by_severity",
        "ix_processing_history_document_id_started_at",
    } <= names
