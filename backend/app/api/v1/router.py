"""Aggregates all version-1 routers under the API prefix."""

from fastapi import APIRouter

from app.api.v1.endpoints import documents

api_router = APIRouter()
api_router.include_router(documents.router)
