"""Uninstall's readers after its apm.yml write see the new manifest, not a memo.

``APMPackage.from_apm_yml`` memoizes by path. ``apm uninstall`` rewrites apm.yml
and then reads it again (survivor gating, integration sync, skill-winner order);
each of those reads must return the package the file now declares.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.models.apm_package import APMPackage

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-post-uninstall-dependency-reachability"),
]


def _write_local_package(root: Path, name: str) -> None:
    skill = root / ".apm" / "skills" / name
    skill.mkdir(parents=True)
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="ascii")
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} skill\n---\n\n{name}\n", encoding="ascii"
    )


def _declared(manifest: bytes) -> int:
    data = yaml.safe_load(manifest) or {}
    return len(((data.get("dependencies") or {}).get("apm")) or [])


def test_every_read_after_uninstall_writes_apm_yml_sees_the_new_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    for name in ("pkg-a", "pkg-b"):
        _write_local_package(tmp_path / name, name)
    project = tmp_path / "app"
    project.mkdir()
    manifest = project / "apm.yml"
    manifest.write_text(
        "name: app\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ../pkg-a\n    - path: ../pkg-b\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    runner = CliRunner()
    install = runner.invoke(cli, ["install"])
    assert install.exit_code == 0, install.output

    uninstall = runner.invoke(cli, ["uninstall", "../pkg-a"])
    assert uninstall.exit_code == 0, uninstall.output
    assert _declared(manifest.read_bytes()) == 1
    # The process's view of apm.yml after the command is the file it wrote, not
    # the package parsed before the write.
    package = APMPackage.from_apm_yml(manifest)
    assert [dep.get_unique_key() for dep in package.get_apm_dependencies()] == ["../pkg-b"]
