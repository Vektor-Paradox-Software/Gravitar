"""Adversarial tests for .github/scripts/check_release_graph.py.

The checker guards the one property that matters most for a release: PyPI
publishing cannot run unless the full test suite, the security checks and
the artifact build all succeeded. Each test below plants one way of breaking
that property in a copy of the real workflows and asserts the checker
rejects it. The first test asserts the real workflows pass.
"""

from __future__ import annotations

import importlib.util
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "check_release_graph", ROOT / ".github" / "scripts" / "check_release_graph.py"
)
assert _SPEC and _SPEC.loader
checker = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(checker)


def _copy(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / ".github", tmp_path / ".github")
    return tmp_path


def _edit(root: Path, workflow: str, old: str, new: str) -> None:
    path = root / ".github" / "workflows" / workflow
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{workflow}: fixture text not found: {old!r}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


PUBLISH_NEEDS = "  publish:\n"
PUBLISH_IF = (
    "    if: >-\n"
    "      needs.tests.result == 'success' &&\n"
    "      needs.security.result == 'success' &&\n"
    "      needs.build.result == 'success'\n"
)


def test_real_workflows_pass() -> None:
    assert checker.check(ROOT) == []


Mutation = Callable[[Path], None]

MUTATIONS: dict[str, tuple[Mutation, str]] = {
    # The six bypasses established in the round 2 review.
    "build_drops_security": (
        lambda r: _edit(r, "release.yml", "needs: [tests, security]\n", "needs: [tests]\n"),
        "build does not need ['security']",
    ),
    "publish_needs_only_tests": (
        lambda r: _edit(r, "release.yml", "needs: [tests, security, build]", "needs: [tests]"),
        "publish does not directly need",
    ),
    "publish_if_always": (
        lambda r: _edit(r, "release.yml", PUBLISH_IF, "    if: always()\n"),
        "publish if: uses 'always'",
    ),
    "build_step_continue_on_error": (
        lambda r: _edit(
            r,
            "release.yml",
            "      - name: Verify package contents\n",
            "      - name: Verify package contents\n        continue-on-error: true\n",
        ),
        "has continue-on-error",
    ),
    "conditional_test_job": (
        lambda r: _edit(
            r,
            "test.yml",
            "  test:\n    runs-on: ubuntu-latest\n",
            "  test:\n    if: github.event_name != 'push'\n    runs-on: ubuntu-latest\n",
        ),
        "test.yml job test has if:",
    ),
    "bandit_failure_swallowed": (
        lambda r: _edit(
            r,
            "security.yml",
            "bandit -r src --severity-level medium",
            "bandit -r src --severity-level medium || true",
        ),
        "swallows failures with '|| true'",
    ),
    # Further ways to weaken Guard A.
    "publish_if_removed": (
        lambda r: _edit(r, "release.yml", PUBLISH_IF, ""),
        "publish has no explicit if:",
    ),
    "publish_if_drops_build": (
        lambda r: _edit(
            r,
            "release.yml",
            "      needs.security.result == 'success' &&\n      needs.build.result == 'success'\n",
            "      needs.security.result == 'success'\n",
        ),
        "does not require success of ['build']",
    ),
    "publish_if_or": (
        lambda r: _edit(
            r,
            "release.yml",
            "needs.tests.result == 'success' &&",
            "needs.tests.result == 'success' ||",
        ),
        "uses '||'",
    ),
    "publish_if_always_and_checks": (
        lambda r: _edit(
            r,
            "release.yml",
            "      needs.tests.result == 'success' &&\n",
            "      always() && needs.tests.result == 'success' &&\n",
        ),
        "uses 'always'",
    ),
    "publish_if_not_failure": (
        lambda r: _edit(
            r,
            "release.yml",
            "needs.tests.result == 'success'",
            "needs.tests.result != 'failure'",
        ),
        "not a success check",
    ),
    "build_if_always": (
        lambda r: _edit(
            r,
            "release.yml",
            "    needs: [tests, security]\n",
            "    needs: [tests, security]\n    if: always()\n",
        ),
        "job build has if:",
    ),
    "security_step_conditional": (
        lambda r: _edit(
            r,
            "security.yml",
            "      - name: Workflow security (zizmor)\n",
            "      - name: Workflow security (zizmor)\n        if: github.event_name == 'push'\n",
        ),
        "has if:",
    ),
    "oidc_on_build": (
        lambda r: _edit(
            r,
            "release.yml",
            "      contents: read # check out the tagged commit\n    steps:",
            "      contents: read # check out the tagged commit\n      id-token: write\n    steps:",
        ),
        "job build can request an OIDC token",
    ),
    "remote_test_workflow": (
        lambda r: _edit(
            r,
            "release.yml",
            "uses: ./.github/workflows/test.yml",
            "uses: someone/else/.github/workflows/test.yml@main",
        ),
        "non-local workflow",
    ),
    # Artifact integrity (F6).
    "hash_verification_removed": (
        lambda r: _edit(
            r,
            "release.yml",
            "sha256sum --strict --check",
            "true --strict --check",
        ),
        "no step that checks the artifact",
    ),
    "build_hash_output_removed": (
        lambda r: _edit(
            r,
            "release.yml",
            "      sha256: ${{ steps.hashes.outputs.sha256 }}\n",
            "",
        ),
        "build does not expose outputs.sha256",
    ),
    "publish_before_verification": (
        lambda r: _move_publish_before_verify(r),
        "in that order",
    ),
}


def _move_publish_before_verify(root: Path) -> None:
    path = root / ".github" / "workflows" / "release.yml"
    text = path.read_text(encoding="utf-8")
    start = text.index("      - uses: pypa/gh-action-pypi-publish@")
    publish_step = text[start:]
    text = text[:start].rstrip("\n") + "\n"
    marker = "      # Upload exactly what the build job built"
    text = text.replace(marker, publish_step.rstrip("\n") + "\n\n" + marker, 1)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_planted_bypass_is_rejected(name: str, tmp_path: Path) -> None:
    mutate, expected = MUTATIONS[name]
    root = _copy(tmp_path)
    mutate(root)

    problems = checker.check(root)

    assert problems, f"{name}: checker accepted a bypassed workflow"
    assert any(expected in p for p in problems), problems


def test_command_line_exit_codes(tmp_path: Path) -> None:
    assert checker.main(["check_release_graph.py", str(ROOT)]) == 0
    root = _copy(tmp_path)
    MUTATIONS["publish_if_always"][0](root)
    assert checker.main(["check_release_graph.py", str(root)]) == 1
    assert checker.main(["check_release_graph.py", str(tmp_path / "missing")]) == 1


# --- The publish job's hash check, executed (F6) ------------------------------


def _verify_script() -> str:
    release = checker._load(ROOT / ".github" / "workflows" / "release.yml")
    for step in release["jobs"]["publish"]["steps"]:
        if "sha256sum --strict --check" in str(step.get("run", "")):
            return str(step["run"])
    raise AssertionError("no verification step in publish")


def _dist(tmp_path: Path) -> tuple[Path, str]:
    import hashlib

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "gravitar-9.9.9.tar.gz").write_bytes(b"sdist bytes")
    (dist / "gravitar-9.9.9-py3-none-any.whl").write_bytes(b"wheel bytes")
    lines = [
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in sorted(dist.iterdir())
    ]
    return dist, "\n".join(lines) + "\n"


def _run_verify(tmp_path: Path, expected: str) -> int:
    import os
    import subprocess

    env = {**os.environ, "EXPECTED_SHA256": expected, "RUNNER_TEMP": str(tmp_path)}
    return subprocess.run(
        ["bash", "-c", _verify_script()], cwd=tmp_path, env=env, capture_output=True
    ).returncode


def test_matching_artifacts_pass_verification(tmp_path: Path) -> None:
    _, expected = _dist(tmp_path)
    assert _run_verify(tmp_path, expected) == 0


def test_tampered_artifact_blocks_publishing(tmp_path: Path) -> None:
    dist, expected = _dist(tmp_path)
    (dist / "gravitar-9.9.9-py3-none-any.whl").write_bytes(b"substituted wheel")
    assert _run_verify(tmp_path, expected) != 0


def test_extra_artifact_blocks_publishing(tmp_path: Path) -> None:
    dist, expected = _dist(tmp_path)
    (dist / "gravitar-9.9.8.tar.gz").write_bytes(b"older release")
    assert _run_verify(tmp_path, expected) != 0


def test_missing_artifact_blocks_publishing(tmp_path: Path) -> None:
    dist, expected = _dist(tmp_path)
    (dist / "gravitar-9.9.9.tar.gz").unlink()
    assert _run_verify(tmp_path, expected) != 0


@pytest.mark.parametrize("expected", ["", "   \n", "deadbeef  gravitar-9.9.9.tar.gz\n"])
def test_missing_or_short_hash_list_blocks_publishing(tmp_path: Path, expected: str) -> None:
    _dist(tmp_path)
    assert _run_verify(tmp_path, expected) != 0


def test_renamed_artifact_blocks_publishing(tmp_path: Path) -> None:
    dist, expected = _dist(tmp_path)
    (dist / "gravitar-9.9.9.tar.gz").rename(dist / "gravitar-9.9.10.tar.gz")
    assert _run_verify(tmp_path, expected) != 0
