"""Keyword, semantic and hybrid document search."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

from app.api.v1.endpoints.documents import SessionDep, SettingsDep
from app.models.enums import FileType, ProcessingStatus
from app.schemas.search import SearchHitRead, SearchPage
from app.services.search.embeddings import (
    CompatibleEmbedder,
    Embedder,
    configuration_error,
    embeddings_configured,
)
from app.services.search.keyword import page_count, reciprocal_rank, search_keyword
from app.services.search.query import SearchFilters
from app.services.search.semantic import ranked_ids, search_semantic

router = APIRouter(prefix="/search", tags=["search"])


def _filters(
    file_type: FileType | None,
    processing_status: ProcessingStatus | None,
    invoice_number: str | None,
    supplier_name: str | None,
    customer_name: str | None,
    invoice_date_from: date | None,
    invoice_date_to: date | None,
    currency: str | None,
    total_min: Decimal | None,
    total_max: Decimal | None,
) -> SearchFilters:
    return SearchFilters(
        file_type=file_type,
        processing_status=processing_status,
        invoice_number=invoice_number,
        supplier_name=supplier_name,
        customer_name=customer_name,
        invoice_date_from=invoice_date_from,
        invoice_date_to=invoice_date_to,
        currency=currency,
        total_min=total_min,
        total_max=total_max,
    )


def _embedder(request: Request, settings: SettingsDep) -> Embedder:
    custom = getattr(request.app.state, "embedder", None)
    if custom is not None and hasattr(custom, "embed") and hasattr(custom, "model_name"):
        if settings.embedding_dimensions != 1024:
            raise configuration_error(settings)
        return custom
    if not embeddings_configured(settings):
        raise configuration_error(settings)
    return CompatibleEmbedder(settings)


def _page(
    hits: list, total: int, page: int, page_size: int, mode: str, semantic: bool
) -> SearchPage:
    return SearchPage(
        items=[SearchHitRead.model_validate(hit, from_attributes=True) for hit in hits],
        total=total,
        page=page,
        page_size=page_size,
        pages=page_count(total, page_size),
        mode=mode,
        semantic_available=semantic,
    )


@router.get("", response_model=SearchPage, summary="Keyword or hybrid document search")
def search_documents(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    q: Annotated[str | None, Query(max_length=500)] = None,
    file_type: Annotated[FileType | None, Query()] = None,
    processing_status: Annotated[ProcessingStatus | None, Query()] = None,
    invoice_number: Annotated[str | None, Query(max_length=100)] = None,
    supplier_name: Annotated[str | None, Query(max_length=255)] = None,
    customer_name: Annotated[str | None, Query(max_length=255)] = None,
    invoice_date_from: Annotated[date | None, Query()] = None,
    invoice_date_to: Annotated[date | None, Query()] = None,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
    total_min: Annotated[Decimal | None, Query()] = None,
    total_max: Annotated[Decimal | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[
        Literal["relevance", "uploaded_at", "invoice_date", "total", "filename"], Query()
    ] = "relevance",
    direction: Annotated[Literal["asc", "desc"], Query()] = "desc",
    mode: Annotated[Literal["keyword", "hybrid"], Query()] = "keyword",
) -> SearchPage:
    filters = _filters(
        file_type,
        processing_status,
        invoice_number,
        supplier_name,
        customer_name,
        invoice_date_from,
        invoice_date_to,
        currency,
        total_min,
        total_max,
    )
    query_text = q.strip() if q and q.strip() else None
    if mode == "keyword" or not query_text:
        hits, total = search_keyword(
            session,
            query_text=query_text,
            filters=filters,
            page=page,
            page_size=page_size,
            sort=sort if query_text or sort != "relevance" else "uploaded_at",
            direction=direction,
        )
        return _page(hits, total, page, page_size, "keyword", False)

    embedder = _embedder(request, settings)
    keyword_hits, _total = search_keyword(
        session,
        query_text=query_text,
        filters=filters,
        page=1,
        page_size=settings.search_candidate_limit,
        sort="relevance",
        direction="desc",
    )
    semantic_hits = search_semantic(
        session,
        embedder=embedder,
        query_text=query_text,
        filters=filters,
        limit=settings.search_candidate_limit,
    )
    by_id = {hit.document_id: hit for hit in keyword_hits}
    for hit in semantic_hits:
        by_id.setdefault(hit.document_id, hit)
    fused = reciprocal_rank(ranked_ids(keyword_hits))
    for doc_id, extra in reciprocal_rank(ranked_ids(semantic_hits)).items():
        fused[doc_id] = fused.get(doc_id, 0.0) + extra
    ordered = sorted(fused, key=lambda doc_id: (-fused[doc_id], str(doc_id)))
    start = (page - 1) * page_size
    chosen = []
    for doc_id in ordered[start : start + page_size]:
        hit = by_id[doc_id]
        chosen.append(
            SearchHitRead.model_validate(hit, from_attributes=True).model_copy(
                update={"score": round(fused[doc_id], 6)}
            )
        )
    return SearchPage(
        items=chosen,
        total=len(ordered),
        page=page,
        page_size=page_size,
        pages=page_count(len(ordered), page_size),
        mode="hybrid",
        semantic_available=True,
    )


@router.get(
    "/semantic",
    response_model=SearchPage,
    summary="Semantic search using stored embeddings",
)
def search_semantic_documents(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    file_type: Annotated[FileType | None, Query()] = None,
    processing_status: Annotated[ProcessingStatus | None, Query()] = None,
    invoice_number: Annotated[str | None, Query(max_length=100)] = None,
    supplier_name: Annotated[str | None, Query(max_length=255)] = None,
    customer_name: Annotated[str | None, Query(max_length=255)] = None,
    invoice_date_from: Annotated[date | None, Query()] = None,
    invoice_date_to: Annotated[date | None, Query()] = None,
    currency: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
    total_min: Annotated[Decimal | None, Query()] = None,
    total_max: Annotated[Decimal | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SearchPage:
    embedder = _embedder(request, settings)
    filters = _filters(
        file_type,
        processing_status,
        invoice_number,
        supplier_name,
        customer_name,
        invoice_date_from,
        invoice_date_to,
        currency,
        total_min,
        total_max,
    )
    window = page * page_size
    hits = search_semantic(
        session,
        embedder=embedder,
        query_text=q.strip(),
        filters=filters,
        limit=window,
    )
    page_hits = hits[(page - 1) * page_size : window]
    reported = len(hits) if len(hits) < window else window
    return _page(page_hits, reported, page, page_size, "semantic", True)
