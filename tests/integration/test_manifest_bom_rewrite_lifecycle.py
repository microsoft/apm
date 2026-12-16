"""Installed-CLI apm.yml rewrites keep a leading UTF-8 byte order mark.

A manifest saved by an editor with a BOM is valid input. When ``apm install
<pkg>`` adds the dependency, or ``apm uninstall <pkg>`` removes it, the
rewrite changes only APM's entry: the BOM stays, and the rest of the bytes
equal the same rewrite of the BOM-free manifest. A manifest without a BOM
never gains one.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

BOM = b"\xef\xbb\xbf"
_MANIFEST = b"name: proj\nversion: 1.0.0\ntargets: [claude]\n"
_PACKAGE = "./pkgs/x"


class _World:
    def __init__(self, root: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(root, base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.project = isolated.work_root / "proj"
        package = self.project / "pkgs" / "x"
        (package / ".apm" / "instructions").mkdir(parents=True)
        (package / "apm.yml").write_text("name: x\nversion: 1.0.0\n", encoding="utf-8")
        (package / ".apm" / "instructions" / "x.instructions.md").write_text(
            "---\napplyTo: '**'\n---\nUse clear names.\n", encoding="utf-8"
        )
        self.manifest = self.project / "apm.yml"
        self.binary = str(apm_binary_path)

    def apm(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, *args],
            cwd=self.project,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )


def _evidence(result: subprocess.CompletedProcess[str]) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _rewrites(tmp_path: Path, apm_binary_path: Path, prefix: bytes) -> tuple[_World, list[bytes]]:
    """The world, and its apm.yml bytes after install <pkg>, a repeat install and uninstall."""
    world = _World(tmp_path / ("bom" if prefix else "plain"), apm_binary_path)
    world.manifest.write_bytes(prefix + _MANIFEST)
    snapshots = []
    for args in (("install", _PACKAGE), ("install", _PACKAGE), ("uninstall", _PACKAGE)):
        result = world.apm(*args)
        assert result.returncode == 0, _evidence(result)
        snapshots.append(world.manifest.read_bytes())
    return world, snapshots


def test_install_and_uninstall_keep_the_manifest_bom(tmp_path: Path, apm_binary_path: Path) -> None:
    world, (installed, repeated, uninstalled) = _rewrites(tmp_path, apm_binary_path, BOM)
    plain, (plain_installed, plain_repeated, plain_uninstalled) = _rewrites(
        tmp_path, apm_binary_path, b""
    )

    assert world.manifest.read_bytes() == uninstalled
    assert plain.manifest.read_bytes() == plain_uninstalled
    assert installed.startswith(BOM), installed[:16]
    assert _PACKAGE.encode() in installed
    assert installed == BOM + plain_installed
    assert repeated == installed
    assert uninstalled.startswith(BOM), uninstalled[:16]
    assert _PACKAGE.encode() not in uninstalled
    assert uninstalled == BOM + plain_uninstalled
    # Control: a manifest without a BOM never gains one.
    assert not plain_installed.startswith(BOM) and plain_repeated == plain_installed
    assert not plain_uninstalled.startswith(BOM)


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_every_manifest_rewrite_writes_lf_so_commands_never_churn_it(
    tmp_path: Path, apm_binary_path: Path, newline: bytes
) -> None:
    """#2624: install and uninstall write LF on every OS, so the bytes never flip."""
    world = _World(tmp_path / "eol", apm_binary_path)
    world.manifest.write_bytes(_MANIFEST.replace(b"\n", newline))
    snapshots = []
    for args in (("install", _PACKAGE), ("install", _PACKAGE), ("uninstall", _PACKAGE)):
        result = world.apm(*args)
        assert result.returncode == 0, _evidence(result)
        snapshots.append(world.manifest.read_bytes())
    installed, repeated, uninstalled = snapshots

    assert b"\r" not in installed, installed
    assert repeated == installed
    assert _PACKAGE.encode() in installed
    assert b"\r" not in uninstalled, uninstalled
    assert _PACKAGE.encode() not in uninstalled
