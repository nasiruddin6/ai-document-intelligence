"""ORM models.

Import every model module here so that ``Base.metadata`` knows about all
tables; Alembic's ``migrations/env.py`` imports this package for autogenerate.
Business models (documents, invoices, ...) are added in the next phase.
"""

from app.db.base import Base

__all__ = ["Base"]
