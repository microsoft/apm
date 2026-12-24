"""A relocated user root that is a Windows junction into a package is refused (#7680).

``Path.is_symlink()`` is false for a junction, so ``CLAUDE_CONFIG_DIR`` pointing
through one into a package skipped the package-root refusal and ``uninstall -g``
deleted the bundle's files inside the package. The link gates ask
``path_security.is_user_link``, which counts a junction like a symlink.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.commands.uninstall.local_bundle import _configured_root_into_package

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


def _package_with_a_placed_script(tmp_path: Path) -> tuple[Path, Path]:
    """A package folder holding a script a bundle placed, and that script."""
    package = tmp_path / "pkg"
    script = package / "hooks" / "alpha" / "scripts" / "start.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    return package, script


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions are Windows-only")
def test_a_claude_config_dir_junction_into_a_package_is_refused(tmp_path, monkeypatch) -> None:
    import _winapi

    package, script = _package_with_a_placed_script(tmp_path)
    junction = tmp_path / "claude-link"
    _winapi.CreateJunction(str(package), str(junction))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(junction))

    found = _configured_root_into_package([SimpleNamespace(name="claude")], "alpha", [script])

    assert found is not None
    assert found[0] == junction
    assert found[1].name == "apm.yml"
    assert script.exists()


@pytest.mark.windows_compat
def test_a_name_surrogate_reparse_root_into_a_package_is_refused(tmp_path, monkeypatch) -> None:
    """The same refusal on every OS: the root's ``lstat`` reports a junction's reparse tag."""
    package, script = _package_with_a_placed_script(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(package))
    real_lstat = Path.lstat

    def _lstat(self: Path, *args, **kwargs):
        if self == package:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=0x400, st_reparse_tag=0xA0000003
            )
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _lstat)

    found = _configured_root_into_package([SimpleNamespace(name="claude")], "alpha", [script])

    assert found is not None
    assert found[0] == package
    assert found[1].name == "apm.yml"
    assert script.exists()
