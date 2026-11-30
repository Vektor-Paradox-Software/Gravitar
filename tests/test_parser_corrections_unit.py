"""In-process unit tests for the benchmark-driven parser corrections.

The end-to-end behavior is pinned in
``tests/integration/full_pipeline/test_parser_corrections.py`` (which runs
the CLI in a subprocess). These tests exercise the same code paths in
process: keyword ``add_column``, notes for unreadable ``add_column`` calls,
raw-SQL table renames and enum label additions, the record of raw SQL that
could not be applied, and TypeDecorators read as their PostgreSQL type.
"""

from __future__ import annotations

import ast
import sys
import types as pytypes
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import TypeDecorator

from gravitar.analysis.indeterminate import mark_indeterminate
from gravitar.schema import DriftFinding, SourceLocation
from gravitar.schema.migrations import UncertainRawSql, build_migration_result
from gravitar.schema.parsers.alembic_parser import _collect_project_imports, parse_revision_file
from gravitar.schema.types import (
    ast_enum_name,
    normalize_ast_type,
    normalize_type,
    project_imports_scope,
)


def _revision(tmp_path: Path, name: str, parent: str | None, body: str, imports: str = "") -> Any:
    path = tmp_path / f"{name}.py"
    path.write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        f"{imports}"
        f'revision = "{name}"\ndown_revision = {parent!r}\n'
        f"def upgrade():\n{body}",
        encoding="utf-8",
    )
    return parse_revision_file(path)


def _schema(tmp_path: Path, *bodies: str) -> Any:
    revisions = []
    parent = None
    for index, body in enumerate(bodies, start=1):
        name = f"r{index}"
        revisions.append(_revision(tmp_path, name, parent, body))
        parent = name
    return build_migration_result(revisions)


_CREATE = '    op.create_table("art", sa.Column("id", sa.Integer(), primary_key=True))\n'


# --- add_column ---------------------------------------------------------------


def test_keyword_add_column_is_parsed(tmp_path: Path) -> None:
    rev = _revision(
        tmp_path,
        "r1",
        None,
        '    op.add_column(table_name="art", column=sa.Column("kind", sa.String(5)))\n'
        '    op.add_column("art", column=sa.Column("size", sa.Integer()))\n',
    )
    adds = [op for op in rev.operations if op.op == "add_column"]
    assert [(op.table, [c.name for c in op.columns]) for op in adds] == [
        ("art", ["kind"]),
        ("art", ["size"]),
    ]
    assert rev.notes == []
    assert all(op.unresolved == [] for op in adds)


def test_batch_keyword_add_column_is_parsed(tmp_path: Path) -> None:
    rev = _revision(
        tmp_path,
        "r1",
        None,
        '    with op.batch_alter_table("art") as b:\n'
        '        b.add_column(column=sa.Column("kind", sa.String()))\n',
    )
    (op,) = rev.operations
    assert (op.table, [c.name for c in op.columns]) == ("art", ["kind"])


@pytest.mark.parametrize(
    ("call", "reason"),
    [
        ('op.add_column(table_name="art", column=make())', "non_literal_column"),
        ('op.add_column("art", sa.Column(name_var, sa.String()))', "non_literal_column"),
        (
            'op.add_column(table_name=t(), column=sa.Column("kind", sa.String()))',
            "non_literal_table",
        ),
    ],
)
def test_unreadable_add_column_carries_a_note(tmp_path: Path, call: str, reason: str) -> None:
    rev = _revision(tmp_path, "r1", None, f"    {call}\n")
    (op,) = rev.operations
    assert [n["reason"] for n in op.unresolved] == [reason]
    result = build_migration_result([rev])
    assert [n["reason"] for n in result.notes] == [reason]


def test_unreadable_add_column_inside_an_unreadable_loop_has_only_the_loop_note(
    tmp_path: Path,
) -> None:
    rev = _revision(tmp_path, "r1", None, "    for c in cols():\n        op.add_column('art', c)\n")
    assert [n["reason"] for n in rev.notes] == ["loop_not_literal"]
    assert all(op.unresolved == [] for op in rev.operations)


# --- raw SQL --------------------------------------------------------------------


def test_raw_sql_rename_table_is_replayed(tmp_path: Path) -> None:
    result = _schema(
        tmp_path,
        _CREATE,
        '    op.execute("ALTER TABLE art RENAME TO artwork;")\n',
        '    op.add_column("artwork", sa.Column("kind", sa.String()))\n',
    )
    assert set(result.schema) == {"artwork"}
    assert set(result.schema["artwork"]["columns"]) == {"id", "kind"}
    assert result.findings == []
    assert result.uncertain_raw_sql == []


def test_raw_sql_rename_of_an_unknown_table_is_recorded_as_uncertain(tmp_path: Path) -> None:
    result = _schema(tmp_path, _CREATE, '    op.execute("ALTER TABLE ghost RENAME TO art2")\n')
    assert set(result.schema) == {"art"}
    (uncertain,) = result.uncertain_raw_sql
    assert uncertain.renamed_tables == {"ghost", "art2"}
    assert [n["reason"] for n in result.notes] == ["raw_sql_unresolved"]
    assert uncertain.note_id == result.notes[0]["id"]
    assert len(result.findings) == 1  # the existing warning stays


def test_raw_sql_rename_tracks_unresolved_additions(tmp_path: Path) -> None:
    result = _schema(
        tmp_path,
        _CREATE,
        '    op.add_column("art", make())\n',
        '    op.execute("ALTER TABLE art RENAME TO artwork")\n',
    )
    (addition,) = result.unresolved_additions
    assert addition.tables == {"artwork"}


def test_enum_add_value_updates_every_column_of_that_type(tmp_path: Path) -> None:
    result = _schema(
        tmp_path,
        '    op.create_table("a", sa.Column("s", sa.Enum("X", "Y", name="st")))\n'
        '    op.create_table("b", sa.Column("s", sa.Enum("X", "Y", name="st")),\n'
        '                    sa.Column("o", sa.Enum("X", "Y", name="other")))\n',
        "    op.execute(\"ALTER TYPE st ADD VALUE 'Z'\")\n",
    )
    assert result.schema["a"]["columns"]["s"]["type"] == "enum(X,Y,Z)"
    assert result.schema["b"]["columns"]["s"]["type"] == "enum(X,Y,Z)"
    assert result.schema["b"]["columns"]["o"]["type"] == "enum(X,Y)"
    assert result.findings == []


def test_enum_name_follows_add_column_and_alter_column(tmp_path: Path) -> None:
    result = _schema(
        tmp_path,
        _CREATE
        + '    op.add_column("art", sa.Column("s", sa.Enum("X", name="st")))\n'
        + '    op.add_column("art", sa.Column("t", sa.String()))\n',
        '    op.alter_column("art", "t", type_=sa.Enum("P", name="tt"))\n'
        '    op.alter_column("art", "s", type_=sa.String())\n',
        "    op.execute(\"ALTER TYPE tt ADD VALUE 'Q'\")\n",
    )
    columns = result.schema["art"]["columns"]
    assert columns["t"]["type"] == "enum(P,Q)"
    assert columns["s"].get("enum_name") is None


def test_unapplied_alter_type_records_the_columns_it_could_change(tmp_path: Path) -> None:
    result = _schema(
        tmp_path,
        '    op.create_table("a", sa.Column("s", sa.Enum("X", name="st")),\n'
        '                    sa.Column("o", sa.Enum("X", name="other")))\n',
        "    op.execute(\"ALTER TYPE st RENAME VALUE 'X' TO 'W'\")\n",
    )
    (uncertain,) = result.uncertain_raw_sql
    assert uncertain.enum_columns == {("a", "s")}
    assert "alters enum type st" in result.notes[0]["detail"]


def test_unrelated_unapplied_sql_records_nothing(tmp_path: Path) -> None:
    result = _schema(tmp_path, _CREATE, '    op.execute("CREATE EXTENSION pg_trgm")\n')
    assert result.uncertain_raw_sql == []
    assert result.notes == []


# --- indeterminate marking ------------------------------------------------------


def _finding(category: str, table: str | None, column: str | None, **kw: Any) -> DriftFinding:
    base: dict[str, Any] = {
        "category": category,
        "severity": "error",
        "table": table,
        "column": column,
        "model_value": None,
        "migration_value": None,
        "message": "m",
        "suggestion": "s",
        "confidence": 1.0,
        "source": SourceLocation(file="f", line=1, revision_id="r"),
        "evidence": [],
        "live_verified": False,
        "kind": "fail",
        "demoted_from": None,
        "explaining_notes": [],
    }
    base.update(kw)
    return DriftFinding(**base)  # type: ignore[typeddict-item]


def test_mark_indeterminate_scopes_raw_sql_uncertainty() -> None:
    uncertain = [
        UncertainRawSql("n1", renamed_tables={"a", "b"}, column_tables=set(), enum_columns=set()),
        UncertainRawSql("n2", renamed_tables=set(), column_tables={"c"}, enum_columns=set()),
        UncertainRawSql("n3", renamed_tables=set(), column_tables=set(), enum_columns={("d", "s")}),
    ]
    findings = [
        _finding("missing_table", "b", None),
        _finding("orphaned_column", "a", None),
        _finding("missing_column", "a", "x"),
        _finding("type_mismatch", "a", "x"),  # a rename cannot explain a type
        _finding("missing_column", "c", "x"),
        _finding("missing_table", "c", None),  # a column rename cannot explain a table
        _finding("type_mismatch", "d", "s"),
        _finding("type_mismatch", "d", "t"),
        _finding("missing_column", "a", "y", kind="review"),  # only fail findings
        _finding("broken_chain", None, None, severity="warning"),
    ]
    out = mark_indeterminate(findings, [], uncertain)
    marked = [
        (f["category"], f["table"], f["column"], f["explaining_notes"])
        for f in out
        if f["kind"] == "indeterminate"
    ]
    assert marked == [
        ("missing_table", "b", None, ["n1"]),
        ("orphaned_column", "a", None, ["n1"]),
        ("missing_column", "a", "x", ["n1"]),
        ("missing_column", "c", "x", ["n2"]),
        ("type_mismatch", "d", "s", ["n3"]),
    ]
    assert all(f["severity"] == "error" for f in out[:8])
    assert out[3] is findings[3]  # unaffected findings keep their identity


def test_mark_indeterminate_without_inputs_returns_findings_unchanged() -> None:
    findings = [_finding("missing_table", "b", None)]
    assert mark_indeterminate(findings, [], None) is findings


# --- TypeDecorator resolution ---------------------------------------------------


class _JsonB(TypeDecorator[Any]):
    impl = postgresql.JSONB
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.JSONB(none_as_null=True))
        return dialect.type_descriptor(sa.JSON())


class _Guid(TypeDecorator[Any]):
    impl = sa.CHAR(32)
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.UUID())
        return dialect.type_descriptor(sa.CHAR(32))


class _Broken(TypeDecorator[Any]):
    impl = sa.Text
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        raise RuntimeError("needs a live connection")


class _Sized(TypeDecorator[Any]):
    impl = sa.String
    cache_ok = True

    def __init__(self, length: int, *, strict: bool = False) -> None:
        if strict:
            raise ValueError("unsupported")
        super().__init__(length)


class _NotAType:
    pass


@pytest.fixture
def project_types(monkeypatch: pytest.MonkeyPatch) -> pytypes.ModuleType:
    module = pytypes.ModuleType("proj_types")
    for cls in (_JsonB, _Guid, _Broken, _Sized, _NotAType):
        setattr(module, cls.__name__.lstrip("_"), cls)
    package = pytypes.ModuleType("proj")
    package.types = module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "proj", package)
    monkeypatch.setitem(sys.modules, "proj.types", module)
    return module


def test_model_side_type_decorator_uses_its_postgresql_type() -> None:
    assert normalize_type(_JsonB()) == "jsonb"
    assert normalize_type(_Guid()) == "uuid"


def test_model_side_type_decorator_falls_back_to_impl_when_dialect_impl_fails() -> None:
    assert normalize_type(_Broken()) == "text"


def _ast(source: str) -> ast.expr:
    return ast.parse(source, mode="eval").body


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("proj.types.JsonB()", "jsonb"),
        ("proj.types.JsonB", "jsonb"),
        ("proj.types.JsonB(astext_type=sa.Text())", "jsonb"),
        ("proj.types.JsonB(astext_type=Text)", "jsonb"),
        ("JB()", "jsonb"),
        ("proj.types.Guid()", "uuid"),
        ("proj.types.Sized(20)", "varchar(20)"),
        ("proj.types.Sized(20, strict=True)", "unknown:_Sized"),
        ("proj.types.JsonB(astext_type=make())", "unknown:_JsonB"),
        ("proj.types.JsonB(astext_type=sa.Text(size))", "unknown:_JsonB"),
        ("proj.types.JsonB(**kw)", "unknown:_JsonB"),
        ("proj.types.JsonB(astext_type=sa.NotAType())", "unknown:_JsonB"),
    ],
)
def test_migration_side_project_type_decorator(
    project_types: pytypes.ModuleType, source: str, expected: str
) -> None:
    with project_imports_scope({"proj": "proj", "JB": "proj.types.JsonB"}):
        assert normalize_ast_type(_ast(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("proj.types.NotAType()", "unknown:NotAType"),  # not a TypeDecorator
        ("proj.types.Missing()", "unknown:Missing"),
        ("other.JSON()", "json"),  # not imported in the migration: name dispatch
        ("sa.JSON()", "json"),
    ],
)
def test_migration_side_falls_back_to_name_dispatch(
    project_types: pytypes.ModuleType, source: str, expected: str
) -> None:
    with project_imports_scope({"proj": "proj"}):
        assert normalize_ast_type(_ast(source)) == expected


def test_unloaded_module_is_never_imported() -> None:
    with project_imports_scope({"never_loaded_pkg": "never_loaded_pkg"}):
        assert normalize_ast_type(_ast("never_loaded_pkg.types.JSON()")) == "json"
    assert "never_loaded_pkg" not in sys.modules


def test_project_import_map() -> None:
    tree = ast.parse(
        "import sqlalchemy as sa\nimport alembic\nfrom alembic import op\n"
        "from sqlalchemy.dialects import postgresql\n"
        "import prefect\nimport app.types as at\nimport a.b.c\n"
        "from app.types import JSONB as J, GUID\nfrom . import local\nfrom x import *\n"
    )
    assert _collect_project_imports(tree) == {
        "prefect": "prefect",
        "at": "app.types",
        "a": "a",
        "J": "app.types.JSONB",
        "GUID": "app.types.GUID",
    }


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('sa.Enum("A", name="st")', "st"),
        ('sa.Enum("A", name="st").with_variant(sa.String(), "sqlite")', "st"),
        ('sa.Enum("A")', None),
        ('sa.Enum("A", name=NAME)', None),
        ("sa.String()", None),
        ("sa.Enum", None),
        ("make()()", None),
    ],
)
def test_ast_enum_name(source: str, expected: str | None) -> None:
    assert ast_enum_name(_ast(source)) == expected
