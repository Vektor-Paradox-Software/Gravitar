# GitHub Actions integration

This is the copy-paste path to running Gravitar on every pull request. It should
work verbatim in any repository that already has SQLAlchemy
models at a conventional package path (`models/` or `app/models/`) and an
Alembic migration history discoverable from an `alembic.ini`. If your layout
differs, use a `.gravitar.yml` — see [configuration.md](configuration.md).

## 1. Add the workflow file

Create `.github/workflows/gravitar.yml` in your repository with the following
content (also available as a standalone file at
[`examples/github-action.yml`](../examples/github-action.yml)):

```yaml
name: schema drift check

# Use `pull_request`, not `pull_request_target`. Gravitar imports your models
# package, which runs that code. Under `pull_request`, GitHub runs fork PRs
# with a read-only token and no secrets. See docs/github-actions.md.
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  gravitar:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          persist-credentials: false

      - name: Set up Python
        uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
        with:
          python-version: "3.12"

      # Gravitar imports your models package directly (to read SQLAlchemy's
      # metadata), so your project's own dependencies must be installed too,
      # not just Gravitar itself.
      - name: Install project dependencies
        run: pip install -r requirements.txt

      - name: Install Gravitar
        run: pip install gravitar

      - name: Check for schema drift
        run: gravitar check
```

If your project uses `pyproject.toml`/Poetry/uv instead of `requirements.txt`,
replace the "Install project dependencies" step with whatever your project
normally uses to install itself — the only hard requirement is that your models
package is importable by the time `gravitar check` runs.

## 2. Adjust the branch, working directory, and Python version if needed

- Change `branches: [main]` if your default branch is named something else.
- If your models/migrations live in a subdirectory rather than the repo root, add
  `working-directory: your-subdir` to the last step, or pass a path directly:
  `gravitar check your-subdir`.
- Any Python 3.11+ works; match whatever your project already targets.

## 3. Commit and open a pull request

Push the workflow file and open a PR. The `gravitar` check will run automatically.
On a clean repository it exits `0` and the check passes; if the PR introduces
drift, it exits `1` with the specific findings printed in the job log.

## 4. Optional: make it a required status check

Gravitar is an early release and can report findings that are not real drift
(see the README's Known limitations). Run it in report-only mode first and
review what it finds on your repository. If its results are reliable there and
you want it to block merges:

1. Go to **Settings → Branches** in your GitHub repository.
2. Add (or edit) a branch protection rule for your default branch.
3. Under **Require status checks to pass before merging**, add the `gravitar` job.

A PR that fails the check then cannot be merged until the finding is fixed,
baselined, or excluded.

## Security: Gravitar runs your model code

To read SQLAlchemy metadata, Gravitar imports your models package (and, for
Django, your app's models and migration files). Importing a module runs its
top-level code. Treat `gravitar check` like your test suite: it executes code
from the checkout it analyzes.

- Trigger the workflow with `pull_request`. For pull requests from forks,
  GitHub then runs the job with a read-only token and without repository
  secrets.
- Do not run Gravitar under `pull_request_target` or `workflow_run` on code
  from a pull request. Those triggers can expose secrets and a write-scoped
  token to that code.
- Keep `permissions: contents: read` unless a later step needs more.
- Only pass `--live-db-url` in jobs that never run untrusted pull request
  code, and use a read-only database role (see the README).

## Useful flags for CI

- `gravitar check --format json` — machine-readable output if you want to parse
  results in a later step (see [configuration.md](configuration.md) for the JSON
  shape).
- `gravitar check --warnings-as-nonzero` — also fail the build on warning-only
  findings (unrecognized types, raw SQL in migrations) instead of the default of
  only failing on errors.

Color is disabled automatically in CI (Gravitar detects a non-TTY stdout), so
there's no need to pass `--no-color` explicitly, though it's there if you want to
be explicit about it.

## Troubleshooting

- **Exit code 2, "could not import either of ('models', 'app.models')"** — your
  models package has a different name or location. Run `gravitar init` locally
  and set `models.paths` in the generated `.gravitar.yml`.
- **Exit code 3, "cannot import models package":** a package named in
  `models.paths` failed to import, usually because one of your project's own
  dependencies is not installed in the job.
- **Exit code 2, "alembic.ini not found"** — same idea, but for the Alembic side;
  set `alembic.config` or `alembic.script_location`.
- **Exit code 3**: Gravitar couldn't complete the analysis (an exception
  raised while importing your models package). The error message includes the
  file and line where it happened.
- **Exit code 11**: a migration file could not be parsed and was skipped, a
  finding is indeterminate, a migration adds columns Gravitar cannot read (even
  when no finding results), or `--strict-coverage` is set and a revision was not fully resolved. The notes
  in the output name the file and line. A file written for a newer Python
  version than the job uses is a common cause; run the job on that version.

For the full list of failure modes and exit codes, see the "Exit codes"
section of the main [README](../README.md).
