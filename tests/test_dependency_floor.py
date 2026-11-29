"""The supported dependency floor is declared once and tested.

SQLAlchemy 2.0.0 cannot evaluate some ``Mapped[Literal[...]]`` annotations
that later 2.0.x releases handle, so 2.0.1 is the lowest supported version.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _floors_from_pyproject() -> dict[str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    floors: dict[str, str] = {}
    for requirement in project["dependencies"]:
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)>=([0-9][0-9.]*)", requirement.replace(" ", ""))
        assert match, f"dependency without a plain >= floor: {requirement}"
        floors[match.group(1).lower()] = match.group(2)
    return floors


def _pins_from_constraints() -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in (ROOT / "tests" / "constraints-minimum.txt").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, version = line.split("==")
            pins[name.lower()] = version
    return pins


def test_sqlalchemy_floor_is_2_0_1() -> None:
    assert _floors_from_pyproject()["sqlalchemy"] == "2.0.1"


def test_minimum_constraints_match_pyproject_floors() -> None:
    floors = _floors_from_pyproject()
    pins = {name: version for name, version in _pins_from_constraints().items()}
    # constraints may spell a floor with an extra ".0" (6.0 vs 6.0.0)
    assert pins.keys() == floors.keys()
    for name, floor in floors.items():
        assert pins[name].split(".")[: len(floor.split("."))] == floor.split("."), name
