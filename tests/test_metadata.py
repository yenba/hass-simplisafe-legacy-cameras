"""Checks that files which must agree do agree."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / "simplisafe_legacy_cameras"


def test_versions_agree() -> None:
    """pyproject.toml and manifest.json give the same version (DEP-05)."""
    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == manifest["version"]


def test_translations_match_strings() -> None:
    """translations/en.json is the same as strings.json."""
    strings = json.loads((COMPONENT / "strings.json").read_text())
    english = json.loads((COMPONENT / "translations" / "en.json").read_text())
    assert english == strings


def test_tests_cover_the_minimum_home_assistant() -> None:
    """The test package is not older than the minimum in hacs.json."""
    minimum = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    [pin] = [
        dep
        for dep in project["dependency-groups"]["dev"]
        if dep.startswith("pytest-homeassistant==")
    ]
    tested = pin.removeprefix("pytest-homeassistant==")

    def as_tuple(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split(".")[:3])

    assert as_tuple(tested) >= as_tuple(minimum)
