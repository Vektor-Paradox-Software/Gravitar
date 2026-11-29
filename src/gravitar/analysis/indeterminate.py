"""Findings that the analysis cannot confirm or rule out.

A ``missing_column`` finding says the model declares a column that no
migration adds. When a revision adds columns Gravitar cannot read (for
example a loop over column definitions imported from another module), that
revision may be what adds the column, so the finding is neither confirmed
drift nor a confirmed false alarm. It is marked ``kind="indeterminate"``:

- it stays in the output with its severity, evidence, and the ids of the
  notes that say what could not be resolved;
- it does not count as confirmed drift, but a run that has one never exits
  ``0`` (see the CLI exit codes);
- only ``missing_column`` findings on a table the unresolved addition could
  have targeted are affected. Every other finding on that table (type,
  nullability, orphaned columns) and every finding elsewhere keeps its kind.

A migration file that could not be parsed is skipped, so it could have
added any column or created any table. Every ``missing_column`` and
``missing_table`` finding is then indeterminate; type, nullability,
orphaned and chain findings are not.
"""

from __future__ import annotations

from gravitar.schema import DriftFinding
from gravitar.schema.migrations import UnresolvedAddition


def mark_indeterminate(
    findings: list[DriftFinding], additions: list[UnresolvedAddition]
) -> list[DriftFinding]:
    """Return findings with each one an unresolved addition could explain
    marked indeterminate. Inputs are not mutated; unaffected findings keep
    their identity."""
    if not additions:
        return findings
    out: list[DriftFinding] = []
    for finding in findings:
        notes = _explaining_additions(finding, additions)
        if not notes:
            out.append(finding)
            continue
        marked = DriftFinding(**finding)
        marked["kind"] = "indeterminate"
        marked["explaining_notes"] = sorted(set(finding["explaining_notes"]) | set(notes))
        out.append(marked)
    return out


def _explaining_additions(finding: DriftFinding, additions: list[UnresolvedAddition]) -> list[str]:
    if finding["kind"] != "fail":
        return []
    table, column = finding["table"], finding["column"]
    if table is None:
        return []
    note_ids: list[str] = []
    for addition in additions:
        if finding["category"] == "missing_table":
            # Only a file Gravitar could not read at all can create tables
            # it does not know about.
            if addition.any_table:
                note_ids.extend(addition.note_ids)
        elif finding["category"] == "missing_column" and column is not None:
            if (table, column) in addition.excluded:
                continue
            if addition.any_table or table in addition.tables:
                note_ids.extend(addition.note_ids)
    return note_ids
