"""Read and correct invoices that extraction already stored."""

import uuid

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.v1.endpoints.documents import SessionDep, SettingsDep
from app.core.exceptions import NotFoundError
from app.models import Invoice
from app.schemas.review import InvoiceRead, InvoiceUpdate
from app.services.validation.service import FinancialValidationService

router = APIRouter(prefix="/documents/{document_id}/invoices", tags=["invoices"])


def _invoices(session: Session, document_id: uuid.UUID) -> list[Invoice]:
    return list(
        session.scalars(
            select(Invoice)
            .where(Invoice.document_id == document_id)
            .options(
                selectinload(Invoice.line_items),
                selectinload(Invoice.validation_errors),
            )
            .order_by(Invoice.created_at)
        )
    )


def _one(session: Session, document_id: uuid.UUID, invoice_id: uuid.UUID) -> Invoice:
    for invoice in _invoices(session, document_id):
        if invoice.id == invoice_id:
            return invoice
    raise NotFoundError(f"Invoice {invoice_id} was not found on this document.")


@router.get("", response_model=list[InvoiceRead])
def list_invoices(document_id: uuid.UUID, session: SessionDep) -> list[Invoice]:
    return _invoices(session, document_id)


@router.patch("/{invoice_id}", response_model=InvoiceRead)
def correct_invoice(
    document_id: uuid.UUID,
    invoice_id: uuid.UUID,
    body: InvoiceUpdate,
    session: SessionDep,
    settings: SettingsDep,
) -> Invoice:
    invoice = _one(session, document_id, invoice_id)
    data = body.model_dump(exclude_unset=True)
    lines = body.line_items if "line_items" in body.model_fields_set else None
    data.pop("line_items", None)
    if "currency" in data and data["currency"]:
        data["currency"] = data["currency"].upper()
    for field, value in data.items():
        setattr(invoice, field, value)
    if lines is not None:
        owned = {item.id: item for item in invoice.line_items}
        for line in lines:
            payload = line.model_dump(exclude_unset=True)
            item = owned.get(payload["id"])
            if item is None:
                raise NotFoundError("A line item does not belong to this invoice.")
            for field in ("description", "quantity", "unit_price", "tax", "line_total"):
                if field in payload:
                    setattr(item, field, payload[field])
    session.commit()
    FinancialValidationService(session, settings).validate(invoice_id)
    session.expire_all()
    return _one(session, document_id, invoice_id)
