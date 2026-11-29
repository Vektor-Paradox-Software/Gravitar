"""Regression tests for .github/scripts/check_dist.py (release blocker F3).

check_dist used to skip any sdist member that was not inside a project
directory, so a stray file or directory at the archive root passed. Each
test builds a small archive and asserts what the checker reports.
"""

from __future__ import annotations

import importlib.util
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "check_dist", ROOT / ".github" / "scripts" / "check_dist.py"
)
assert _SPEC and _SPEC.loader
check_dist = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_dist)

PROJECT = "gravitar-9.9.9"
GOOD_FILES = {
    f"{PROJECT}/PKG-INFO": b"Metadata-Version: 2.4\n",
    f"{PROJECT}/pyproject.toml": b"[project]\n",
    f"{PROJECT}/src/gravitar/__init__.py": b'__version__ = "9.9.9"\n',
    f"{PROJECT}/README.md": b"# Gravitar\n",
}


def _sdist(
    tmp_path: Path,
    files: dict[str, bytes],
    dirs: tuple[str, ...] = (PROJECT, f"{PROJECT}/src"),
    symlinks: tuple[tuple[str, str], ...] = (),
) -> Path:
    path = tmp_path / f"{PROJECT}.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name in dirs:
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in symlinks:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return path


def test_legitimate_sdist_passes(tmp_path: Path) -> None:
    assert check_dist.check_sdist(_sdist(tmp_path, GOOD_FILES)) == []


def test_sdist_without_directory_entries_passes(tmp_path: Path) -> None:
    assert check_dist.check_sdist(_sdist(tmp_path, GOOD_FILES, dirs=())) == []


@pytest.mark.parametrize("name", ["stray.txt", "notes.md", "setup.py"])
def test_root_level_file_is_rejected(tmp_path: Path, name: str) -> None:
    problems = check_dist.check_sdist(_sdist(tmp_path, {**GOOD_FILES, name: b"x"}))

    assert any("unexpected root-level entry" in p and name in p for p in problems), problems


def test_root_level_directory_is_rejected(tmp_path: Path) -> None:
    sdist = _sdist(
        tmp_path,
        {**GOOD_FILES, "other/file.py": b"x"},
        dirs=(PROJECT, "other"),
    )

    problems = check_dist.check_sdist(sdist)

    assert any("root-level entry other" in p for p in problems), problems
    assert any("root-level entry other/file.py" in p for p in problems), problems


@pytest.mark.parametrize(
    "name",
    [".env", ".pypirc", "id_rsa", "secrets.pem", ".venv/bin/python", ".pypi-venv/x"],
)
def test_root_level_denied_pattern_is_reported_as_denied(tmp_path: Path, name: str) -> None:
    problems = check_dist.check_sdist(_sdist(tmp_path, {**GOOD_FILES, name: b"x"}))

    assert any("unexpected root-level entry" in p for p in problems), problems
    assert any("denied path" in p for p in problems), problems


def test_project_directory_as_a_file_is_rejected(tmp_path: Path) -> None:
    sdist = _sdist(tmp_path, {PROJECT: b"x", **GOOD_FILES}, dirs=())

    assert any("expected the project directory" in p for p in check_dist.check_sdist(sdist))


@pytest.mark.parametrize("name", [f"{PROJECT}/../escape.txt", "/etc/passwd"])
def test_unsafe_paths_are_rejected(tmp_path: Path, name: str) -> None:
    problems = check_dist.check_sdist(_sdist(tmp_path, {**GOOD_FILES, name: b"x"}))

    assert any("unsafe path" in p for p in problems), problems


def test_links_are_rejected(tmp_path: Path) -> None:
    sdist = _sdist(tmp_path, GOOD_FILES, symlinks=((f"{PROJECT}/README.rst", "/etc/passwd"),))

    assert any("link or special file" in p for p in check_dist.check_sdist(sdist))


def test_existing_checks_still_apply_inside_the_project(tmp_path: Path) -> None:
    sdist = _sdist(
        tmp_path,
        {
            **GOOD_FILES,
            f"{PROJECT}/.pypi-venv/pyvenv.cfg": b"home = x\n",
            f"{PROJECT}/internal/plan.md": b"x",
            f"{PROJECT}/src/gravitar/token.txt": b"pypi-AgE" + b"A" * 40,
        },
    )

    problems = check_dist.check_sdist(sdist)

    assert any("denied path .pypi-venv" in p for p in problems), problems
    assert any("unexpected top-level entry internal/plan.md" in p for p in problems), problems
    assert any("credential pattern in src/gravitar/token.txt" in p for p in problems), problems


def test_wheel_root_level_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "gravitar-9.9.9-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as whl:
        whl.writestr("gravitar/__init__.py", "")
        whl.writestr("gravitar-9.9.9.dist-info/METADATA", "")
        whl.writestr("stray.txt", "x")

    problems = check_dist.check_wheel(path)

    assert problems == [f"{path.name}: unexpected entry stray.txt"], problems
