"""BaseIntegrator.survivor_ownership: a survivor's rebuild owns only its intact files."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.integration.base_integrator import BaseIntegrator

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("ascii")).hexdigest()


def _lock(hashes: dict[str, str]) -> SimpleNamespace:
    locked = SimpleNamespace(deployed_file_hashes=hashes)
    return SimpleNamespace(get_dependency=lambda key: locked if key == "kit" else None)


def test_inside_the_scope_only_files_holding_the_recorded_bytes_are_the_survivors(
    tmp_path: Path,
) -> None:
    hooks = tmp_path / ".github" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "kit.json").write_text("{}\n", encoding="ascii")
    (hooks / "edited.json").write_text("mine\n", encoding="ascii")
    lock = _lock(
        {
            ".github/hooks/kit.json": _digest("{}\n"),
            ".github/hooks/edited.json": _digest("{}\n"),
            ".github/hooks/missing.json": _digest("{}\n"),
        }
    )

    with BaseIntegrator.survivor_ownership(lock, "kit", tmp_path):
        owned = {
            path: BaseIntegrator.survivor_owns(path)
            for path in (
                ".github/hooks/kit.json",
                ".github/hooks/edited.json",
                ".github/hooks/missing.json",
                ".github/hooks/unrecorded.json",
            )
        }
    assert owned == {
        ".github/hooks/kit.json": True,
        ".github/hooks/edited.json": False,
        ".github/hooks/missing.json": False,
        ".github/hooks/unrecorded.json": False,
    }
    assert BaseIntegrator.survivor_owns(".github/hooks/kit.json") is False


def test_a_survivor_with_no_lock_row_owns_nothing(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("{}\n", encoding="ascii")
    for lock, key in ((_lock({}), "kit"), (_lock({"f": _digest("{}\n")}), "other"), (None, "kit")):
        with BaseIntegrator.survivor_ownership(lock, key, tmp_path):
            assert BaseIntegrator.survivor_owns("f") is False
