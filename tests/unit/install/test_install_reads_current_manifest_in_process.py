"""Repeated installs in one Python process read the current apm.yml (#5846).

An embedding that calls ``apm install`` more than once in one process must see
each command's own manifests: the process-wide ``apm.yml`` parse cache
(``models/apm_package.py``) must not answer a later install with a package an
earlier install parsed. Each cell edits a manifest between two in-process
installs, through both install entries: a bare ``apm install`` (the fast path)
and an install with options (the full command).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml, load_yaml_str
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-apm-package-manifest-construction"),
]

_ENTRIES = {
    "fast-path": ("install",),
    "full-command": ("install", "--target", "copilot", "--no-policy"),
}


@pytest.fixture(params=sorted(_ENTRIES))
def install_argv(request: pytest.FixtureRequest) -> tuple[str, ...]:
    return _ENTRIES[request.param]


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A work root under an isolated home: HOME, XDG_CONFIG_HOME and APM_HOME."""
    home = tmp_path / "home"
    for path in (home / ".config", home / ".apm"):
        path.mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    from apm_cli.utils.version_checker import get_update_cache_path

    # A fresh daily marker under this HOME: no install here reaches release metadata.
    get_update_cache_path().write_text("", encoding="utf-8")
    root = tmp_path / "work"
    root.mkdir()
    return root


def _install(project: Path, argv: tuple[str, ...], monkeypatch: pytest.MonkeyPatch) -> None:
    """One ``apm install`` in this process, as an embedding calls it."""
    from apm_cli.cli import cli

    monkeypatch.chdir(project)
    cli.main(list(argv), prog_name="apm", standalone_mode=False)


def _skill_package(work: Path, name: str) -> None:
    factory = LocalPackageFactory(work)
    package = factory.create(name, version="1.0.0")
    factory.add_skill(
        package, name, f"---\nname: {name}\ndescription: Skill {name}\n---\n# {name}\n"
    )


def _project(work: Path, dependencies: list[str] | None = None) -> Path:
    project = work / "project"
    project.mkdir()
    manifest: dict[str, object] = {"name": "project", "version": "1.0.0", "targets": ["copilot"]}
    if dependencies:
        manifest["dependencies"] = {"apm": dependencies}
    dump_yaml(manifest, project / "apm.yml")
    return project


def _set_dependencies(project: Path, dependencies: list[str]) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["dependencies"] = {"apm": dependencies}
    dump_yaml(manifest, project / "apm.yml")


def test_a_dependency_added_between_two_installs_in_one_process_deploys(
    work: Path, install_argv: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill_package(work, "pkg-b")
    project = _project(work)
    _install(project, install_argv, monkeypatch)
    assert not (project / ".agents/skills/pkg-b").exists()

    _set_dependencies(project, ["../pkg-b"])
    _install(project, install_argv, monkeypatch)

    assert (project / ".agents/skills/pkg-b/SKILL.md").is_file()
    assert "../pkg-b" in (project / "apm.lock.yaml").read_text(encoding="utf-8")


def test_a_same_size_edit_in_the_same_second_is_read(
    work: Path, install_argv: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``../pkg-b`` becomes ``../pkg-c``: the same size, with no wait between the installs."""
    for name in ("pkg-b", "pkg-c"):
        _skill_package(work, name)
    project = _project(work, ["../pkg-b"])
    _install(project, install_argv, monkeypatch)
    before = (project / "apm.yml").stat()

    _set_dependencies(project, ["../pkg-c"])
    # Same size and the same mtime: nothing but the bytes tells the two manifests apart.
    os.utime(project / "apm.yml", ns=(before.st_atime_ns, before.st_mtime_ns))
    after = (project / "apm.yml").stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    _install(project, install_argv, monkeypatch)

    assert (project / ".agents/skills/pkg-c/SKILL.md").is_file()
    assert not (project / ".agents/skills/pkg-b").exists()


def test_a_local_plugins_new_version_reaches_the_lock_in_one_process(
    work: Path, install_argv: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin = work / "np00"
    skill = plugin / "skills" / "np00-s0"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: np00-s0\ndescription: Plugin skill\n---\n# np00\n", encoding="utf-8"
    )
    (plugin / ".claude-plugin").mkdir()
    manifest = plugin / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({"name": "np00", "version": "1.0.0"}), encoding="utf-8")
    project = _project(work, ["../np00"])
    _install(project, install_argv, monkeypatch)

    manifest.write_text(json.dumps({"name": "np00", "version": "2.0.0"}), encoding="utf-8")
    _install(project, install_argv, monkeypatch)

    lock = load_yaml_str((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    versions = [
        row.get("version") for row in lock["dependencies"] if row.get("local_path") == "../np00"
    ]
    assert versions == ["2.0.0"]
