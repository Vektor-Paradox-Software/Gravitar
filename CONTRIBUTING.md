# Contributing to Gravitar

Issues and pull requests are welcome. For anything larger than a small fix,
please open an issue first so we can agree on the approach.

Security problems should be reported privately; see [SECURITY.md](SECURITY.md).

## Development setup

Gravitar supports Python 3.11, 3.12, and 3.13.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Checks

Pull requests must pass the same checks CI runs:

```bash
ruff check .
ruff format --check .
mypy src/gravitar
pytest tests/ --cov=gravitar --cov-fail-under=90
```

Golden output files have their own update rules; read
[docs/golden-regeneration.md](docs/golden-regeneration.md) before changing one.

## Pull requests

- Keep each pull request to one change, with tests for new behavior.
- Add a line under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for any
  user-visible change.
- By contributing, you agree that your contribution is licensed under the
  project's [MIT License](LICENSE).
