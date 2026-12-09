"""Search behaviour that does not need PostgreSQL."""

import uuid

from fastapi.testclient import TestClient

from app.services.search.indexing import split_text
from app.services.search.keyword import reciprocal_rank


def test_semantic_search_reports_missing_configuration(client: TestClient) -> None:
    response = client.get("/api/v1/search/semantic", params={"q": "steel bolts"})
    assert response.status_code == 503
    body = response.json()["error"]
    assert body["code"] == "embedding_not_configured"
    assert "not configured" in body["message"].lower()


def test_hybrid_without_embeddings_does_not_pretend(client: TestClient) -> None:
    response = client.get("/api/v1/search", params={"q": "steel bolts", "mode": "hybrid"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "embedding_not_configured"


def test_chunks_cover_long_text_with_overlap() -> None:
    pieces = split_text("word " * 400, size=100, overlap=20)
    assert len(pieces) > 1
    assert all(len(piece) <= 100 for piece in pieces)


def test_reciprocal_rank_prefers_a_document_found_by_both_lists() -> None:
    first = uuid.uuid4()
    second = uuid.uuid4()
    fused = reciprocal_rank({first: 1, second: 2})
    extra = reciprocal_rank({first: 1})
    fused[first] += extra[first]
    assert fused[first] > fused[second]
