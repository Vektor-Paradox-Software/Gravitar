"""Check that release.yml cannot publish unless tests, security and build all
succeeded.

Run from the repository root (CI does this in security.yml):

    python .github/scripts/check_release_graph.py [REPO_ROOT]

Exit 0 when every rule holds, 1 with one line per violation otherwise.

GitHub Actions rules this relies on:

- A job's ``if:`` that uses no status function (``success()``,
  ``always()``, ``failure()``, ``cancelled()``) is evaluated as
  ``success() && (<if>)``. ``success()`` is true only when every job in the
  ``needs`` chain finished with result "success"; a failed, cancelled or
  skipped dependency makes the job skip, and the skip propagates.
- A reusable-workflow caller job succeeds only if every job in the called
  workflow succeeds. A called job skipped by its own ``if:`` counts as a
  success, so called workflows must not have conditional jobs or steps.
- ``continue-on-error: true`` turns a failure into a success.

Rules enforced:

1. ``publish`` lists ``tests``, ``security`` and ``build`` directly in
   ``needs``, and ``build`` needs ``tests`` and ``security``.
2. ``publish`` has an ``if:`` made only of
   ``needs.<job>.result == 'success'`` terms joined by ``&&``, covering all
   three jobs. So even a future ``always()`` cannot let it run after a
   failure, and the explicit checks are present for review.
3. No other job in the chain has an ``if:``.
4. Nothing in the chain, or in the workflows it calls, uses
   ``continue-on-error``, a step-level ``if:``, or shell that swallows
   failures (``|| true``, ``|| :``, ``set +e``, ``exit 0``).
5. Called workflows are local, declare ``workflow_call``, and have no
   job-level ``if:``.
6. Workflow-level permissions are empty and only ``publish`` can request an
   OIDC token (``id-token: write``).
7. Artifact integrity: ``build`` exposes the SHA-256 list of what it built
   as a job output, and in ``publish`` the steps run in this order:
   download the artifact, verify it against that output with
   ``sha256sum --strict --check``, then the PyPI publish action, last.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

REQUIRED = ("tests", "security", "build")
BUILD_REQUIRES = ("tests", "security")
SWALLOW_PATTERNS = ("|| true", "||true", "|| :", "set +e", "exit 0")
STATUS_FUNCTIONS = ("always(", "failure(", "cancelled(", "success(", "!")
PYPI_ACTION = "pypa/gh-action-pypi-publish@"
DOWNLOAD_ACTION = "actions/download-artifact@"
HASH_OUTPUT = "needs.build.outputs.sha256"
_RESULT_TERM = re.compile(r"needs\.([A-Za-z0-9_-]+)\.result\s*==\s*'success'")


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a workflow mapping")
    if True in data:  # YAML 1.1 reads the bare key `on` as true
        data["on"] = data.pop(True)
    return data


def _needs(job: dict[str, Any]) -> list[str]:
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else list(value)


def _closure(jobs: dict[str, Any], name: str) -> set[str]:
    seen: set[str] = set()
    stack = list(_needs(jobs[name]))
    while stack:
        current = stack.pop()
        if current in seen or current not in jobs:
            continue
        seen.add(current)
        stack.extend(_needs(jobs[current]))
    return seen


def _strip_expression(condition: str) -> str:
    text = condition.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    return " ".join(text.split())


def _check_publish_condition(job: dict[str, Any], problems: list[str]) -> None:
    if "if" not in job:
        problems.append("publish has no explicit if: requiring each needed result to be success")
        return
    condition = _strip_expression(str(job["if"]))
    if "||" in condition:
        problems.append(f"publish if: uses '||': {condition!r}")
    for function in STATUS_FUNCTIONS:
        if function in condition:
            problems.append(f"publish if: uses {function.rstrip('(')!r}: {condition!r}")
    terms = [term.strip().strip("()").strip() for term in condition.split("&&")]
    covered: set[str] = set()
    for term in terms:
        match = _RESULT_TERM.fullmatch(term)
        if not match:
            problems.append(f"publish if: has a term that is not a success check: {term!r}")
            continue
        covered.add(match.group(1))
    missing = set(REQUIRED) - covered
    if missing:
        problems.append(f"publish if: does not require success of {sorted(missing)}")


def _check_steps(where: str, steps: list[dict[str, Any]], problems: list[str]) -> None:
    for index, step in enumerate(steps):
        label = f"{where} step {index + 1} ({step.get('name') or step.get('uses') or 'run'})"
        if step.get("continue-on-error"):
            problems.append(f"{label} has continue-on-error")
        if "if" in step:
            problems.append(f"{label} has if: {step['if']!r}")
        run = str(step.get("run", ""))
        for pattern in SWALLOW_PATTERNS:
            if pattern in run:
                problems.append(f"{label} run swallows failures with {pattern!r}")


def _check_artifact_integrity(jobs: dict[str, Any], problems: list[str]) -> None:
    outputs = jobs["build"].get("outputs") or {}
    if "steps.hashes.outputs.sha256" not in str(outputs.get("sha256", "")):
        problems.append("build does not expose outputs.sha256 from its hashes step")
    build_ids = {step.get("id") for step in jobs["build"].get("steps") or []}
    if "hashes" not in build_ids:
        problems.append("build has no step with id: hashes")

    steps = jobs["publish"].get("steps") or []

    def first(predicate: Callable[[dict[str, Any]], bool]) -> int | None:
        return next((i for i, step in enumerate(steps) if predicate(step)), None)

    download = first(lambda st: str(st.get("uses", "")).startswith(DOWNLOAD_ACTION))
    verify = first(
        lambda st: (
            HASH_OUTPUT in str(st.get("env", ""))
            and "sha256sum --strict --check" in str(st.get("run", ""))
        )
    )
    publish = first(lambda st: str(st.get("uses", "")).startswith(PYPI_ACTION))
    if download is None:
        problems.append("publish does not download the build artifact")
    if verify is None:
        problems.append(f"publish has no step that checks the artifact against {HASH_OUTPUT}")
    if publish is None:
        problems.append("publish has no PyPI publish step")
    if None in (download, verify, publish):
        return
    assert download is not None and verify is not None and publish is not None
    if not download < verify < publish:
        problems.append("publish must download, then verify hashes, then publish, in that order")
    if publish != len(steps) - 1:
        problems.append("the PyPI publish step must be the last step of publish")


def check(root: Path) -> list[str]:
    workflows = root / ".github" / "workflows"
    release = _load(workflows / "release.yml")
    jobs: dict[str, Any] = release.get("jobs") or {}
    problems: list[str] = []

    for name in (*REQUIRED, "publish"):
        if name not in jobs:
            problems.append(f"release.yml has no {name!r} job")
    if problems:
        return problems

    publish = jobs["publish"]
    direct = set(_needs(publish))
    if not set(REQUIRED) <= direct:
        problems.append(f"publish does not directly need {sorted(set(REQUIRED) - direct)}")
    build_needs = set(_needs(jobs["build"]))
    if not set(BUILD_REQUIRES) <= build_needs:
        problems.append(f"build does not need {sorted(set(BUILD_REQUIRES) - build_needs)}")
    chain = _closure(jobs, "publish")
    _check_publish_condition(publish, problems)
    _check_artifact_integrity(jobs, problems)

    for name in sorted(chain | {"publish"}):
        job = jobs[name]
        if name != "publish" and "if" in job:
            problems.append(f"job {name} has if: {job['if']!r}")
        if job.get("continue-on-error"):
            problems.append(f"job {name} has continue-on-error")
        _check_steps(f"job {name}", job.get("steps") or [], problems)
        uses = job.get("uses")
        if not uses:
            continue
        if not str(uses).startswith("./.github/workflows/"):
            problems.append(f"job {name} calls a non-local workflow: {uses}")
            continue
        called = _load(root / str(uses).removeprefix("./"))
        triggers = called.get("on") or {}
        if not isinstance(triggers, dict) or "workflow_call" not in triggers:
            problems.append(f"{uses} does not declare workflow_call")
        for called_name, called_job in (called.get("jobs") or {}).items():
            where = f"{uses} job {called_name}"
            if "if" in called_job:
                problems.append(f"{where} has if: (a skipped job counts as success)")
            if called_job.get("continue-on-error"):
                problems.append(f"{where} has continue-on-error")
            _check_steps(where, called_job.get("steps") or [], problems)

    if release.get("permissions") != {}:
        problems.append("release.yml workflow-level permissions are not {}")
    for name, job in jobs.items():
        permissions = job.get("permissions") or {}
        if isinstance(permissions, dict) and permissions.get("id-token") == "write":
            if name != "publish":
                problems.append(f"job {name} can request an OIDC token")
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".")
    try:
        problems = check(root)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"check_release_graph: cannot read workflows: {exc}")
        return 1
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        print(f"check_release_graph: {len(problems)} problem(s)")
        return 1
    print("check_release_graph: publish requires tests, security and build to succeed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
