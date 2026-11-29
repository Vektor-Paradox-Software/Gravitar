"""Fail if a built sdist or wheel contains anything outside the expected layout.

Usage: python .github/scripts/check_dist.py DIST_DIR

Checks every file in the sdist and wheel against an allowlist of top-level
paths, a denylist of path patterns (virtual environments, caches, keys,
environment files), a size ceiling, and high-confidence credential patterns.
"""

from __future__ import annotations

import re
import sys
import tarfile
import zipfile
from pathlib import Path

# Mirrors [tool.hatch.build.targets.sdist] only-include in pyproject.toml,
# plus the files the build backend always adds.
SDIST_ALLOWED_TOP = {
    "src",
    "tests",
    "docs",
    "examples",
    "benchmarks",
    "scripts",
    ".gravitar.yml.example",
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "pyproject.toml",
    "PKG-INFO",
    ".gitignore",
}
WHEEL_ALLOWED_TOP_RE = re.compile(r"^(gravitar/|gravitar-[0-9][^/]*\.dist-info/)")

DENIED_PATH_RE = re.compile(
    r"(^|/)(\.?venv[^/]*|\.pypi-venv|site-packages|__pycache__|\.git|\.env(\..*)?"
    r"|\.pypirc|\.netrc|id_rsa[^/]*|[^/]*\.(pem|key|p12|pfx|pyc|pyo|sqlite3?|db))(/|$)"
)
MAX_SDIST_BYTES = 2_000_000
MAX_WHEEL_BYTES = 1_000_000

SECRET_RE = re.compile(
    rb"(pypi-AgE[A-Za-z0-9_-]{20,}"
    rb"|gh[pousr]_[A-Za-z0-9]{30,}"
    rb"|github_pat_[A-Za-z0-9_]{30,}"
    rb"|AKIA[0-9A-Z]{16}"
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    rb"|xox[abprs]-[A-Za-z0-9-]{10,}"
    rb"|[A-Za-z]:\\\\Users\\\\)"
)


def _sdist_root(path: Path) -> str:
    """The one directory every sdist member must sit under:
    ``<name>-<version>`` from the archive's own file name."""
    return path.name.removesuffix(".tar.gz")


def check_sdist(path: Path) -> list[str]:
    problems: list[str] = []
    if path.stat().st_size > MAX_SDIST_BYTES:
        problems.append(f"{path.name}: {path.stat().st_size} bytes exceeds {MAX_SDIST_BYTES}")
    root = _sdist_root(path)
    with tarfile.open(path) as tar:
        for member in tar.getmembers():
            name = member.name
            parts = name.split("/")
            if name.startswith("/") or ".." in parts:
                problems.append(f"{path.name}: unsafe path {name}")
                continue
            if not (member.isfile() or member.isdir()):
                problems.append(f"{path.name}: link or special file {name}")
                continue
            if parts[0] != root:
                # A file or directory beside the project directory instead
                # of inside it. Never skipped: it would be extracted too.
                problems.append(f"{path.name}: unexpected root-level entry {name}")
                if DENIED_PATH_RE.search(name):
                    problems.append(f"{path.name}: denied path {name}")
                continue
            rel = "/".join(p for p in parts[1:] if p)
            if not rel:
                if not member.isdir():
                    problems.append(
                        f"{path.name}: {name} is a file, expected the project directory"
                    )
                continue  # the project directory itself
            if parts[1] not in SDIST_ALLOWED_TOP:
                problems.append(f"{path.name}: unexpected top-level entry {rel}")
            if DENIED_PATH_RE.search(rel):
                problems.append(f"{path.name}: denied path {rel}")
            if member.isfile():
                handle = tar.extractfile(member)
                if handle is not None and SECRET_RE.search(handle.read()):
                    problems.append(f"{path.name}: credential pattern in {rel}")
    return problems


def check_wheel(path: Path) -> list[str]:
    problems: list[str] = []
    if path.stat().st_size > MAX_WHEEL_BYTES:
        problems.append(f"{path.name}: {path.stat().st_size} bytes exceeds {MAX_WHEEL_BYTES}")
    with zipfile.ZipFile(path) as whl:
        for name in whl.namelist():
            if not WHEEL_ALLOWED_TOP_RE.match(name):
                problems.append(f"{path.name}: unexpected entry {name}")
            if DENIED_PATH_RE.search(name):
                problems.append(f"{path.name}: denied path {name}")
            if not name.endswith("/") and SECRET_RE.search(whl.read(name)):
                problems.append(f"{path.name}: credential pattern in {name}")
    return problems


def main(dist_dir: str) -> int:
    root = Path(dist_dir)
    sdists = sorted(root.glob("*.tar.gz"))
    wheels = sorted(root.glob("*.whl"))
    problems: list[str] = []
    if len(sdists) != 1 or len(wheels) != 1:
        problems.append(f"expected one sdist and one wheel, found {len(sdists)} and {len(wheels)}")
    for sdist in sdists:
        problems += check_sdist(sdist)
    for wheel in wheels:
        problems += check_wheel(wheel)
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print(f"package contents OK: {[p.name for p in sdists + wheels]}")
    return 1 if problems else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
