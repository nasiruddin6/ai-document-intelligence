"""Aggregates all version-1 routers under the API prefix."""

from fastapi import APIRouter

from app.api.v1.endpoints import comparisons, documents, invoices, jobs, search

api_router = APIRouter()
api_router.include_router(documents.router)
api_router.include_router(comparisons.router)
api_router.include_router(jobs.router)
api_router.include_router(search.router)
api_router.include_router(invoices.router)
