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


def _after_the_decision_read(monkeypatch: pytest.MonkeyPatch, project: Path, change) -> list[bool]:
    """Run *change* once, when planning has judged SKILL.md and reads the next copy."""
    later = os.path.realpath(project / _DEST / "refs" / "notes.md")
    real_open = os.open
    fired: list[bool] = []

    def watching_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if not fired and kwargs.get("dir_fd") is None:
            if os.path.realpath(os.fspath(path)) == later:
                fired.append(True)
                change()
        return fd

    monkeypatch.setattr(os, "open", watching_open)
    return fired


def _record_bytes(project: Path) -> bytes:
    return (project / ".git" / "apm" / "personal-skills.json").read_bytes()


def test_apply_never_writes_through_a_link_swapped_in_after_the_check(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A copy replaced by a link after planning judged it: refused, nothing outside written."""
    project, _source = applied
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="ascii")
    copy = project / _DEST / "SKILL.md"
    before = _record_bytes(project)

    def swap() -> None:
        copy.unlink()
        copy.symlink_to(outside)

    fired = _after_the_decision_read(monkeypatch, project, swap)
    result = _apm("profile", "apply", "mine-a")
    assert fired == [True]
    assert result.exit_code != 0
    assert f"{_DEST}/SKILL.md: changed after it was checked" in result.output
    assert "nothing was written" in result.output
    assert outside.read_text(encoding="ascii") == "outside\n"
    assert copy.is_symlink()
    assert _record_bytes(project) == before
    assert "Run 'apm profile apply mine-a'" in result.output
    copy.unlink()  # the printed hint: put the file right, then apply again
    again = _apm("profile", "apply", "mine-a")
    assert again.exit_code == 0, again.output
    assert outside.read_text(encoding="ascii") == "outside\n"
    assert not copy.is_symlink() and "MY-A" in copy.read_text(encoding="ascii")


def test_apply_keeps_an_editor_save_made_after_the_check(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy saved by an editor after planning judged it: refused, the editor's bytes survive."""
    project, _source = applied
    copy = project / _DEST / "SKILL.md"
    before = _record_bytes(project)
    fired = _after_the_decision_read(
        monkeypatch, project, lambda: copy.write_text("my late edit\n", encoding="ascii")
    )
    result = _apm("profile", "apply", "mine-a")
    assert fired == [True]
    assert result.exit_code != 0
    assert f"{_DEST}/SKILL.md: changed after it was checked" in result.output
    assert copy.read_text(encoding="ascii") == "my late edit\n"
    assert _record_bytes(project) == before


def test_apply_publishes_when_nothing_changed_after_the_check(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Negative control: the same hook point with no change still applies the new bytes."""
    project, source = applied
    (source / "SKILL.md").write_text(_skill("my-a", "MY-A V2"), encoding="ascii")
    fired = _after_the_decision_read(
        monkeypatch, project, lambda: (tmp_path / "elsewhere.txt").write_text("x\n")
    )
    result = _apm("profile", "apply", "mine-a")
    assert fired == [True]
    assert result.exit_code == 0, result.stdout
    assert "MY-A V2" in (project / _DEST / "SKILL.md").read_text(encoding="ascii")


def test_apply_publishes_the_bytes_planning_scanned(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source changed after planning read it: the scanned snapshot is what deploys."""
    import hashlib
    import json

    project, source = applied
    scanned = _skill("my-a", "MY-A V2").encode("ascii")
    (source / "SKILL.md").write_bytes(scanned)
    payload = scanned + ("hidden" + chr(0xE0061) + "\n").encode("utf-8")
    folder = os.path.realpath(project / _DEST)
    folder_flag = getattr(os, "O_DIRECTORY", 0)
    real_open = os.open
    swapped: list[bool] = []

    def publishing_open(path, flags, *args, **kwargs):
        # The publish boundary: the destination folder opened for the write.
        if not swapped and kwargs.get("dir_fd") is None and flags & folder_flag:
            if os.path.realpath(os.fspath(path)) == folder:
                swapped.append(True)
                (source / "SKILL.md").write_bytes(payload)
        return real_open(path, flags, *args, **kwargs)

    if folder_flag:
        monkeypatch.setattr(os, "open", publishing_open)
    else:
        swapped.append(True)  # no descriptor publish here: change the source after planning
    result = _apm("profile", "apply", "mine-a")
    assert swapped == [True]
    assert result.exit_code == 0, result.output
    published = (project / _DEST / "SKILL.md").read_bytes()
    assert published == scanned
    assert chr(0xE0061).encode("utf-8") not in published
    record = json.loads((project / ".git" / "apm" / "personal-skills.json").read_text("utf-8"))
    digest = record["profiles"]["mine-a"]["files"][f"{_DEST}/SKILL.md"]
    assert digest == "sha256:" + hashlib.sha256(published).hexdigest()
