"""Initial baseline: database extensions.

Business tables are added by later revisions. This baseline only enables
PostgreSQL extensions the schema relies on:

* ``pg_trgm`` - trigram indexes for fuzzy matching of vendor names and invoice
  numbers. It is a *trusted* extension, so the database owner can enable it
  without superuser rights.

``vector`` (pgvector) is intentionally not created here: it is enabled in the
semantic-search migration, once the extension is installed on the server.

Revision ID: 482723fcc0a1
Revises:
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "482723fcc0a1"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
