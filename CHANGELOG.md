# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning:
0.x releases until 1.0; after 1.0, semver.

## [Unreleased]

### Fixed
- Fewer false findings on real projects. Gravitar now reads more of the
  migration shapes found in open-source projects: table names written as
  `Model.__tablename__`, `op.create_table(...)` assigned to a variable, loops
  over module-level name lists (including f-string column names), one-line
  helper functions, helpers that use the module-level `op`, functions defined
  inside `upgrade()`, and table-level `PrimaryKeyConstraint` columns.
- When several configured model modules share one declarative base, tables
  from every module are now analyzed.
- SQLModel models are now recognized.
- A relative `script_location` in an `alembic.ini` kept below the repository
  root now resolves the way Alembic resolves it.
- A `String` or `Numeric` size that is not a literal is reported as an unknown
  type instead of an unsized type that then mismatches the model.
- An `sa.Enum(...)` whose members are not string literals (`Enum(*VALUES)`,
  `Enum(MyEnum)`) is reported as an unknown type instead of an empty enum
  that then mismatches the model at full confidence.
- Notes and findings from inlined helper code point at the helper's own lines.

- `op.add_column(table_name=..., column=...)` and `batch_op.add_column(column=...)`
  (keyword arguments) now add the column. Before, the call was ignored without
  a note and the model column was reported as confirmed missing.
- An `add_column` whose table or column Gravitar cannot read now always leaves
  a note (`non_literal_table` or `non_literal_column`), so the model column it
  may add is indeterminate instead of confirmed missing.
- Raw SQL `ALTER TABLE <t> RENAME TO <new>` (optionally with `IF EXISTS` or
  `ONLY`) is applied like `op.rename_table`.
- Raw SQL `ALTER TYPE <enum> ADD VALUE '<label>'` (optionally with
  `IF NOT EXISTS`, `BEFORE` or `AFTER`) adds the label to every column that
  uses that enum type.
- A `TypeDecorator` is read as the type it uses on PostgreSQL
  (`load_dialect_impl`), on both sides. A migration that writes a project's own
  TypeDecorator (`myapp.types.JSON()`) is resolved through the module the model
  load already imported, instead of being read by its class name. Prefect's
  `JSON` (JSONB on PostgreSQL) no longer mismatches models at full confidence.

### Added
- The minimum supported SQLAlchemy is now 2.0.1 (was 2.0). SQLAlchemy 2.0.0
  cannot evaluate some `Mapped[Literal[...]]` model annotations. The test
  suite runs against every dependency's lowest supported version using
  `tests/constraints-minimum.txt`.
- `alembic.baseline_models` in `.gravitar.yml`: model modules whose tables
  exist before the first migration, for projects that call
  `metadata.create_all()` before `alembic upgrade`.

### Changed
- A literal raw-SQL table or column rename, or an `ALTER TYPE`, that Gravitar
  cannot apply (for example a schema-qualified name) now records a
  `raw_sql_unresolved` note. Findings it could explain become indeterminate:
  missing and orphaned findings on the tables it names, and type mismatches on
  the columns that use that enum type. Its warning stays. Other findings keep
  their kind.
- JSON `status` is `"incomplete"` whenever the run exits `11`, including when
  warnings are also present (it was `"drift"` in that case).
- A run that finds no model tables while the migrations create tables now
  exits with a configuration error (exit `2`) instead of reporting every
  migration table as drift.
- A migration file that cannot be parsed is still skipped without stopping the
  run, but the run now exits `11` (incomplete) instead of `0` when no other
  drift is found. The README previously described this case as exit `3`.
- A note for a loop Gravitar cannot unroll no longer moves findings on the
  loop's table to the review tier.
- New `indeterminate` finding kind. When a migration adds columns Gravitar
  cannot read, a model column that no other migration adds is reported as
  indeterminate instead of confirmed drift, with the note that explains it.
  Other findings on the same table (type, nullability) are unaffected.
  Indeterminate findings make the run exit `11`, never `0`. JSON output gains
  `summary.indeterminate` and the status `"incomplete"`; SARIF reports these
  findings with `kind: "open"`, the `github` format as `::warning`.
- JSON `status` is `"incomplete"` instead of `"clean"` when a migration file
  was skipped.
- A migration file that cannot be parsed could have added any column or
  created any table, so `missing_column` and `missing_table` findings in that
  run are now indeterminate, linked to the `parse_error` note. Type,
  nullability and other findings stay confirmed. Confirmed errors still exit
  `1`; otherwise the run exits `11`.
- A migration that adds columns Gravitar cannot read (for example a loop over
  values imported from another module) now makes the run exit `11` with JSON
  status `"incomplete"` even when there are no findings, because it could
  have added columns the models do not declare. It used to exit `0`. Confirmed
  errors still exit `1`. Loops over literal values are read and are not
  affected.
- **JSON output `schema_version` is now 3.** It adds status `"incomplete"`,
  finding kind `"indeterminate"` and `summary.indeterminate`. Nothing was
  removed or renamed. JSON Schemas for versions 2 and 3 are in `docs/schema/`,
  and `docs/schema-migration.md` explains how to update a consumer.

### Documentation
- README, GitHub Actions guide, and package metadata now describe Gravitar as
  an early release that is not yet validated as a blocking merge gate, and
  recommend report-only mode first.
- README: new "Known limitations" section listing what Gravitar does and does
  not compare, unsupported ORMs, and cases that can produce false findings.
- README and the GitHub Actions guide: Gravitar imports your models package to
  read metadata, which runs that code. The guide now explains how to run it
  safely on pull requests.
- README: exit codes `2` and `3` now describe model import failures
  accurately.
- Added `SECURITY.md` (private vulnerability reporting and the security model)
  and `CONTRIBUTING.md`.
- Removed an internal planning document that was not meant for the public
  documentation tree.

### CI
- The test workflow and the example workflow now use a read-only
  `GITHUB_TOKEN`, pin actions to commit SHAs, and do not persist checkout
  credentials.
- New release workflow publishes to PyPI with Trusted Publishing from a
  version tag, behind a protected `pypi` environment. No API token is stored
  in GitHub.

### Packaging
- The source distribution now lists the files it ships explicitly, so local
  build environments in the build directory cannot be packaged.

### Changed
- CLI help text no longer refers to internal ticket numbers.

## [0.1.0] - 2026-11-05

First public release.

### Added: Output and CI integrations
- SARIF 2.1.0 output (`--format sarif`), baseline/ratchet mode
  (`gravitar baseline set|clear|show`, `--show-all`, `--no-baseline`), and
  GitHub Actions workflow-command output (`--format github`). Baselined
  findings don't fail CI; SARIF results carry `baselineState`, JSON findings
  carry `baselined: true`, text output marks them inline.

### Added: Multi-tree projects and custom types
- `.gravitar.yml trees:` runs multiple models-plus-migrations pairs per
  checkout (for example CTFd, Nautobot, Django monorepos). The
  `alembic.versions_dir` key supports Flask-Migrate layouts with no
  `alembic.ini`.
- `%(here)s` interpolation in `script_location` (the Alembic 1.20+ default
  template), recursive `versions/*.py` discovery for dialect subdirectories,
  and "zero revisions parsed" reported as a tool error instead of a silently
  empty analysis.
- `.gravitar.yml types:` custom-type pin map (for example `JsonBlob: json`),
  applied to both the migration side and the model side.

### Added: Migration parsing coverage
- Class-form type references (`sa.Integer` with no parentheses),
  uppercase/alias names (`VARCHAR`, `INTEGER`, `TIMESTAMP`), `.with_variant()`
  passthrough, `TypeDecorator` impl unwrap, and first-positional-argument
  selection that skips `ForeignKey`/`Sequence`/`Identity`/`Computed`. Import
  aliases are resolved (`from alembic import op as al_op`,
  `from sqlalchemy import String as Str`).
- Loops over literal tuples and lists, module-level constants, `if`/`else`/
  `try` branches (marked as conditional operations), in-file helper functions,
  and `external_call` notes for helpers Gravitar can't follow.
- `with op.batch_alter_table(T) as B: B.add_column(...)` is treated like the
  equivalent `op.add_column(T, ...)`.

### Added: Transparency
- Findings that a scoped `Unresolved` note explains are demoted one tier to
  `review`; global notes reduce confidence but don't demote. `unknown_type` no
  longer forces exit `1`; it exits per its tier (warning).
- A `coverage` summary on every run (revisions total / fully resolved /
  partial / skipped). `--strict-coverage` exits `11` (incomplete) when any
  revision carries a note.
- Both `revision = "..."` and `revision: str = "..."` (the Alembic 1.11+
  default template) are parsed.
- Per-file fault isolation: a `SyntaxError` in one revision file becomes a
  `parse_error` note and the run continues against the rest.
- Raw SQL in migrations: `op.execute(sa.text("ALTER TABLE ..."))` is unwrapped
  to its DDL string, recognized statements update schema state, DML and
  PRAGMA are counted as inert, and truly dynamic SQL becomes a `dynamic_sql`
  note.
- Django parser: every operation is handled, counted as inert, or reported as
  a `django_op_unsupported` note. `RenameField`, `RenameModel`, and
  `AlterModelTable` are handled.
- Every input node is accounted for as an operation, a known-inert node, or a
  note, in both parsers.
- No error-tier finding on a table that a note marks as incomplete; exit code
  semantics are explicit; a coverage line is present on every run.
- Feedback pattern ids include the resolution class
  (`ast:missing_column:resolved` vs `:partial`), so feedback on a partial
  finding doesn't affect fully resolved ones.
- Model/migration type-resolution parity tolerance of 0.05 (strictly less
  than the 0.15 unresolved penalty), with a regression test that fails if it
  is widened.
- Raw-SQL finding ids are unique per source line.

### Added: Benchmark harness (development only)
- A harness under `benchmarks/` with per-finding TP/FP/FN classification and
  report generation, plus a two-project self-test corpus so
  `python benchmarks/run.py` works on a fresh clone.

### Added: Foundation
- The base tool: migration parser, SQLAlchemy model introspection,
  comparator, CLI, output formatters, repository discovery, failure modes,
  confidence scoring, raw-SQL classification, local feedback recalibration,
  Django parser, optional live corroboration, and the full-pipeline
  integration suite.

[Unreleased]: https://github.com/vektor-paradox-software/Gravitar/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/vektor-paradox-software/Gravitar/releases/tag/v0.1.0
