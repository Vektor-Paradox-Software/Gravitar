# JSON output: moving from schema version 2 to 3

Gravitar 0.2.0 writes `"schema_version": 3`. Gravitar 0.1.x wrote 2. The
JSON Schemas are [schema/gravitar-output-v2.json](schema/gravitar-output-v2.json)
and [schema/gravitar-output-v3.json](schema/gravitar-output-v3.json).

## What changed

| Field | Version 2 | Version 3 |
|---|---|---|
| `schema_version` | `2` | `3` |
| `status` | `"clean"`, `"drift"`, `"error"` | adds `"incomplete"` |
| `summary` | `errors`, `warnings`, `reviews`, ... | adds `indeterminate` (always present) |
| `findings[].kind` | `"fail"`, `"review"` | adds `"indeterminate"` |

Nothing was removed or renamed. Every version 2 field keeps its meaning.

## What the new values mean

- **`kind: "indeterminate"`**: a migration Gravitar could not read may explain
  this finding. Examples: a migration adds columns in a loop over values
  imported from another module, or a migration file could not be parsed. The
  finding is neither confirmed drift nor ruled out. It keeps its severity,
  confidence and evidence, and `explaining_notes` lists the notes that say
  what could not be read.
- **`status: "incomplete"`**: there is no confirmed error, but there is at
  least one indeterminate finding, a migration file was skipped, or a migration
  adds columns Gravitar could not read. Warning or review findings may also be
  present. In the last case `findings` can be
  empty; the `notes` say which migration and line. Before 0.2.0
  a skipped file could produce `"clean"`. That no longer happens.
- **`summary.indeterminate`**: the number of indeterminate findings, not
  counting baselined ones.

`status` follows the exit code. It is `"drift"` whenever a confirmed
error-tier finding is present (exit `1`), even if indeterminate findings are
present too. Without a confirmed error, an incomplete analysis is
`"incomplete"` (exit `11`) even when warnings are present. Warning or review
findings with nothing incomplete are `"drift"`.

Notes can carry the reason `raw_sql_unresolved`: a literal raw-SQL table
rename or `ALTER TYPE` that Gravitar could not apply. Findings it could
explain (missing or orphaned findings on the tables it names, type mismatches
on the columns using that enum type) are indeterminate and list the note in
`explaining_notes`.

## Exit codes

| Exit | Meaning |
|---|---|
| `0` | No drift in the analyzed scope |
| `1` | At least one confirmed error-tier finding. Takes priority over `11` |
| `2` | Configuration or invocation error |
| `3` | A models package failed to import |
| `10` | Warnings only, with `--warnings-as-nonzero` |
| `11` | Incomplete: indeterminate findings, a skipped migration file, or a migration that adds columns Gravitar could not read, and no confirmed errors. Also `--strict-coverage` with any partially resolved revision |

## Updating a consumer

1. Accept `schema_version` 3. If you pin to 2, either keep Gravitar below
   0.2 or update the pin.
2. Treat an unknown `status` as not clean. In particular, handle
   `"incomplete"`: the run neither passed nor found confirmed drift.
3. If you count findings by `kind`, add `"indeterminate"`. Do not count those
   findings as confirmed drift, and do not ignore them either.
4. If you validate against the schema with `additionalProperties: false`, use
   the version 3 schema. The version 2 schema rejects `summary.indeterminate`.
5. If your CI keys on exit codes, `11` can now appear without
   `--strict-coverage`. Decide whether it fails your build. We recommend
   that it does, because the result could not be confirmed.

## SARIF and GitHub annotations

These formats have no schema version of their own. Indeterminate findings
appear as SARIF results with `kind: "open"` and `level: "warning"`, and as
`::warning` annotations in the `github` format. The text format labels them
`indeterminate` and counts them in the summary line.
