"""apm profile apply never deletes or overwrites a live or unread file (#6358).

An OSError injected at ``os.scandir`` (the os boundary, no owner patched)
makes a source or destination folder incompletely listed; apply refuses
before any write and the deployed copy keeps its bytes. A case-only rename
of a source member keeps the member on a case-insensitive filesystem
(Windows, macOS), adopting the new spelling.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-personal-skill-selection"),
]

_DEST = ".claude/skills/my-a"


def _skill(name: str, text: str) -> str:
    return f"---\nname: {name}\ndescription: {text}.\n---\n{text}\n"


def _package(root: Path, name: str, skill: str, refs: bool = False) -> Path:
    pkg = root / name
    folder = pkg / ".apm" / "skills" / skill
    folder.mkdir(parents=True)
    (pkg / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="ascii")
    (folder / "SKILL.md").write_text(_skill(skill, skill.upper()), encoding="ascii")
    if refs:
        (folder / "refs").mkdir()
        (folder / "refs" / "notes.md").write_text("notes v1\n", encoding="ascii")
    return pkg


def _apm(*args: str):
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


@pytest.fixture
def applied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A team-installed git checkout with profile mine-a applied; (project, source skill)."""
    home = tmp_path / "home"
    home.mkdir()
    for key, value in {
        "HOME": str(home),
        "APM_HOME": str(home / ".apm"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "APM_POLICY_DISABLE": "1",
    }.items():
        monkeypatch.setenv(key, value)
    team = _package(tmp_path, "team-pkg", "team-review")
    mine = _package(tmp_path, "pa", "my-a", refs=True)
    project = tmp_path / "project"
    project.mkdir()
    manifest = {"name": "proj", "version": "1.0.0", "targets": ["claude"]}
    manifest["dependencies"] = {"apm": [str(team)]}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    (project / ".gitignore").write_text("apm_modules/\n.claude/skills/my-*/\n", encoding="ascii")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    monkeypatch.chdir(project)
    assert _apm("install").exit_code == 0
    assert _apm("profile", "save", "mine-a", str(mine)).exit_code == 0
    assert _apm("profile", "apply", "mine-a").exit_code == 0
    return project, mine / ".apm" / "skills" / "my-a"


def _fail_listing(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    blocked = os.path.realpath(folder)
    real_scandir = os.scandir

    def scandir(path=".", *args, **kwargs):
        if os.path.realpath(os.fspath(path)) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)


def test_an_unlistable_source_folder_refuses_instead_of_deleting(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    project, source = applied
    deployed = project / _DEST / "refs" / "notes.md"
    assert deployed.read_text(encoding="ascii") == "notes v1\n"
    _fail_listing(monkeypatch, source / "refs")
    result = _apm("profile", "apply", "mine-a")
    assert result.exit_code != 0
    assert "cannot read" in result.stdout + result.stderr
    assert deployed.read_text(encoding="ascii") == "notes v1\n"


def test_an_unlistable_destination_folder_refuses_instead_of_overwriting(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    project, source = applied
    deployed = project / _DEST / "refs" / "notes.md"
    deployed.write_text("my own edit\n", encoding="ascii")
    (source / "refs" / "notes.md").write_text("notes v2\n", encoding="ascii")
    _fail_listing(monkeypatch, project / _DEST / "refs")
    result = _apm("profile", "apply", "mine-a")
    assert result.exit_code != 0
    assert _DEST in result.stdout + result.stderr
    assert deployed.read_text(encoding="ascii") == "my own edit\n"


def _case_insensitive_volume(folder: Path) -> bool:
    """Probe *folder*'s volume: does a case-swapped name reach the same entry?"""
    probe = folder / "CaseProbe.tmp"
    probe.write_text("probe\n", encoding="ascii")
    try:
        return os.path.lexists(folder / "caseprobe.TMP")
    finally:
        probe.unlink()


@pytest.mark.windows_compat
def test_a_case_only_rename_keeps_the_member(applied: tuple[Path, Path]) -> None:
    project, source = applied
    if not _case_insensitive_volume(project):
        pytest.skip(
            "case-sensitive volume: a case-only rename cannot alias two spellings here "
            "(runs on macOS APFS and the NTFS Windows gate)"
        )
    (source / "refs" / "notes.md").rename(source / "refs" / "Notes.md")
    result = _apm("profile", "apply", "mine-a")
    assert result.exit_code == 0
    refs = project / _DEST / "refs"
    assert sorted(os.listdir(refs)) == ["Notes.md"]
    assert (refs / "Notes.md").read_text(encoding="ascii") == "notes v1\n"


@pytest.mark.windows_compat
def test_a_junctioned_nested_folder_refuses_before_any_write(
    applied: tuple[Path, Path], tmp_path: Path
) -> None:
    """A Windows junction (a reparse point, not a symlink) is never written through."""
    if sys.platform != "win32":
        pytest.skip("directory junctions exist only on Windows (runs on the NTFS Windows gate)")
    import _winapi

    project, source = applied
    elsewhere = tmp_path / "checkout-b-refs"
    elsewhere.mkdir()
    (elsewhere / "notes.md").write_text("notes v1\n", encoding="ascii")
    nested = project / _DEST / "refs"
    for child in nested.iterdir():
        child.unlink()
    nested.rmdir()
    _winapi.CreateJunction(str(elsewhere), str(nested))
    (source / "refs" / "notes.md").write_text("notes v2\n", encoding="ascii")
    result = _apm("profile", "apply", "mine-a")
    assert result.exit_code != 0
    assert _DEST in result.stdout + result.stderr
    assert (elsewhere / "notes.md").read_text(encoding="ascii") == "notes v1\n"


def test_an_oversized_record_is_refused_before_publishing(tmp_path: Path) -> None:
    """The writer holds the reader's size cap: nothing is published past it."""
    from apm_cli.personal.store import (
        STATE_APPLYING,
        AppliedProfile,
        AppliedSkill,
        Checkout,
        ProfileError,
        Record,
        write_record,
    )

    project = tmp_path / "project"
    git_dir = project / ".git"
    git_dir.mkdir(parents=True)
    checkout = Checkout(project=project, git_dir=git_dir)
    digest = "sha256:" + "0" * 64
    files = {f"{_DEST}/refs/{index:06d}-{'x' * 40}.md": digest for index in range(40000)}
    huge = AppliedProfile(
        state=STATE_APPLYING,
        skills={"my-a": AppliedSkill(source="/x/pa", dirs={_DEST: ["claude"]})},
        files=files,
    )
    with pytest.raises(ProfileError, match="would exceed"):
        write_record(checkout, Record(profiles={"mine-a": huge}))
    assert not checkout.record_path.exists()
    assert not (git_dir / "apm").exists()
