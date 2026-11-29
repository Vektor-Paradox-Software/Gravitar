"""Accuracy fixes from the 2026-11 validation against PostgreSQL ground truth.

Each test reproduces one false-error pattern seen on a real project and pins
the corrected behavior end to end.
"""

from __future__ import annotations

from pathlib import Path

from pipeline_helpers import run_check


def _models(root: Path) -> None:
    (root / "models").mkdir(parents=True, exist_ok=True)
    (root / "models" / "__init__.py").write_text(
        "from sqlalchemy import Column, Integer, String\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class Widget(Base):\n"
        '    __tablename__ = "widgets"\n'
        "    id = Column(Integer, primary_key=True)\n"
        "    name = Column(String(50), nullable=False)\n",
        encoding="utf-8",
    )


def _layout(root: Path, upgrade_body: str, imports: str = "") -> None:
    _models(root)
    (root / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        '"""0001"""\n\n'
        "from alembic import op\n"
        "import sqlalchemy as sa\n"
        f"{imports}\n"
        'revision = "0001"\n'
        "down_revision = None\n\n"
        "def upgrade() -> None:\n"
        f"{upgrade_body}"
    )


_COLUMNS = (
    '        sa.Column("id", sa.Integer(), primary_key=True),\n'
    '        sa.Column("name", sa.String(length=50), nullable=False),\n'
    "    )\n"
)


def test_model_tablename_reference_resolves(tmp_path: Path) -> None:
    """MLflow: ``op.create_table(SqlModel.__tablename__, ...)`` names the
    table through the model class. It must resolve to ``widgets``."""
    _layout(
        tmp_path,
        "    op.create_table(Widget.__tablename__,\n" + _COLUMNS,
        imports="from models import Widget\n",
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_model_tablename_reference_with_alias(tmp_path: Path) -> None:
    _layout(
        tmp_path,
        "    op.create_table(W.__tablename__,\n" + _COLUMNS,
        imports="from models import Widget as W\n",
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_unknown_class_tablename_stays_unresolved(tmp_path: Path) -> None:
    """A class that is not a model must not be guessed."""
    _layout(
        tmp_path,
        "    op.create_table(Other.__tablename__,\n" + _COLUMNS,
        imports="from elsewhere import Other\n",
    )

    payload = run_check(tmp_path)

    assert payload["status"] != "clean", payload


def test_assigned_create_table_creates_the_table(tmp_path: Path) -> None:
    """Mealie: ``t = op.create_table(...)`` keeps the Table for a later
    ``op.bulk_insert``. It still creates the table."""
    _layout(
        tmp_path,
        '    t = op.create_table("widgets",\n' + _COLUMNS + "    op.bulk_insert(t, [])\n",
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_annotated_assigned_create_table_creates_the_table(tmp_path: Path) -> None:
    _layout(
        tmp_path,
        '    t: sa.Table = op.create_table("widgets",\n' + _COLUMNS,
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def _batch_loop_layout(root: Path, iterable: str, constants: str = "") -> None:
    _models(root)
    (root / "models" / "__init__.py").write_text(
        "from sqlalchemy import Column, Integer, String\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class Widget(Base):\n"
        '    __tablename__ = "widgets"\n'
        "    id = Column(Integer, primary_key=True)\n"
        "    prep_seconds = Column(Integer, nullable=True)\n"
        "    cook_seconds = Column(Integer, nullable=True)\n",
        encoding="utf-8",
    )
    (root / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.create_table("widgets", sa.Column("id", sa.Integer(), primary_key=True))\n'
    )
    (versions / "0002.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        f"{constants}"
        'revision = "0002"\ndown_revision = "0001"\n'
        "def upgrade() -> None:\n"
        '    with op.batch_alter_table("widgets") as batch_op:\n'
        f"        for field in {iterable}:\n"
        "            batch_op.add_column(\n"
        '                sa.Column(f"{field}_seconds", sa.Integer(), nullable=True)\n'
        "            )\n"
    )


def test_loop_over_module_constant_in_batch_unrolls(tmp_path: Path) -> None:
    """Mealie: a loop over a module-level tuple inside a batch block with
    f-string column names. The loop unrolls and the columns are created."""
    _batch_loop_layout(tmp_path, "FIELDS", constants='FIELDS = ("prep", "cook")\n')

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_unresolvable_loop_in_batch_demotes_to_review(tmp_path: Path) -> None:
    """A loop Gravitar cannot unroll inside a batch block is scoped to the
    batch table, so the findings it explains move to the review tier."""
    _batch_loop_layout(tmp_path, "load_fields()")

    payload = run_check(tmp_path)

    errors = [
        f for f in payload["findings"] if f["severity"] == "error" and f.get("kind") != "review"
    ]
    assert errors == [], payload
    notes = [n for n in payload["notes"] if n["reason"] == "loop_not_literal"]
    assert notes and notes[0]["tables"] == ["widgets"], payload


def test_unparseable_revision_demotes_findings_on_tables_it_names(tmp_path: Path) -> None:
    """A revision with a syntax error is isolated. Tables it names in
    ``op`` calls get review-tier findings, not error-tier ones, because the
    broken file may be what creates them."""
    _models(tmp_path)
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.create_table("widgets",\n'
        '        sa.Column("id", sa.Integer(), primary_key=True)\n'
        "    # missing closing paren\n"
    )

    payload = run_check(tmp_path)

    errors = [
        f for f in payload["findings"] if f["severity"] == "error" and f.get("kind") != "review"
    ]
    assert errors == [], payload
    notes = [n for n in payload["notes"] if n["reason"] == "parse_error"]
    assert notes and notes[0]["tables"] == ["widgets"], payload


def _sqlmodel_style_models(root: Path) -> None:
    """A base shaped like SQLModel's: ``metadata`` plus ``_sa_registry``,
    with no ``registry`` attribute."""
    (root / "models").mkdir(parents=True, exist_ok=True)
    (root / "models" / "__init__.py").write_text(
        "from sqlalchemy import Column, Integer, String\n"
        "from sqlalchemy.orm import registry\n"
        "_reg = registry()\n"
        "class SQLModel:\n"
        "    metadata = _reg.metadata\n"
        "    _sa_registry = _reg\n"
        "@_reg.mapped\n"
        "class Widget:\n"
        '    __tablename__ = "widgets"\n'
        "    id = Column(Integer, primary_key=True)\n"
        "    name = Column(String(50), nullable=False)\n",
        encoding="utf-8",
    )


def test_sqlmodel_style_base_is_discovered(tmp_path: Path) -> None:
    """full-stack-fastapi-template: SQLModel keeps its registry in
    ``_sa_registry``. Its tables must be analyzed."""
    _layout(tmp_path, '    op.create_table("widgets",\n' + _COLUMNS)
    _sqlmodel_style_models(tmp_path)

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload
    assert payload["summary"]["tables_analyzed"] == 1


def test_zero_model_tables_with_migration_tables_is_a_config_error(tmp_path: Path) -> None:
    """When no model table is found but migrations create tables, the run
    reports a configuration error instead of orphaned-table drift."""
    _layout(tmp_path, '    op.create_table("widgets",\n' + _COLUMNS)
    (tmp_path / "models" / "__init__.py").write_text("# no models here\n")

    payload = run_check(tmp_path)

    assert payload["status"] == "error", payload
    assert "no model tables found" in payload["error"], payload
    assert payload["findings"] == []


def _baseline_layout(root: Path, config: str) -> None:
    """MLflow layout: the first tables come from ``create_all()`` on a
    separate initial-models module, and migrations only alter them."""
    _models(root)
    (root / "initial_models.py").write_text(
        "from sqlalchemy import Column, Integer\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class Widget(Base):\n"
        '    __tablename__ = "widgets"\n'
        "    id = Column(Integer, primary_key=True)\n",
        encoding="utf-8",
    )
    (root / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.add_column("widgets", sa.Column("name", sa.String(length=50), nullable=False))\n'
    )
    (root / ".gravitar.yml").write_text(config, encoding="utf-8")


def test_baseline_models_seed_the_starting_schema(tmp_path: Path) -> None:
    _baseline_layout(
        tmp_path,
        "models:\n  paths: ['models']\nalembic:\n  baseline_models: ['initial_models']\n",
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_without_baseline_models_the_table_is_missing(tmp_path: Path) -> None:
    """Same layout without the option: the pre-existing behavior is kept."""
    _baseline_layout(tmp_path, "models:\n  paths: ['models']\n")

    payload = run_check(tmp_path)

    assert payload["status"] == "drift", payload


def test_baseline_models_must_be_a_list(tmp_path: Path) -> None:
    _baseline_layout(
        tmp_path,
        "models:\n  paths: ['models']\nalembic:\n  baseline_models: 'initial_models'\n",
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "error", payload
    assert "baseline_models" in payload["error"], payload


def test_model_packages_sharing_one_base_are_all_read(tmp_path: Path) -> None:
    """MLflow: several model modules register tables on one shared base.
    Tables from every configured module must be analyzed, not only the
    tables registered when the first module was imported."""
    (tmp_path / "shared_base.py").write_text(
        "from sqlalchemy.orm import declarative_base\nBase = declarative_base()\n"
    )
    (tmp_path / "models_a.py").write_text(
        "from sqlalchemy import Column, Integer\nfrom shared_base import Base\n"
        "class A(Base):\n    __tablename__ = 'a_rows'\n"
        "    id = Column(Integer, primary_key=True)\n"
    )
    (tmp_path / "models_b.py").write_text(
        "from sqlalchemy import Column, Integer\nfrom shared_base import Base\n"
        "class B(Base):\n    __tablename__ = 'b_rows'\n"
        "    id = Column(Integer, primary_key=True)\n"
    )
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.create_table("a_rows", sa.Column("id", sa.Integer(), primary_key=True))\n'
        '    op.create_table("b_rows", sa.Column("id", sa.Integer(), primary_key=True))\n'
    )
    (tmp_path / ".gravitar.yml").write_text("models:\n  paths: ['models_a', 'models_b']\n")

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload
    assert payload["summary"]["tables_analyzed"] == 2


def test_expression_helpers_are_inlined(tmp_path: Path) -> None:
    """MLflow: ``with _with_batch("t") as b: b.add_column(_col())`` where
    both helpers are one-line ``return`` functions. The column is added."""
    _models(tmp_path)
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def _name_column():\n"
        '    """The name column."""\n'
        '    return sa.Column("name", sa.String(length=50), nullable=False)\n'
        "def _with_batch(table_name):\n"
        '    return op.batch_alter_table(table_name, recreate="auto")\n'
        "def upgrade() -> None:\n"
        '    op.create_table("widgets", sa.Column("id", sa.Integer(), primary_key=True))\n'
        '    with _with_batch("widgets") as batch_op:\n'
        "        batch_op.add_column(_name_column())\n"
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_helper_using_module_level_op_is_inlined(tmp_path: Path) -> None:
    """MLflow: ``upgrade()`` calls ``_add_columns()``, which uses the
    module-level ``op`` instead of taking it as a parameter. Its ops count."""
    _models(tmp_path)
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def _create(table):\n"
        "    op.create_table(table, sa.Column('id', sa.Integer(), primary_key=True))\n"
        "def _add_columns():\n"
        '    op.add_column("widgets", sa.Column("name", sa.String(length=50), nullable=False))\n'
        "def upgrade() -> None:\n"
        '    _create("widgets")\n'
        "    _add_columns()\n"
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_function_defined_inside_upgrade_is_inlined(tmp_path: Path) -> None:
    _models(tmp_path)
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        "    def _create():\n"
        '        op.create_table("widgets",\n'
        '            sa.Column("id", sa.Integer(), primary_key=True),\n'
        '            sa.Column("name", sa.String(length=50), nullable=False))\n'
        "    _create()\n"
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_primary_key_constraint_columns_are_not_nullable(tmp_path: Path) -> None:
    """MLflow: ``Column("key", String(250))`` plus a table-level
    ``PrimaryKeyConstraint("key", ...)``. The column is NOT NULL."""
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "__init__.py").write_text(
        "from sqlalchemy import Column, String, PrimaryKeyConstraint\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class M(Base):\n"
        '    __tablename__ = "metrics"\n'
        "    key = Column(String(250), primary_key=True)\n"
        "    run = Column(String(32), primary_key=True)\n"
    )
    (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.create_table("metrics",\n'
        '        sa.Column("key", sa.String(length=250)),\n'
        '        sa.Column("run", sa.String(length=32), nullable=False),\n'
        '        sa.PrimaryKeyConstraint("key", "run", name="metric_pk"))\n'
    )

    payload = run_check(tmp_path)

    assert payload["status"] == "clean", payload


def test_parse_error_scope_ignores_column_names_on_batch_receivers() -> None:
    """On a batch receiver the first argument is a column, not a table."""
    from gravitar.schema.parsers.alembic_parser import _UNPARSED_TABLE_CALL

    source = (
        'with op.batch_alter_table("user") as batch_op:\n'
        '    batch_op.drop_column("last_seen")\n'
        'op.add_column("posts", sa.Column("x", sa.Integer()))\n'
    )

    assert sorted(set(_UNPARSED_TABLE_CALL.findall(source))) == ["posts", "user"]
