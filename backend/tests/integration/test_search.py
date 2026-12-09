"""Keyword and pgvector search against the test database."""

import hashlib
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.main import create_app
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    FileType,
    Invoice,
    ProcessingStatus,
)
from app.models.enums import PageKind
from app.services.search.indexing import index_document


class AxisEmbedder:
    """Puts 'steel' on axis 0 and 'lumber' on axis 1. No network."""

    model_name = "test-embedder"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * 1024
            lowered = text.lower()
            vector[0] = 1.0 if "steel" in lowered else 0.0
            vector[1] = 1.0 if "lumber" in lowered else 0.0
            if vector[0] == 0 and vector[1] == 0:
                vector[2] = 1.0
            vectors.append(vector)
        return vectors


def _document(name: str, status: ProcessingStatus, file_type: FileType = FileType.PDF) -> Document:
    token = uuid.uuid4().hex
    return Document(
        original_filename=name,
        stored_filename=f"{token}.pdf",
        file_type=file_type,
        mime_type="application/pdf",
        file_size=1000,
        file_hash=hashlib.sha256(token.encode()).hexdigest(),
        processing_status=status,
    )


def _seed(session: Session) -> tuple[Document, Document]:
    steel = _document("steel-invoice.pdf", ProcessingStatus.COMPLETED)
    lumber = _document("lumber.csv", ProcessingStatus.EXTRACTED, FileType.CSV)
    session.add_all([steel, lumber])
    session.flush()
    session.add_all(
        [
            ExtractedText(
                document_id=steel.id,
                page_number=1,
                extracted_content="Invoice for galvanized steel bolts delivered to the yard.",
                extraction_method=ExtractionMethod.NATIVE_TEXT,
                page_kind=PageKind.TEXT,
            ),
            ExtractedText(
                document_id=lumber.id,
                page_number=1,
                extracted_content="Packing list for pine lumber planks.",
                extraction_method=ExtractionMethod.SPREADSHEET,
                page_kind=PageKind.TEXT,
            ),
            Invoice(
                document_id=steel.id,
                invoice_number="INV-STEEL-9",
                invoice_date=date(2026, 3, 2),
                supplier_name="Northwind Steel",
                customer_name="Harbor Works",
                total=Decimal("1500.00"),
                currency="USD",
            ),
            Invoice(
                document_id=lumber.id,
                invoice_number="INV-WOOD-2",
                invoice_date=date(2026, 6, 1),
                supplier_name="Pine Yard",
                customer_name="Harbor Works",
                total=Decimal("80.00"),
                currency="EUR",
            ),
        ]
    )
    session.commit()
    return steel, lumber


@pytest.fixture
def seeded(session: Session) -> tuple[Document, Document]:
    return _seed(session)


def test_keyword_filters_invoice_fields_and_text(
    db_client: TestClient, seeded: tuple[Document, Document]
) -> None:
    steel, _lumber = seeded
    by_number = db_client.get("/api/v1/search", params={"invoice_number": "INV-STEEL"})
    assert by_number.status_code == 200
    body = by_number.json()
    assert body["mode"] == "keyword"
    assert body["semantic_available"] is False
    assert [item["document_id"] for item in body["items"]] == [str(steel.id)]

    by_supplier = db_client.get("/api/v1/search", params={"supplier_name": "Pine Yard"})
    assert by_supplier.json()["items"][0]["supplier_name"] == "Pine Yard"

    by_customer = db_client.get(
        "/api/v1/search", params={"customer_name": "Harbor", "sort": "total"}
    )
    assert by_customer.json()["total"] == 2
    assert by_customer.json()["items"][0]["total"] == "1500.0000"

    by_text = db_client.get("/api/v1/search", params={"q": "galvanized bolts"})
    assert by_text.json()["items"][0]["document_id"] == str(steel.id)
    assert by_text.json()["items"][0]["score"] is not None

    filtered = db_client.get(
        "/api/v1/search",
        params={
            "file_type": "csv",
            "processing_status": "extracted",
            "currency": "EUR",
            "total_min": "10",
            "total_max": "100",
            "invoice_date_from": "2026-05-01",
            "invoice_date_to": "2026-07-01",
            "page": 1,
            "page_size": 1,
            "sort": "filename",
            "direction": "asc",
        },
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["file_type"] == "csv"


def test_semantic_similarity_and_hybrid(
    integration_settings: Settings, session: Session, seeded: tuple[Document, Document]
) -> None:
    steel, lumber = seeded
    embedder = AxisEmbedder()
    assert index_document(session, steel.id, embedder) == 1
    assert index_document(session, lumber.id, embedder) == 1
    session.commit()
    app = create_app(integration_settings)
    app.state.embedder = embedder
    with TestClient(app) as client:
        semantic = client.get("/api/v1/search/semantic", params={"q": "order of steel bolts"})
        assert semantic.status_code == 200
        payload = semantic.json()
        assert payload["semantic_available"] is True
        assert payload["mode"] == "semantic"
        assert payload["items"][0]["document_id"] == str(steel.id)
        assert payload["items"][0]["score"] > payload["items"][1]["score"]

        hybrid = client.get("/api/v1/search", params={"q": "steel bolts", "mode": "hybrid"})
        assert hybrid.status_code == 200
        assert hybrid.json()["mode"] == "hybrid"
        assert hybrid.json()["semantic_available"] is True
        assert hybrid.json()["items"][0]["document_id"] == str(steel.id)
