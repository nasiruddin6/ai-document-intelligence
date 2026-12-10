"""Schema rules checked on the model metadata (no database needed).

These guard conventions for every current *and future* model.
"""

from enum import StrEnum

import pytest
from sqlalchemy import DateTime, Enum, Float, ForeignKeyConstraint, Numeric, Table, UniqueConstraint
from sqlalchemy.orm import RelationshipProperty, configure_mappers

import app.models as models
from app.db.base import Base

TABLES = Base.metadata.tables


def _all_columns() -> list[tuple[Table, str]]:
    return [(table, column.name) for table in TABLES.values() for column in table.columns]


def test_all_expected_tables_are_registered() -> None:
    assert set(TABLES) == {
        "documents",
        "document_chunks",
        "comparisons",
        "background_jobs",
        "extracted_texts",
        "invoices",
        "invoice_line_items",
        "validation_errors",
        "processing_history",
        "spreadsheet_rows",
    }


def test_mappers_configure_without_errors() -> None:
    configure_mappers()


@pytest.mark.parametrize(
    "fk",
    [fk for t in TABLES.values() for fk in t.constraints if isinstance(fk, ForeignKeyConstraint)],
    ids=lambda fk: f"{fk.table.name}.{fk.column_keys[0]}",
)
def test_every_foreign_key_cascades_on_delete(fk: ForeignKeyConstraint) -> None:
    assert fk.ondelete == "CASCADE"


@pytest.mark.parametrize(
    "fk",
    [fk for t in TABLES.values() for fk in t.constraints if isinstance(fk, ForeignKeyConstraint)],
    ids=lambda fk: f"{fk.table.name}.{fk.column_keys[0]}",
)
def test_every_foreign_key_column_is_indexed(fk: ForeignKeyConstraint) -> None:
    """PostgreSQL does not index FK columns automatically; unindexed FKs make
    cascading deletes and joins scan the whole child table."""
    fk_cols = [c.name for c in fk.columns]
    table = fk.table
    leading_column_sets = [[c.name for c in ix.columns] for ix in table.indexes] + [
        [c.name for c in uc.columns] for uc in table.constraints if isinstance(uc, UniqueConstraint)
    ]
    assert any(cols[: len(fk_cols)] == fk_cols for cols in leading_column_sets), (
        f"{table.name}.{fk_cols} has no index starting with it"
    )


def test_no_float_columns_anywhere() -> None:
    floats = [f"{t.name}.{c}" for t, c in _all_columns() if isinstance(t.c[c].type, Float)]
    assert floats == [], "use Numeric for anything numeric that must be exact"


@pytest.mark.parametrize(
    ("table", "column", "precision", "scale"),
    [
        ("invoices", "subtotal", 20, 4),
        ("invoices", "tax", 20, 4),
        ("invoices", "total", 20, 4),
        ("invoice_line_items", "tax", 20, 4),
        ("invoice_line_items", "line_total", 20, 4),
        ("invoice_line_items", "quantity", 18, 4),
        ("invoice_line_items", "unit_price", 18, 4),
    ],
)
def test_financial_columns_are_exact_decimals(
    table: str, column: str, precision: int, scale: int
) -> None:
    col_type = TABLES[table].c[column].type
    assert isinstance(col_type, Numeric) and not isinstance(col_type, Float)
    assert col_type.asdecimal is True
    assert (col_type.precision, col_type.scale) == (precision, scale)


def test_all_timestamps_are_timezone_aware() -> None:
    naive = []
    for table, name in _all_columns():
        col_type = table.c[name].type
        if isinstance(col_type, DateTime) and not col_type.timezone:
            naive.append(f"{table.name}.{name}")
    assert naive == []


def test_enum_columns_are_varchar_with_check_constraint() -> None:
    enum_columns = [(t, c) for t, c in _all_columns() if isinstance(t.c[c].type, Enum)]
    assert len(enum_columns) == 10  # includes background job kind and status
    for table, name in enum_columns:
        enum_type = table.c[name].type
        assert isinstance(enum_type, Enum)
        assert enum_type.native_enum is False, f"{table.name}.{name}"
        assert enum_type.create_constraint is True, f"{table.name}.{name}"
        assert enum_type.enum_class is not None and issubclass(enum_type.enum_class, StrEnum)
        # The stored strings are the enum *values* (lower-case), not member names.
        assert enum_type.enums == [m.value for m in enum_type.enum_class]


@pytest.mark.parametrize(
    ("model", "relationship_name"),
    [
        (models.Document, "extracted_texts"),
        (models.Document, "invoices"),
        (models.Document, "processing_history"),
        (models.Invoice, "line_items"),
        (models.Invoice, "validation_errors"),
    ],
)
def test_parent_relationships_cascade_and_defer_to_database(
    model: type[Base], relationship_name: str
) -> None:
    rel = getattr(model, relationship_name).property
    assert isinstance(rel, RelationshipProperty)
    assert rel.cascade.delete and rel.cascade.delete_orphan
    assert rel.passive_deletes is True


def test_orm_never_nulls_out_a_cascading_foreign_key() -> None:
    """Every one-to-many relationship over an ON DELETE CASCADE foreign key must
    also cascade deletes in the ORM. Otherwise, deleting a parent whose children
    are loaded makes the ORM set the children's FK to NULL instead of deleting
    them (or fail on NOT NULL columns)."""
    configure_mappers()
    offenders = []
    for mapper in Base.registry.mappers:
        for rel in mapper.relationships:
            if rel.direction.name != "ONETOMANY":
                continue
            fks = {fk for col in rel.remote_side for fk in col.foreign_keys}
            if any(fk.ondelete == "CASCADE" for fk in fks) and not rel.cascade.delete:
                offenders.append(f"{mapper.class_.__name__}.{rel.key}")
    assert offenders == []


def test_every_table_has_uuid_primary_key() -> None:
    for table in TABLES.values():
        pk = list(table.primary_key.columns)
        assert [c.name for c in pk] == ["id"], table.name
        assert pk[0].type.python_type.__name__ == "UUID", table.name
