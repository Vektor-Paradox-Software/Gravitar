# Gravitar

Gravitar is an early-stage command-line tool for detecting **schema drift**: the
class of bug where your SQLAlchemy models say one thing about your database schema
and your Alembic migration history says another.

> **Status: early release (0.1.x).** Gravitar is not yet validated as a blocking
> merge gate. On real-world projects it can report findings that are not real
> drift and can miss drift it does not yet understand (see
> [Known limitations](#known-limitations)). Start by running it in report-only
> mode and reviewing its findings before you make it a required check.

It's easy to introduce this kind of bug without noticing. Someone adds a column to a
model and forgets the migration. Someone hand-edits a migration and the type doesn't
match what the model declares. Two people branch off the same revision and each adds
a conflicting change. None of this trips a linter or a type checker — the code is
syntactically fine, and the tests probably don't touch it — but the two systems have
quietly disagreed about your schema, and the failure shows up as a runtime error
against a real database.

Gravitar checks for that disagreement without connecting to a database and without
LLM calls, and runs in CI on pull requests. It
reads Alembic migration files as source code and does not execute them. To read
your models, it imports your models package, so it runs inside your project's
Python environment (see [Security](#security)).

## What it checks

Given a repository with SQLAlchemy declarative models and an Alembic migration
history, `gravitar check` looks for:

- **Missing table** — a model declares a table no migration creates
- **Missing column** — a model declares a column no migration adds
- **Type mismatch** — a column's type differs between model and migrations
- **Nullability mismatch** — a column's `nullable` differs between model and migrations
- **Orphaned migration column** — a migration adds a table/column no model references
- **Broken migration chain** — gaps, cycles, or disagreeing branches in your revision history

It also flags model types it can't confidently normalize (`unknown_type`) and
migrations containing raw SQL it can't statically analyze, so those get a human look
instead of a false pass.

Findings are tiered: **error** (clear drift that fails CI), **warning**
(ambiguous — e.g. unresolvable types), and **review** (findings
demoted because a scoped `Unresolved` note explains why Gravitar can't be
fully confident; shown and tracked but doesn't fail CI). A finding is
**indeterminate** when a migration adds columns Gravitar cannot read, so it can
neither confirm the finding nor rule it out. Indeterminate findings are shown
with the note that explains them and make the run exit `11`, never `0`. A
migration that adds columns Gravitar cannot read also makes the run exit `11`
when nothing else is found, because those columns could not be checked.

## What it deliberately doesn't do

No required database connection (the optional `--live-db-url` check is read-only
and off by default), no auto-fix, no LLM calls, no database other than PostgreSQL. These are v1 scope boundaries, not oversights. SQLAlchemy +
Alembic is the primary, fully-featured path; Django is supported on a
deliberately bounded subset (see [docs/configuration.md](docs/configuration.md)'s
`django` section) as a proof that the underlying comparator generalizes beyond
one ORM, not as a second production-grade integration.

## Known limitations

Gravitar 0.x is an early release. Know these limits before relying on it as a
merge gate:

- **What is compared.** Tables, columns, column types, nullability, and the
  migration revision chain. Indexes, foreign keys, unique and check
  constraints, server defaults, comments, views, triggers, and database-level
  enums are not compared, so drift in those objects is not reported.
- **Databases and ORMs.** PostgreSQL type semantics only. SQLAlchemy 2.0.1 or
  later, including SQLModel. Models must be declarative classes; tables
  defined with `Table(...)` on a plain `MetaData` or mapped imperatively are
  not read, and projects pinned to SQLAlchemy 1.x are not supported. If no model table is found while the
  migrations create tables, Gravitar stops with a configuration error
  instead of reporting drift.
- **Schemas created outside migrations.** If your project creates its base
  tables with `metadata.create_all()` and only later changes go through
  Alembic, list the module that defines those tables under
  `alembic.baseline_models` in `.gravitar.yml`. Without it, Gravitar reports
  those base tables and columns as missing.
- **Migration code that cannot be read statically.** Dynamic SQL, loops over
  values defined in other modules, helper functions imported from other
  modules, and similar patterns produce notes and lower confidence. Some of
  these cases can still produce error-level findings. Check the coverage line
  and notes before acting on a result.
- **Configuration.** Zero-config discovery expects an `alembic.ini` at the
  repository root and models in `models/` or `app/models/`. Flask-Migrate
  projects and repositories with `alembic.ini` elsewhere need a
  `.gravitar.yml` (run `gravitar init`).
- **CI output paths.** File locations in SARIF and `github` output are
  absolute paths in this release, so GitHub may not attach annotations to
  the pull request diff.

A clean `gravitar check` means Gravitar found no drift in what it compares. It
is not a guarantee that a schema change is safe to deploy.

## Installation

```bash
pip install gravitar
```

Analyzing a Django project instead needs the `django` extra:

```bash
pip install 'gravitar[django]'
```

Requires Python 3.11+.

## Quickstart

From the root of a repository with a standard Alembic + SQLAlchemy layout:

```bash
gravitar check
```

That's it — no configuration file needed if your models live in `models/` or
`app/models/` and Alembic's `script_location` is discoverable from `alembic.ini`. On
a clean repository:

```
gravitar: no drift detected (12 tables, 78 columns analyzed)
```

When drift is found, `gravitar check` exits non-zero and reports exactly what
disagrees and where:

```
gravitar: drift detected — 1 findings

  error  missing_column  widgets.deleted_at
         model declares column, no migration adds it
         → add a migration: alembic revision --autogenerate -m "add widgets.deleted_at"
         id: 23533e5230ea

summary: 1 errors, 0 warnings across 1 tables
```

Machine-readable output is one flag away:

```bash
gravitar check --format json      # the versioned JSON envelope
gravitar check --format sarif     # SARIF 2.1.0 for GitHub Code Scanning
gravitar check --format github    # GitHub Actions ::error / ::warning / ::notice
```

The JSON envelope is at `schema_version` 3 since 0.2.0. If you parse JSON from
0.1.x, see [docs/schema-migration.md](docs/schema-migration.md).

The SARIF output is a drop-in for `gh api repos/O/R/code-scanning/sarifs`
uploads: category rules, per-finding confidence as `rank`, demoted findings
tagged as `kind: review`, indeterminate findings as `kind: open`. The `github` format emits one workflow command per
finding so Gravitar appears inline on PR diffs with no SARIF upload step.

If your repository doesn't match the default conventions, run `gravitar init` to
write a starting `.gravitar.yml`, then see
[docs/configuration.md](docs/configuration.md) for the full reference.

## Feedback

Every finding carries a `confidence` score and an `id` — a signal of how sure
Gravitar is, and something you can act on. If a finding is real drift or a false
positive, tell Gravitar:

```bash
gravitar feedback confirm 23533e5230ea
gravitar feedback dismiss 23533e5230ea
gravitar feedback stats
```

Outcomes are tracked per underlying pattern (not per individual finding) in a
local, gitignored `.gravitar/feedback.sqlite` — nothing leaves your machine.
Once a pattern has real feedback, future confidence scores for that pattern
shift accordingly instead of relying on Gravitar's static defaults alone.

## Baseline / ratchet

Onboarding Gravitar into a repository that has accumulated drift shouldn't
turn CI red on day one. The baseline snapshots which findings are present
right now; later runs only fail on *new* drift:

```bash
gravitar baseline set         # snapshot the current drift findings
gravitar check                # exits 0 — pre-existing drift stays silent
gravitar baseline show        # metadata + count
gravitar baseline clear       # remove the snapshot
```

Snapshot lives at `.gravitar/baseline.json` (gitignore it or check it in,
your call). Add `--show-all` to see baselined findings in the output
without failing CI; `--no-baseline` ignores the file for one run.
Formatters are baseline-aware: SARIF results carry `baselineState`, JSON
findings carry `baselined: true`, text renders a `[baselined]` marker.

## Multi-tree projects

Monorepos and plugin architectures ship multiple models-plus-migrations
pairs per checkout — CTFd (core + plugins), Nautobot (core + apps), any
Django monorepo. Gravitar analyzes every declared tree in one run and
aggregates output:

```yaml
# .gravitar.yml
trees:
  - name: plugin_scoring
    models:
      paths: ["plugins.scoring.models"]
    alembic:
      versions_dir: "plugins/scoring/migrations/versions"
```

Flask-Migrate projects without an `alembic.ini` set
`alembic.versions_dir` directly instead of `config` / `script_location`.

## Custom type pins

Projects routinely ship their own column types — `JsonBlob`,
`PasswordHash`, `ExtendedJSON`. Pre-pin them to their canonical type so
Gravitar stops reading them as `unknown`:

```yaml
# .gravitar.yml
types:
  JsonBlob: json
  PasswordHash: "varchar(60)"
```

Applies to both the AST and live-instance sides.

## Live corroboration (optional)

Gravitar never connects to a database by default — that's the whole point. But
some findings are legitimately ambiguous under static analysis alone (an
unrecognized column type, a raw-SQL reference Gravitar's classifier
couldn't place). If you want, you can hand Gravitar a **read-only** connection
and it will corroborate just those specific low-confidence findings against
the real thing:

```bash
gravitar check --live-db-url "postgresql://gravitar_ro:...@host/db"
```

This is corroboration, not a data source: it never replaces the static
model/migration reconstruction, only resolves ambiguity in findings that
reconstruction already produced, one targeted single-column query per finding
— never a schema dump. A finding it touches gets `live_verified: true` and a
`live_db_corroboration` evidence entry; nothing else changes, and without the
flag, output is byte-for-byte identical to not having this feature at all. The
URL itself is never written to disk, logs, or any output artifact.

**Use a read-only database role.** Gravitar only ever runs schema-reflection
queries, but it can't verify the grants on whatever role you hand it — create
a role with `SELECT` on `information_schema`/`pg_catalog` only (no table data
access needed) and use that, not an application or admin credential.

## GitHub Actions

Gravitar is built to run automatically on pull requests. The
copy-paste integration lives in [docs/github-actions.md](docs/github-actions.md); the
short version:

```yaml
- name: Install Gravitar
  run: pip install gravitar

- name: Check for schema drift
  run: gravitar check
```

`gravitar check` exits non-zero when it reports drift. Review its findings on your
repository before making it a required status check; see the guide.

## Exit codes

CI systems depend on these, so they're a stable contract:

| Code | Meaning |
| ---- | ------- |
| `0`  | No drift found (or every finding is baselined) |
| `1`  | Drift found (at least one error-tier *new* finding) |
| `2`  | Configuration error (missing `alembic.ini`, unparseable `.gravitar.yml`, no default models package found) |
| `3`  | Analysis error (a configured models package fails to import or raises on import). Distinct from drift: Gravitar couldn't complete the check |
| `10` | Warnings only, with `--warnings-as-nonzero` set (default exit is `0` if only warnings are present) |
| `11` | Incomplete, when no error-tier drift was found. A migration file could not be parsed and was skipped, a finding is indeterminate, or a migration adds columns Gravitar could not read (each always), or, with `--strict-coverage` set, any revision was not fully resolved |

A migration file that cannot be parsed does not stop the run: the other files are
still analyzed, the file is listed as skipped in the coverage line, and the run
exits `1` if it found drift, otherwise `11`. It never exits `0`. The same holds
for indeterminate findings, and for a migration that adds columns Gravitar
cannot read (for example a loop over values imported from another module):
those columns could exist in the database without being in your models, so the
run is incomplete even when every model column is accounted for. A loop over
literal values is read normally and does not have this effect.

## Documentation

- [docs/configuration.md](docs/configuration.md) — the full `.gravitar.yml` reference
- [docs/github-actions.md](docs/github-actions.md) — the CI integration guide
- [SECURITY.md](SECURITY.md): how to report a vulnerability
- [CONTRIBUTING.md](CONTRIBUTING.md): development setup and pull requests

## Security

`gravitar check` imports your models package (and, for Django, your models and
migration files), which runs their top-level code. Run it only on code you
would also run your test suite on. In GitHub Actions, use the `pull_request`
trigger with read-only permissions; the [GitHub Actions guide](docs/github-actions.md#security-gravitar-runs-your-model-code)
explains why.

To report a vulnerability, follow [SECURITY.md](SECURITY.md). Please do not
open a public issue for security problems.

## License

MIT — see [LICENSE](LICENSE).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Release notes are in
[CHANGELOG.md](CHANGELOG.md).
