"""Parser corrections for defects found by the 20-repository benchmark.

Each case is a minimal reproduction of a construct from a real project
(Prefect) that Gravitar misread, plus the unsupported variants that must
stay visible instead of becoming confirmed drift:

- keyword-form ``op.add_column(table_name=..., column=...)``;
- raw SQL ``ALTER TABLE <t> RENAME TO <new>``;
- raw SQL ``ALTER TYPE <enum> ADD VALUE '<label>'``;
- a project ``TypeDecorator`` whose PostgreSQL type differs from the name
  it is written with (Prefect's ``JSON`` is JSONB on PostgreSQL);
- raw SQL that Gravitar cannot apply but that could explain specific
  findings: those findings are indeterminate (exit 11), every other
  finding keeps its kind, and the warning stays.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from gravitar.errors import EXIT_DRIFT, EXIT_INCOMPLETE

_HEADER = "from alembic import op\nimport sqlalchemy as sa\n"


def _project(
    root: Path,
    *,
    models: str,
    revisions: list[str],
    model_modules: dict[str, str] | None = None,
    imports: str = "",
) -> None:
    """``revisions`` are ``upgrade()`` bodies; revision N's parent is N-1."""
    package = root / "models"
    package.mkdir(parents=True)
    for name, source in (model_modules or {}).items():
        (package / f"{name}.py").write_text(source, encoding="utf-8")
    (package / "__init__.py").write_text(
        "import sqlalchemy as sa\n"
        "from sqlalchemy.orm import declarative_base\n"
        f"{imports}"
        "Base = declarative_base()\n"
        f"{models}",
        encoding="utf-8",
    )
    (root / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True)
    for index, body in enumerate(revisions, start=1):
        parent = f'"{index - 1:04d}"' if index > 1 else "None"
        (versions / f"{index:04d}.py").write_text(
            f"{_HEADER}{imports}"
            f'revision = "{index:04d}"\ndown_revision = {parent}\n'
            f"def upgrade() -> None:\n{body}",
            encoding="utf-8",
        )


def _run(root: Path) -> tuple[int, dict[str, Any]]:
    result = subprocess.run(
        [sys.executable, "-m", "gravitar", "check", str(root), "--format", "json"],
        capture_output=True,
        text=True,
    )
    return result.returncode, json.loads(result.stdout)


def _keys(payload: dict[str, Any], kind: str = "fail", severity: str = "error") -> set[tuple]:
    return {
        (f["category"], f["table"], f["column"])
        for f in payload["findings"]
        if f["kind"] == kind and (kind != "fail" or f["severity"] == severity)
    }


_ART_MODEL = (
    "class Art(Base):\n"
    '    __tablename__ = "art"\n'
    "    id = sa.Column(sa.Integer, primary_key=True)\n"
    "    kind = sa.Column(sa.String())\n"
)
_CREATE_ART = '    op.create_table("art", sa.Column("id", sa.Integer(), primary_key=True))\n'


# --- keyword-form add_column ------------------------------------------------


def test_keyword_add_column_adds_the_column(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[
            _CREATE_ART,
            '    op.add_column(table_name="art", column=sa.Column("kind", sa.String()))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert payload["status"] == "clean"
    assert rc == 0


def test_mixed_positional_and_keyword_add_column(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[
            _CREATE_ART,
            '    op.add_column("art", column=sa.Column("kind", sa.String()))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_positional_add_column_still_adds_the_column(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[_CREATE_ART, '    op.add_column("art", sa.Column("kind", sa.String()))\n'],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_batch_keyword_add_column_adds_the_column(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[
            _CREATE_ART,
            '    with op.batch_alter_table("art") as batch_op:\n'
            '        batch_op.add_column(column=sa.Column("kind", sa.String()))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_keyword_add_column_with_real_type_drift_is_confirmed(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[
            _CREATE_ART,
            '    op.add_column(table_name="art", column=sa.Column("kind", sa.Integer()))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {("type_mismatch", "art", "kind")}, payload
    assert rc == EXIT_DRIFT


def test_add_column_with_unreadable_column_leaves_a_note(tmp_path: Path) -> None:
    """The column comes from a helper Gravitar cannot read. It must not be
    dropped silently: a note records it and the model column it may add is
    indeterminate, not confirmed missing."""
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[_CREATE_ART, '    op.add_column(table_name="art", column=make_kind_column())\n'],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == set(), payload
    assert _keys(payload, kind="indeterminate") == {("missing_column", "art", "kind")}, payload
    notes = [n for n in payload["notes"] if n["reason"] == "non_literal_column"]
    assert len(notes) == 1, payload["notes"]
    indeterminate = next(f for f in payload["findings"] if f["kind"] == "indeterminate")
    assert indeterminate["explaining_notes"] == [notes[0]["id"]]
    assert payload["status"] == "incomplete"
    assert rc == EXIT_INCOMPLETE


def test_add_column_with_unreadable_table_leaves_a_note(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_ART_MODEL,
        revisions=[
            _CREATE_ART,
            '    op.add_column(table_name=target(), column=sa.Column("kind", sa.String()))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert any(n["reason"] == "non_literal_table" for n in payload["notes"]), payload["notes"]
    assert _keys(payload) == set(), payload
    assert _keys(payload, kind="indeterminate") == {("missing_column", "art", "kind")}, payload
    assert rc == EXIT_INCOMPLETE


# --- raw SQL table rename ---------------------------------------------------

_BLOCK_MODEL = (
    "class Block(Base):\n"
    '    __tablename__ = "block"\n'
    "    id = sa.Column(sa.Integer, primary_key=True)\n"
    "    name = sa.Column(sa.String())\n"
)
_CREATE_BLOCK_DATA = (
    '    op.create_table("block_data", sa.Column("id", sa.Integer(), primary_key=True),\n'
    '                    sa.Column("name", sa.String()))\n'
)


def test_raw_sql_rename_table_is_applied(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_BLOCK_MODEL,
        revisions=[
            _CREATE_BLOCK_DATA,
            '    op.execute(\n        """\n        ALTER TABLE block_data\n'
            '        RENAME TO block;\n        """\n    )\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert payload["notes"] == []
    assert rc == 0


def test_raw_sql_rename_table_if_exists_is_applied(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_BLOCK_MODEL,
        revisions=[
            _CREATE_BLOCK_DATA,
            '    op.execute(sa.text("ALTER TABLE IF EXISTS block_data RENAME TO block"))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_raw_sql_rename_then_later_ops_follow_the_new_name(tmp_path: Path) -> None:
    models = _BLOCK_MODEL + "    slug = sa.Column(sa.String())\n"
    _project(
        tmp_path,
        models=models,
        revisions=[
            _CREATE_BLOCK_DATA,
            '    op.execute("ALTER TABLE block_data RENAME TO block")\n',
            '    op.add_column("block", sa.Column("slug", sa.Integer()))\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {("type_mismatch", "block", "slug")}, payload
    assert rc == EXIT_DRIFT


def test_unapplied_rename_makes_the_findings_it_explains_indeterminate(tmp_path: Path) -> None:
    """A schema-qualified rename is not applied. The missing and orphaned
    table findings it could explain are indeterminate, its warning stays,
    and the run is incomplete, not confirmed drift."""
    _project(
        tmp_path,
        models=_BLOCK_MODEL,
        revisions=[
            _CREATE_BLOCK_DATA,
            '    op.execute("ALTER TABLE public.block_data RENAME TO block")\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == set(), payload
    assert _keys(payload, kind="indeterminate") == {
        ("missing_table", "block", None),
        ("orphaned_column", "block_data", None),
    }, payload
    notes = [n for n in payload["notes"] if n["reason"] == "raw_sql_unresolved"]
    assert len(notes) == 1, payload["notes"]
    for finding in payload["findings"]:
        if finding["kind"] == "indeterminate":
            assert finding["explaining_notes"] == [notes[0]["id"]]
            assert finding["severity"] == "error"  # severity is preserved
    warnings = [f for f in payload["findings"] if f["severity"] == "warning"]
    assert len(warnings) == 1, payload  # the raw-SQL warning is kept
    assert payload["status"] == "incomplete"
    assert rc == EXIT_INCOMPLETE


def test_unapplied_rename_leaves_unrelated_drift_confirmed(tmp_path: Path) -> None:
    models = _BLOCK_MODEL + _ART_MODEL
    _project(
        tmp_path,
        models=models,
        revisions=[
            _CREATE_BLOCK_DATA + _CREATE_ART,
            '    op.execute("ALTER TABLE public.block_data RENAME TO block")\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {("missing_column", "art", "kind")}, payload
    assert ("missing_table", "block", None) in _keys(payload, kind="indeterminate")
    assert rc == EXIT_DRIFT


def test_unapplied_column_rename_explains_column_findings_only(tmp_path: Path) -> None:
    models = (
        "class Art(Base):\n"
        '    __tablename__ = "art"\n'
        "    id = sa.Column(sa.Integer, primary_key=True)\n"
        "    kind = sa.Column(sa.String())\n"
        "    size = sa.Column(sa.Integer())\n"
    )
    _project(
        tmp_path,
        models=models,
        revisions=[
            '    op.create_table("art", sa.Column("id", sa.Integer(), primary_key=True),\n'
            '                    sa.Column("old_kind", sa.String()),\n'
            '                    sa.Column("size", sa.String()))\n',
            '    op.execute("ALTER TABLE art RENAME COLUMN old_kind TO kind")\n',
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload, kind="indeterminate") == {
        ("missing_column", "art", "kind"),
        ("orphaned_column", "art", "old_kind"),
    }, payload
    # A type finding on the same table cannot be explained by a rename.
    assert _keys(payload) == {("type_mismatch", "art", "size")}, payload
    assert rc == EXIT_DRIFT


def test_index_rename_explains_nothing(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_BLOCK_MODEL,
        revisions=[_CREATE_BLOCK_DATA, '    op.execute("ALTER INDEX ix_a RENAME TO ix_b")\n'],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {
        ("missing_table", "block", None),
        ("orphaned_column", "block_data", None),
    }, payload
    assert not any(n["reason"] == "raw_sql_unresolved" for n in payload["notes"])
    assert rc == EXIT_DRIFT


# --- raw SQL ALTER TYPE ... ADD VALUE ---------------------------------------

_RUN_MODEL = (
    "class Run(Base):\n"
    '    __tablename__ = "run"\n'
    "    id = sa.Column(sa.Integer, primary_key=True)\n"
    '    state = sa.Column(sa.Enum("PENDING", "RUNNING", "CRASHED", name="state_type"))\n'
)
_CREATE_RUN = (
    '    op.create_table("run", sa.Column("id", sa.Integer(), primary_key=True),\n'
    '                    sa.Column("state", sa.Enum("PENDING", "RUNNING", name="state_type")))\n'
)


def test_enum_add_value_is_applied(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_RUN_MODEL,
        revisions=[_CREATE_RUN, "    op.execute(\"ALTER TYPE state_type ADD VALUE 'CRASHED';\")\n"],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_enum_add_value_if_not_exists_with_position_is_applied(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_RUN_MODEL,
        revisions=[
            _CREATE_RUN,
            "    op.execute(\"ALTER TYPE state_type ADD VALUE IF NOT EXISTS 'CRASHED' "
            "AFTER 'RUNNING'\")\n",
        ],
    )
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_enum_add_value_of_the_wrong_label_is_still_drift(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_RUN_MODEL,
        revisions=[_CREATE_RUN, "    op.execute(\"ALTER TYPE state_type ADD VALUE 'PAUSED'\")\n"],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {("type_mismatch", "run", "state")}, payload
    assert rc == EXIT_DRIFT


def test_enum_add_value_on_another_type_changes_nothing(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_RUN_MODEL,
        revisions=[_CREATE_RUN, "    op.execute(\"ALTER TYPE other_type ADD VALUE 'CRASHED'\")\n"],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {("type_mismatch", "run", "state")}, payload
    assert rc == EXIT_DRIFT


def test_unapplied_alter_type_makes_its_enum_findings_indeterminate(tmp_path: Path) -> None:
    models = _RUN_MODEL + (
        "class Job(Base):\n"
        '    __tablename__ = "job"\n'
        "    id = sa.Column(sa.Integer, primary_key=True)\n"
        '    phase = sa.Column(sa.Enum("A", "B", "C", name="phase_type"))\n'
    )
    _project(
        tmp_path,
        models=models,
        revisions=[
            _CREATE_RUN
            + '    op.create_table("job", sa.Column("id", sa.Integer(), primary_key=True),\n'
            '                    sa.Column("phase", sa.Enum("A", "B", name="phase_type")))\n',
            "    op.execute(\"ALTER TYPE state_type RENAME VALUE 'RUNNING' TO 'CRASHED'\")\n",
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload, kind="indeterminate") == {("type_mismatch", "run", "state")}, payload
    # The other enum type is not named by the statement: still confirmed.
    assert _keys(payload) == {("type_mismatch", "job", "phase")}, payload
    assert rc == EXIT_DRIFT


def test_unapplied_alter_type_alone_exits_incomplete(tmp_path: Path) -> None:
    _project(
        tmp_path,
        models=_RUN_MODEL,
        revisions=[
            _CREATE_RUN,
            "    op.execute(\"ALTER TYPE state_type RENAME VALUE 'RUNNING' TO 'CRASHED'\")\n",
        ],
    )
    rc, payload = _run(tmp_path)
    assert _keys(payload) == set(), payload
    assert _keys(payload, kind="indeterminate") == {("type_mismatch", "run", "state")}
    assert payload["status"] == "incomplete"
    assert rc == EXIT_INCOMPLETE


# --- TypeDecorator resolved to its PostgreSQL type --------------------------

_TYPES_MODULE = (
    "import sqlalchemy as sa\n"
    "from sqlalchemy.dialects import postgresql\n"
    "from sqlalchemy.types import TypeDecorator\n"
    "class JSON(TypeDecorator):\n"
    "    impl = postgresql.JSONB\n"
    "    cache_ok = True\n"
    "    def load_dialect_impl(self, dialect):\n"
    '        if dialect.name == "postgresql":\n'
    "            return dialect.type_descriptor(postgresql.JSONB(none_as_null=True))\n"
    "        return dialect.type_descriptor(sa.JSON(none_as_null=True))\n"
    "class GUID(TypeDecorator):\n"
    "    impl = sa.CHAR(32)\n"
    "    cache_ok = True\n"
    "    def load_dialect_impl(self, dialect):\n"
    '        if dialect.name == "postgresql":\n'
    "            return dialect.type_descriptor(postgresql.UUID())\n"
    "        return dialect.type_descriptor(sa.CHAR(32))\n"
)
_DOC_MODEL = (
    "class Doc(Base):\n"
    '    __tablename__ = "doc"\n'
    "    id = sa.Column(sa.Integer, primary_key=True)\n"
    "    body = sa.Column(JSON)\n"
)


def _doc_project(tmp_path: Path, body_type: str, models: str = _DOC_MODEL) -> None:
    _project(
        tmp_path,
        models=models,
        model_modules={"types": _TYPES_MODULE},
        revisions=[
            '    op.create_table("doc", sa.Column("id", sa.Integer(), primary_key=True),\n'
            f'                    sa.Column("body", {body_type}))\n'
        ],
    )
    init = tmp_path / "models" / "__init__.py"
    init.write_text(
        init.read_text().replace(
            "Base = declarative_base()\n",
            "from models.types import GUID, JSON\nBase = declarative_base()\n",
        )
    )
    revision = tmp_path / "alembic" / "versions" / "0001.py"
    revision.write_text(revision.read_text().replace(_HEADER, _HEADER + "import models.types\n"))


def test_type_decorator_in_migration_resolves_to_its_postgresql_type(tmp_path: Path) -> None:
    _doc_project(tmp_path, "models.types.JSON()")
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_type_decorator_with_sqlalchemy_type_arguments_resolves(tmp_path: Path) -> None:
    _doc_project(tmp_path, "models.types.JSON(astext_type=sa.Text())")
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_type_decorator_against_a_genuinely_different_type_is_drift(tmp_path: Path) -> None:
    """Control: the model column is JSONB on PostgreSQL, the migration
    creates plain JSON. That is real drift and must stay confirmed."""
    _doc_project(tmp_path, "sa.JSON()")
    rc, payload = _run(tmp_path)
    assert _keys(payload) == {("type_mismatch", "doc", "body")}, payload
    finding = next(f for f in payload["findings"] if f["category"] == "type_mismatch")
    assert (finding["model_value"], finding["migration_value"]) == ("jsonb", "json")
    assert rc == EXIT_DRIFT


def test_type_decorator_uses_its_postgresql_impl_not_its_generic_impl(tmp_path: Path) -> None:
    """GUID's generic impl is CHAR(32), but PostgreSQL stores it as uuid."""
    models = (
        "class Doc(Base):\n"
        '    __tablename__ = "doc"\n'
        "    id = sa.Column(sa.Integer, primary_key=True)\n"
        "    body = sa.Column(GUID)\n"
    )
    _doc_project(tmp_path, "sa.Uuid()", models=models)
    rc, payload = _run(tmp_path)
    assert payload["findings"] == [], payload
    assert rc == 0


def test_type_decorator_with_unreadable_arguments_is_unknown_not_drift(tmp_path: Path) -> None:
    _doc_project(tmp_path, "models.types.JSON(astext_type=make_text())")
    rc, payload = _run(tmp_path)
    assert _keys(payload) == set(), payload
    assert {f["category"] for f in payload["findings"]} == {"unknown_type"}, payload
    assert rc == 0
