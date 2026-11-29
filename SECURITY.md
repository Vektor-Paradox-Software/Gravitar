# Security policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| 0.1.x   | Yes       |

## Reporting a vulnerability

Please report security problems privately through GitHub's private
vulnerability reporting:
[Report a vulnerability](https://github.com/Vektor-Paradox-Software/Gravitar/security/advisories/new).

Do not open a public issue, discussion, or pull request for a security
problem.

Include the Gravitar version, how you ran it, and the smallest example that
shows the problem. We will acknowledge your report, keep you informed while we
investigate, and credit you in the release notes if you would like.

## Security model

Know these properties when deciding where to run Gravitar:

- `gravitar check` imports the models package it is configured to analyze. For
  Django projects it also imports the app's models and migration files.
  Importing a module runs its code, so running Gravitar on a checkout is
  equivalent to running code from that checkout.
- Alembic migration files are read as source code and are not executed.
- Gravitar's own code opens no network connections, with one exception: the optional
  `--live-db-url` flag connects to the database you give it. Use a read-only
  role for that connection.
- The feedback store (`.gravitar/feedback.sqlite`) and baseline file
  (`.gravitar/baseline.json`) are local files and are never uploaded.

For CI guidance, see the security section of
[docs/github-actions.md](docs/github-actions.md#security-gravitar-runs-your-model-code).
