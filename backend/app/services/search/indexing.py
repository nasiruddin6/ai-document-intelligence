"""Split extracted text into chunks and store embeddings. Files stay out of the request."""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.chunk import STORED_EMBEDDING_DIMENSIONS, DocumentChunk
from app.models.extracted_text import ExtractedText
from app.services.search.embeddings import Embedder

CHUNK_CHARS = 1200
CHUNK_OVERLAP = 150


def split_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    body = " ".join(text.split())
    if not body:
        return []
    if len(body) <= size:
        return [body]
    pieces: list[str] = []
    start = 0
    while start < len(body):
        pieces.append(body[start : start + size])
        if start + size >= len(body):
            break
        start += size - overlap
    return pieces


def index_document(session: Session, document_id: uuid.UUID, embedder: Embedder) -> int:
    """Replace this document's chunks. Returns how many vectors were stored."""
    pages = session.scalars(
        select(ExtractedText)
        .where(ExtractedText.document_id == document_id)
        .order_by(ExtractedText.page_number, ExtractedText.extraction_method)
    ).all()
    pieces: list[tuple[int, int, str]] = []
    next_index: dict[int, int] = {}
    for page in pages:
        index = next_index.get(page.page_number, 0)
        for piece in split_text(page.extracted_content):
            pieces.append((page.page_number, index, piece))
            index += 1
        next_index[page.page_number] = index
    session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
    if not pieces:
        session.flush()
        return 0
    vectors = embedder.embed([piece for _, _, piece in pieces])
    if len(vectors) != len(pieces):
        raise ValueError("Embedder returned a different number of vectors than chunks.")
    for (page_number, index, content), vector in zip(pieces, vectors, strict=True):
        if len(vector) != STORED_EMBEDDING_DIMENSIONS:
            raise ValueError("Embedder returned a vector with the wrong dimension.")
        session.add(
            DocumentChunk(
                document_id=document_id,
                page_number=page_number,
                chunk_index=index,
                content=content,
                token_count=len(content.split()),
                embedding=vector,
                embedding_model=embedder.model_name,
            )
        )
    session.flush()
    return len(pieces)
