"""Declarative base, shared column types and mixins for all ORM models.

A fixed naming convention gives every index and constraint a predictable name,
so Alembic can generate migrations that drop or alter them reliably.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from sqlalchemy import DateTime, Enum, MetaData, Numeric, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# --- Reusable column types ------------------------------------------------------
# Money: 16 integer digits + 2 decimals. Quantities/unit prices: 4 decimals
# (e.g. 0.3333 kg at 12.3456/kg). All map to decimal.Decimal, never float.
Money = Annotated[Decimal, mapped_column(Numeric(18, 2))]
Quantity = Annotated[Decimal, mapped_column(Numeric(18, 4))]
UnitPrice = Annotated[Decimal, mapped_column(Numeric(18, 4))]


class Base(DeclarativeBase):
    """Base class for all ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def str_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    """Store a ``StrEnum`` as VARCHAR + CHECK constraint (not a native ENUM).

    Adding a value later only means replacing a CHECK constraint, instead of
    ``ALTER TYPE``, which is harder to roll back. Values (not member names)
    are stored, e.g. ``"completed"``.
    """
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        length=max(len(member.value) for member in enum_cls),
        values_callable=lambda members: [member.value for member in members],
    )


# --- Mixins -----------------------------------------------------------------------
class UUIDPrimaryKeyMixin:
    """UUID primary key, generated in Python and, as a fallback, by PostgreSQL."""

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
        sort_order=-100,  # first column in CREATE TABLE
    )


class CreatedAtMixin:
    """Database-managed ``created_at`` (UTC) for append-only rows."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, sort_order=100
    )


class TimestampMixin(CreatedAtMixin):
    """``created_at`` plus ``updated_at``, refreshed on every ORM update."""

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
        sort_order=101,
    )
