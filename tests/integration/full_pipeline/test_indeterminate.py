"""Indeterminate findings: unresolved analysis that could explain a finding.

Reproduces the MLflow pattern found in the 2026-11 validation (revision
75868b020152): a migration loops over column definitions imported from
another module and calls ``op.add_column(table, column)`` for each one.
Gravitar cannot read which columns that adds, so a model column that no
literal migration adds is neither confirmed drift nor a confirmed false
alarm. These tests pin how that is reported:

- the affected ``missing_column`` findings are ``kind="indeterminate"``,
  linked to the note that explains why;
- other findings on the same table (type, nullability) stay confirmed;
- a run with an indeterminate finding exits 11, never 0, and its JSON
  status is "incomplete", never "clean";
- columns a later migration drops explicitly, and tables created after the
  unresolved revision, are not affected.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from gravitar.analysis.indeterminate import mark_indeterminate
from gravitar.errors import EXIT_DRIFT, EXIT_INCOMPLETE
from gravitar.schema.migrations import UnresolvedAddition

_LOOP_REVISION = (
    "from alembic import op\n"
    "import sqlalchemy as sa\n"
    "from app.schema_defs import analytics_columns_by_table\n"
    'revision = "0002"\n'
    'down_revision = "0001"\n'
    "def upgrade() -> None:\n"
    "    for table_name, columns in analytics_columns_by_table().items():\n"
    "        for column in columns:\n"
    "            op.add_column(table_name, column)\n"
)


def _layout(
    root: Path,
    *,
    model_columns: str,
    base_columns: str = '    sa.Column("id", sa.Integer(), primary_key=True),\n',
    later_revisions: list[str] | None = None,
    extra_models: str = "",
) -> None:
    (root / "models").mkdir(parents=True)
    (root / "models" / "__init__.py").write_text(
        "from sqlalchemy import Column, Integer, String\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class Trace(Base):\n"
        '    __tablename__ = "traces"\n'
        "    id = Column(Integer, primary_key=True)\n"
        f"{model_columns}"
        f"{extra_models}",
        encoding="utf-8",
    )
    (root / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.create_table("traces",\n'
        f"    {base_columns}"
        "    )\n"
    )
    (versions / "0002.py").write_text(_LOOP_REVISION)
    for index, body in enumerate(later_revisions or [], start=3):
        (versions / f"000{index}.py").write_text(
            "from alembic import op\nimport sqlalchemy as sa\n"
            f'revision = "000{index}"\ndown_revision = "000{index - 1}"\n'
            "def upgrade() -> None:\n"
            f"{body}"
        )


def _check(root: Path, fmt: str = "json") -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-m", "gravitar", "check", str(root), "--format", fmt],
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout


def _json(root: Path) -> tuple[int, dict[str, Any]]:
    rc, out = _check(root)
    return rc, json.loads(out)


def _by_kind(payload: dict[str, Any], kind: str) -> set[tuple[str, str, str]]:
    return {
        (f["category"], f["table"], f["column"]) for f in payload["findings"] if f["kind"] == kind
    }


def test_columns_an_unresolved_loop_could_add_are_indeterminate(tmp_path: Path) -> None:
    _layout(
        tmp_path,
        model_columns="    duration_ms = Column(Integer)\n    status = Column(String(20))\n",
    )

    rc, payload = _json(tmp_path)

    assert _by_kind(payload, "indeterminate") == {
        ("missing_column", "traces", "duration_ms"),
        ("missing_column", "traces", "status"),
    }, payload
    assert _by_kind(payload, "fail") == set(), payload
    loop_notes = {n["id"] for n in payload["notes"] if n["source"]["revision_id"] == "0002"}
    assert loop_notes, payload
    for finding in payload["findings"]:
        assert set(finding["explaining_notes"]) <= loop_notes
        assert finding["explaining_notes"], finding
        assert finding["severity"] == "error"  # diagnostics kept, tier unchanged
    assert payload["status"] == "incomplete"
    assert payload["summary"]["indeterminate"] == 2
    assert payload["summary"]["errors"] == 0
    assert rc == EXIT_INCOMPLETE


def test_type_drift_on_the_same_table_stays_confirmed(tmp_path: Path) -> None:
    """The loop can only add columns. A type change on a column the first
    migration created literally is independent of it and stays an error."""
    _layout(
        tmp_path,
        model_columns="    name = Column(String(80))\n    duration_ms = Column(Integer)\n",
        base_columns=(
            '    sa.Column("id", sa.Integer(), primary_key=True),\n'
            '        sa.Column("name", sa.String(length=50)),\n'
        ),
    )

    rc, payload = _json(tmp_path)

    assert ("type_mismatch", "traces", "name") in _by_kind(payload, "fail"), payload
    assert _by_kind(payload, "indeterminate") == {("missing_column", "traces", "duration_ms")}, (
        payload
    )
    assert payload["status"] == "drift"
    assert rc == EXIT_DRIFT


def test_real_missing_column_on_the_table_is_not_reported_clean(tmp_path: Path) -> None:
    """Fail closed. A column that really is missing on a table the loop
    could touch cannot be told apart statically. It must not pass as clean:
    it is reported (indeterminate) and the run exits 11, not 0."""
    _layout(tmp_path, model_columns="    never_added = Column(Integer)\n")

    rc, payload = _json(tmp_path)

    assert _by_kind(payload, "indeterminate") == {("missing_column", "traces", "never_added")}, (
        payload
    )
    assert payload["status"] != "clean"
    assert rc == EXIT_INCOMPLETE


def test_column_dropped_later_stays_confirmed(tmp_path: Path) -> None:
    """A later migration drops the column explicitly, so the loop cannot be
    what leaves it in place. The finding stays a confirmed error."""
    _layout(
        tmp_path,
        model_columns="    legacy = Column(Integer)\n    duration_ms = Column(Integer)\n",
        later_revisions=['    op.drop_column("traces", "legacy")\n'],
    )

    rc, payload = _json(tmp_path)

    assert ("missing_column", "traces", "legacy") in _by_kind(payload, "fail"), payload
    assert ("missing_column", "traces", "duration_ms") in _by_kind(payload, "indeterminate")
    assert rc == EXIT_DRIFT


def test_table_created_after_the_loop_stays_confirmed(tmp_path: Path) -> None:
    """The loop ran before this table existed, so it cannot have added its
    columns. Drift there stays confirmed."""
    _layout(
        tmp_path,
        model_columns="    duration_ms = Column(Integer)\n",
        extra_models=(
            "class Span(Base):\n"
            '    __tablename__ = "spans"\n'
            "    id = Column(Integer, primary_key=True)\n"
            "    kind = Column(String(20))\n"
        ),
        later_revisions=[
            '    op.create_table("spans", sa.Column("id", sa.Integer(), primary_key=True))\n'
        ],
    )

    rc, payload = _json(tmp_path)

    assert ("missing_column", "spans", "kind") in _by_kind(payload, "fail"), payload
    assert ("missing_column", "traces", "duration_ms") in _by_kind(payload, "indeterminate")
    assert rc == EXIT_DRIFT


def test_sarif_reports_indeterminate_as_open(tmp_path: Path) -> None:
    _layout(tmp_path, model_columns="    duration_ms = Column(Integer)\n")

    rc, out = _check(tmp_path, fmt="sarif")

    results = json.loads(out)["runs"][0]["results"]
    assert [(r["kind"], r["level"]) for r in results] == [("open", "warning")], results
    assert "Indeterminate" in results[0]["message"]["text"]
    assert rc == EXIT_INCOMPLETE


def test_github_and_text_formats_name_the_finding_indeterminate(tmp_path: Path) -> None:
    _layout(tmp_path, model_columns="    duration_ms = Column(Integer)\n")

    rc_gh, github = _check(tmp_path, fmt="github")
    rc_text, text = _check(tmp_path, fmt="text")

    assert github.startswith("::warning "), github
    assert "analysis incomplete" in text, text
    assert "indeterminate  missing_column  traces.duration_ms" in text, text
    assert "1 indeterminate" in text, text
    assert rc_gh == rc_text == EXIT_INCOMPLETE


def _finding(kind: str = "fail", category: str = "missing_column") -> Any:
    return {
        "category": category,
        "severity": "error",
        "table": "traces",
        "column": "duration_ms",
        "model_value": None,
        "migration_value": None,
        "message": "m",
        "suggestion": None,
        "confidence": 0.9,
        "source": {"file": "f.py", "line": 1, "revision_id": "0002"},
        "evidence": [],
        "live_verified": False,
        "kind": kind,
        "demoted_from": None,
        "explaining_notes": [],
    }


def _addition(**overrides: Any) -> UnresolvedAddition:
    values: dict[str, Any] = {
        "revision": "0002",
        "source_file": "f.py",
        "line": 9,
        "tables": {"traces"},
        "excluded": set(),
        "note_ids": ["n1"],
    }
    values.update(overrides)
    return UnresolvedAddition(**values)


def test_mark_indeterminate_only_touches_missing_columns_on_candidate_tables() -> None:
    findings = [
        _finding(),
        _finding(category="type_mismatch"),
        _finding(kind="review"),
    ]

    marked = mark_indeterminate(findings, [_addition()])

    assert [f["kind"] for f in marked] == ["indeterminate", "fail", "review"]
    assert marked[0]["explaining_notes"] == ["n1"]
    assert findings[0]["kind"] == "fail"  # input not mutated


def test_mark_indeterminate_respects_exclusions_and_other_tables() -> None:
    excluded = _addition(excluded={("traces", "duration_ms")})
    elsewhere = _addition(tables={"spans"})

    assert mark_indeterminate([_finding()], [excluded])[0]["kind"] == "fail"
    assert mark_indeterminate([_finding()], [elsewhere])[0]["kind"] == "fail"
    assert mark_indeterminate([_finding()], [])[0]["kind"] == "fail"


# --- Unparseable migration files (decision 4) ---------------------------------
#
# A file that cannot be parsed is skipped. Its operations and its place in the
# chain are unknown, so it could have added any column or created any table.
# Combinations of confirmed findings, indeterminate findings, and skipped
# files, with the exit code each must produce.


def _broken_file_layout(
    root: Path,
    *,
    missing_column: bool = False,
    missing_table: bool = False,
    type_drift: bool = False,
    broken: bool = True,
) -> None:
    (root / "models").mkdir(parents=True)
    name_type = "String(80)" if type_drift else "String(50)"
    (root / "models" / "__init__.py").write_text(
        "from sqlalchemy import Column, Integer, String\n"
        "from sqlalchemy.orm import declarative_base\n"
        "Base = declarative_base()\n"
        "class Widget(Base):\n"
        '    __tablename__ = "widgets"\n'
        "    id = Column(Integer, primary_key=True)\n"
        f"    name = Column({name_type})\n"
        + ("    extra = Column(Integer)\n" if missing_column else "")
        + (
            "class Gadget(Base):\n"
            '    __tablename__ = "gadgets"\n'
            "    id = Column(Integer, primary_key=True)\n"
            if missing_table
            else ""
        ),
        encoding="utf-8",
    )
    (root / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n")
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        'revision = "0001"\ndown_revision = None\n'
        "def upgrade() -> None:\n"
        '    op.create_table("widgets",\n'
        '        sa.Column("id", sa.Integer(), primary_key=True),\n'
        '        sa.Column("name", sa.String(length=50)))\n'
    )
    if broken:
        (versions / "0002.py").write_text(
            "from alembic import op\nimport sqlalchemy as sa\n"
            'revision = "0002"\ndown_revision = "0001"\n'
            "def upgrade() -> None:\n"
            '    op.add_column("widgets", sa.Column("extra", sa.Integer())\n'
        )


def _summary(payload: dict[str, Any]) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    confirmed = {
        (f["category"], f["column"] or f["table"])
        for f in payload["findings"]
        if f["kind"] == "fail" and f["severity"] == "error"
    }
    open_ = {
        (f["category"], f["column"] or f["table"])
        for f in payload["findings"]
        if f["kind"] == "indeterminate"
    }
    return confirmed, open_


def test_unparseable_file_alone_is_incomplete_not_clean(tmp_path: Path) -> None:
    _broken_file_layout(tmp_path)

    rc, payload = _json(tmp_path)

    assert payload["findings"] == [], payload
    assert payload["status"] == "incomplete"
    assert rc == EXIT_INCOMPLETE


def test_unparseable_file_makes_missing_column_indeterminate(tmp_path: Path) -> None:
    _broken_file_layout(tmp_path, missing_column=True)

    rc, payload = _json(tmp_path)

    assert _summary(payload) == (set(), {("missing_column", "extra")}), payload
    note_ids = [n["id"] for n in payload["notes"] if n["reason"] == "parse_error"]
    finding = payload["findings"][0]
    assert finding["explaining_notes"] == note_ids
    assert finding["severity"] == "error"
    assert finding["confidence"] > 0
    assert finding["evidence"], finding
    assert payload["status"] == "incomplete"
    assert rc == EXIT_INCOMPLETE


def test_unparseable_file_makes_missing_table_indeterminate(tmp_path: Path) -> None:
    """The skipped file could have created the table."""
    _broken_file_layout(tmp_path, missing_table=True)

    rc, payload = _json(tmp_path)

    assert _summary(payload) == (set(), {("missing_table", "gadgets")}), payload
    assert rc == EXIT_INCOMPLETE


def test_unparseable_file_keeps_type_drift_confirmed(tmp_path: Path) -> None:
    """Confirmed and indeterminate findings together: confirmed drift wins,
    exit 1."""
    _broken_file_layout(tmp_path, missing_column=True, type_drift=True)

    rc, payload = _json(tmp_path)

    assert _summary(payload) == (
        {("type_mismatch", "name")},
        {("missing_column", "extra")},
    ), payload
    assert payload["status"] == "drift"
    assert payload["summary"]["errors"] == 1
    assert payload["summary"]["indeterminate"] == 1
    assert rc == EXIT_DRIFT


def test_type_drift_alone_with_unparseable_file_exits_drift(tmp_path: Path) -> None:
    _broken_file_layout(tmp_path, type_drift=True)

    rc, payload = _json(tmp_path)

    assert _summary(payload) == ({("type_mismatch", "name")}, set()), payload
    assert rc == EXIT_DRIFT


def test_without_unparseable_file_missing_column_is_confirmed(tmp_path: Path) -> None:
    """Control: with every file readable, the same missing column is
    confirmed drift, not indeterminate."""
    _broken_file_layout(tmp_path, missing_column=True, broken=False)

    rc, payload = _json(tmp_path)

    assert _summary(payload) == ({("missing_column", "extra")}, set()), payload
    assert rc == EXIT_DRIFT


def test_without_unparseable_file_clean_exits_zero(tmp_path: Path) -> None:
    _broken_file_layout(tmp_path, broken=False)

    rc, payload = _json(tmp_path)

    assert payload["status"] == "clean"
    assert payload["summary"]["indeterminate"] == 0
    assert rc == 0


def test_unresolved_loop_and_confirmed_error_together_exit_drift(tmp_path: Path) -> None:
    """Indeterminate findings from an unreadable loop plus a confirmed
    missing column on a table created after it: exit 1."""
    _layout(
        tmp_path,
        model_columns="    duration_ms = Column(Integer)\n",
        extra_models=(
            "class Span(Base):\n"
            '    __tablename__ = "spans"\n'
            "    id = Column(Integer, primary_key=True)\n"
            "    kind = Column(String(20))\n"
        ),
        later_revisions=[
            '    op.create_table("spans", sa.Column("id", sa.Integer(), primary_key=True))\n'
        ],
    )

    rc, payload = _json(tmp_path)

    assert payload["status"] == "drift"
    assert payload["summary"]["errors"] == 1
    assert payload["summary"]["indeterminate"] == 1
    assert rc == EXIT_DRIFT


def test_config_error_exits_two_with_schema_v3_envelope(tmp_path: Path) -> None:
    rc, payload = _json(tmp_path)  # empty directory: no alembic.ini

    assert payload["status"] == "error"
    assert payload["schema_version"] == 3
    assert payload["summary"]["indeterminate"] == 0
    assert rc == 2


def test_text_output_for_unparseable_file_alone_says_incomplete(tmp_path: Path) -> None:
    """Text, JSON and the exit code agree: a skipped file with no findings
    is incomplete, never "drift detected" and never clean."""
    _broken_file_layout(tmp_path)

    rc, text = _check(tmp_path, fmt="text")

    first_line = text.splitlines()[0]
    assert first_line.startswith("gravitar: analysis incomplete"), text
    assert "drift detected" not in text
    assert "parse_error" in text  # the note is still shown
    assert rc == EXIT_INCOMPLETE


# --- An unreadable column loop with no findings is incomplete, never clean ---

_DYNAMIC_SQL_REVISION = (
    "from alembic import op\n"
    "import sqlalchemy as sa\n"
    "from app.sql import BACKFILL\n"
    'revision = "0002"\n'
    'down_revision = "0001"\n'
    "def upgrade() -> None:\n"
    "    op.execute(BACKFILL)\n"
)

_READABLE_LOOP_REVISION = (
    "from alembic import op\n"
    "import sqlalchemy as sa\n"
    'revision = "0002"\n'
    'down_revision = "0001"\n'
    "def upgrade() -> None:\n"
    '    for name in ("duration_ms", "retries"):\n'
    '        op.add_column("traces", sa.Column(name, sa.Integer()))\n'
)


def _check_args(root: Path, *args: str) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-m", "gravitar", "check", str(root), *args],
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout


def test_unreadable_loop_with_no_findings_exits_incomplete(tmp_path: Path) -> None:
    """Every model column is accounted for, but the loop could have added
    columns the models do not declare. That is not a clean result."""
    _layout(tmp_path, model_columns="")

    rc, payload = _json(tmp_path)

    assert payload["findings"] == [], payload  # nothing is manufactured
    assert payload["status"] == "incomplete"
    assert payload["summary"]["errors"] == 0
    assert payload["summary"]["indeterminate"] == 0
    assert any(n["reason"] == "loop_not_literal" for n in payload["notes"]), payload
    assert rc == EXIT_INCOMPLETE


def test_text_output_for_unreadable_loop_alone_says_incomplete(tmp_path: Path) -> None:
    _layout(tmp_path, model_columns="")

    rc, text = _check(tmp_path, fmt="text")

    first_line = text.splitlines()[0]
    assert first_line.startswith("gravitar: analysis incomplete"), text
    assert "could not read" in first_line
    assert "no drift detected" not in text
    assert "drift detected" not in text
    assert "loop_not_literal" in text  # the note is still shown
    assert rc == EXIT_INCOMPLETE


def test_unreadable_loop_with_confirmed_type_drift_exits_drift(tmp_path: Path) -> None:
    """Confirmed drift takes priority over incomplete analysis."""
    _layout(
        tmp_path,
        model_columns="",
        base_columns='    sa.Column("id", sa.String(10), primary_key=True),\n',
    )

    rc, payload = _json(tmp_path)

    assert _by_kind(payload, "fail") == {("type_mismatch", "traces", "id")}, payload
    assert payload["status"] == "drift"
    assert rc == EXIT_DRIFT


def test_readable_loop_with_no_drift_exits_clean(tmp_path: Path) -> None:
    _layout(
        tmp_path,
        model_columns="    duration_ms = Column(Integer)\n    retries = Column(Integer)\n",
    )
    (tmp_path / "alembic" / "versions" / "0002.py").write_text(_READABLE_LOOP_REVISION)

    rc, payload = _json(tmp_path)

    assert payload["findings"] == [], payload
    assert payload["notes"] == [], payload
    assert payload["status"] == "clean"
    assert rc == 0


def test_readable_loop_with_missing_column_is_confirmed(tmp_path: Path) -> None:
    """Control: once the loop is readable, a model column it does not add is
    confirmed drift, not indeterminate."""
    _layout(
        tmp_path,
        model_columns=(
            "    duration_ms = Column(Integer)\n"
            "    retries = Column(Integer)\n"
            "    status = Column(String(20))\n"
        ),
    )
    (tmp_path / "alembic" / "versions" / "0002.py").write_text(_READABLE_LOOP_REVISION)

    rc, payload = _json(tmp_path)

    assert _by_kind(payload, "fail") == {("missing_column", "traces", "status")}, payload
    assert _by_kind(payload, "indeterminate") == set()
    assert rc == EXIT_DRIFT


def test_note_that_adds_no_columns_and_no_findings_is_clean(tmp_path: Path) -> None:
    """A note that cannot add columns (dynamic SQL) does not make the run
    incomplete by default. The header must not claim drift either."""
    _layout(tmp_path, model_columns="")
    (tmp_path / "alembic" / "versions" / "0002.py").write_text(_DYNAMIC_SQL_REVISION)

    rc, text = _check(tmp_path, fmt="text")

    assert text.splitlines()[0].startswith("gravitar: no drift detected"), text
    assert "dynamic_sql" in text
    assert rc == 0


def test_strict_coverage_still_fails_on_a_note_that_adds_no_columns(tmp_path: Path) -> None:
    _layout(tmp_path, model_columns="")
    (tmp_path / "alembic" / "versions" / "0002.py").write_text(_DYNAMIC_SQL_REVISION)

    rc, _ = _check_args(tmp_path, "--strict-coverage")

    assert rc == EXIT_INCOMPLETE


def test_strict_coverage_with_unreadable_loop_alone_exits_incomplete(tmp_path: Path) -> None:
    _layout(tmp_path, model_columns="")

    rc, _ = _check_args(tmp_path, "--strict-coverage")

    assert rc == EXIT_INCOMPLETE


def test_strict_coverage_does_not_mask_confirmed_drift(tmp_path: Path) -> None:
    _layout(
        tmp_path,
        model_columns="",
        base_columns='    sa.Column("id", sa.String(10), primary_key=True),\n',
    )

    rc, _ = _check_args(tmp_path, "--strict-coverage")

    assert rc == EXIT_DRIFT


def test_strict_coverage_with_readable_loop_exits_clean(tmp_path: Path) -> None:
    _layout(
        tmp_path,
        model_columns="    duration_ms = Column(Integer)\n    retries = Column(Integer)\n",
    )
    (tmp_path / "alembic" / "versions" / "0002.py").write_text(_READABLE_LOOP_REVISION)

    rc, _ = _check_args(tmp_path, "--strict-coverage")

    assert rc == 0


def test_unreadable_loop_on_a_table_dropped_later_does_not_block_clean(tmp_path: Path) -> None:
    """The loop's only target table is dropped later, so nothing it added
    can still exist. The note stays visible; the run is clean."""
    _layout(tmp_path, model_columns="")
    (tmp_path / "alembic" / "versions" / "0002.py").write_text(
        "from alembic import op\n"
        "import sqlalchemy as sa\n"
        "from app.schema_defs import scratch_columns\n"
        'revision = "0002"\n'
        'down_revision = "0001"\n'
        "def upgrade() -> None:\n"
        '    op.create_table("scratch", sa.Column("id", sa.Integer(), primary_key=True))\n'
        "    for column in scratch_columns():\n"
        '        op.add_column("scratch", column)\n'
        '    op.drop_table("scratch")\n'
    )

    rc, payload = _json(tmp_path)

    assert any(n["reason"] == "loop_not_literal" for n in payload["notes"]), payload
    assert payload["findings"] == [], payload
    assert payload["status"] == "clean", payload
    assert rc == 0
