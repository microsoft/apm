"""survivor_recorded_files: the survivor's files a rebuild may treat as its own."""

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


def test_only_recorded_files_still_holding_the_recorded_bytes_are_the_survivors(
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

    assert BaseIntegrator.survivor_recorded_files(lock, "kit", tmp_path) == {
        ".github/hooks/kit.json"
    }


def test_no_lock_row_means_no_managed_set(tmp_path: Path) -> None:
    assert BaseIntegrator.survivor_recorded_files(_lock({}), "kit", tmp_path) is None
    assert BaseIntegrator.survivor_recorded_files(_lock({}), "other", tmp_path) is None
    assert BaseIntegrator.survivor_recorded_files(None, "kit", tmp_path) is None
