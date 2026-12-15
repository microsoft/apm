"""apm profile apply never deletes or overwrites a live or unread file (#6358).

An OSError injected at ``os.scandir`` (the os boundary, no owner patched)
makes a source or destination folder incompletely listed; apply refuses
before any write and the deployed copy keeps its bytes. A case-only rename
of a source member keeps the member on a case-insensitive filesystem
(Windows, macOS), adopting the new spelling.
"""

from __future__ import annotations

import json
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
    return _applied_to(tmp_path, monkeypatch, ["claude"])


def _applied_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, targets: list[str]
) -> tuple[Path, Path]:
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
    manifest = {"name": "proj", "version": "1.0.0", "targets": targets}
    manifest["dependencies"] = {"apm": [str(team)]}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    ignore = "apm_modules/\n.claude/skills/my-*/\n.github/skills/my-*/\n.agents/skills/my-*/\n"
    (project / ".gitignore").write_text(ignore, encoding="ascii")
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


# Folder descriptors the code under test opened, by number: the path each names.
# Tracked by the tests' own ``os.open`` wrapper (no /proc, which macOS lacks).
_FOLDER_FDS: dict[int, str] = {}


def _unlink_target(path, kwargs) -> str:
    """The real path an ``os.unlink`` call removes, also when made through ``dir_fd``."""
    fd = kwargs.get("dir_fd")
    if fd is not None:
        return os.path.realpath(os.path.join(_FOLDER_FDS[fd], os.fspath(path)))
    return os.path.realpath(os.fspath(path))


def _track_folder_fds(monkeypatch: pytest.MonkeyPatch) -> None:
    inner = os.open
    folder_flag = getattr(os, "O_DIRECTORY", 0)

    def tracking_open(path, flags, *args, **kwargs):
        fd = inner(path, flags, *args, **kwargs)
        if folder_flag and flags & folder_flag:
            base = kwargs.get("dir_fd")
            where = os.fspath(path) if base is None else os.path.join(_FOLDER_FDS[base], path)
            _FOLDER_FDS[fd] = os.path.realpath(where)
        return fd

    monkeypatch.setattr(os, "open", tracking_open)


def _patch_unlink(monkeypatch: pytest.MonkeyPatch, wrapper) -> None:
    """Replace ``os.unlink`` and keep its ``dir_fd`` capability, so descriptor paths still run."""
    supported = os.unlink in os.supports_dir_fd
    _track_folder_fds(monkeypatch)
    monkeypatch.setattr(os, "unlink", wrapper)
    if supported:
        monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {wrapper})


def _git_dir_record(project: Path) -> Path:
    return project / ".git" / "apm" / "personal-skills.json"


def _three_members(project: Path, source: Path) -> list[Path]:
    """Re-apply with a third file; returns the three deployed members in reset order."""
    (source / "refs" / "more.md").write_text("more v1\n", encoding="ascii")
    assert _apm("profile", "apply", "mine-a").exit_code == 0
    return [
        project / _DEST / "SKILL.md",
        project / _DEST / "refs" / "more.md",
        project / _DEST / "refs" / "notes.md",
    ]


def test_reset_preflight_keeps_an_unreadable_file_and_finishes(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every member is read once before any delete; an unreadable one is kept and retried."""
    project, source = applied
    members = _three_members(project, source)
    targets = {os.path.realpath(m): m for m in members}
    events: list[tuple[str, str]] = []
    real_open, real_unlink = os.open, os.unlink

    def watching_open(path, flags, *args, **kwargs):
        real = os.path.realpath(os.fspath(path))
        if real in targets:
            events.append(("open", real))
            if real == os.path.realpath(members[1]):
                raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    def watching_unlink(path, *args, **kwargs):
        events.append(("unlink", _unlink_target(path, kwargs)))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", watching_open)
    _patch_unlink(monkeypatch, watching_unlink)
    result = _apm("profile", "reset", "mine-a")
    assert result.exit_code != 0
    assert "Traceback" not in result.stdout + result.stderr
    assert f"Kept {_DEST}/refs/more.md: cannot be read" in result.stdout
    assert not members[0].exists() and members[1].exists() and not members[2].exists()
    opens = [path for kind, path in events if kind == "open"]
    assert sorted(opens) == sorted(targets)  # reads = files, not 2x files
    first_unlink = next(i for i, (kind, _p) in enumerate(events) if kind == "unlink")
    assert all(kind == "open" for kind, _p in events[:first_unlink])
    assert len(opens) == first_unlink  # the preflight ran before any delete
    monkeypatch.setattr(os, "open", real_open)
    monkeypatch.setattr(os, "unlink", real_unlink)
    rerun = _apm("profile", "reset", "mine-a")
    assert rerun.exit_code == 0
    assert not members[1].exists()
    assert not _git_dir_record(project).exists()


def test_reset_continues_past_a_failed_delete_and_a_rerun_finishes(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delete that fails after a clean preflight is kept, reported and retried."""
    project, source = applied
    members = _three_members(project, source)
    blocked = os.path.realpath(members[1])
    real_unlink = os.unlink

    def failing_unlink(path, *args, **kwargs):
        if _unlink_target(path, kwargs) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_unlink(path, *args, **kwargs)

    _patch_unlink(monkeypatch, failing_unlink)
    result = _apm("profile", "reset", "mine-a")
    assert result.exit_code != 0
    assert "Traceback" not in result.stdout + result.stderr
    assert f"Kept {_DEST}/refs/more.md: could not be removed" in result.stdout
    assert not members[0].exists() and members[1].exists() and not members[2].exists()
    monkeypatch.setattr(os, "unlink", real_unlink)
    rerun = _apm("profile", "reset", "mine-a")
    assert rerun.exit_code == 0
    assert not members[1].exists()
    assert not _git_dir_record(project).exists()


def test_resetting_two_profiles_that_share_a_file_unlinks_it_once(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One decision and one unlink per path across the profiles reset together."""
    import json

    project, _source = applied
    record = _git_dir_record(project)
    data = json.loads(record.read_text(encoding="utf-8"))
    data["profiles"]["mine-b"] = json.loads(json.dumps(data["profiles"]["mine-a"]))
    record.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    shared = os.path.realpath(project / _DEST / "SKILL.md")
    unlinks: list[str] = []
    real_unlink = os.unlink

    def counting_unlink(path, *args, **kwargs):
        unlinks.append(_unlink_target(path, kwargs))
        return real_unlink(path, *args, **kwargs)

    _patch_unlink(monkeypatch, counting_unlink)
    result = _apm("profile", "reset")
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "incomplete" not in result.stdout + result.stderr
    assert not (project / _DEST / "SKILL.md").exists()
    assert unlinks.count(shared) == 1
    assert not record.exists()


def test_a_ci_list_opens_no_personal_record(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under CI, apm list never opens the personal record (observed at os.open)."""
    project, _source = applied
    record = os.path.realpath(_git_dir_record(project))
    opened: list[str] = []
    real_open = os.open

    def watching_open(path, flags, *args, **kwargs):
        opened.append(os.path.realpath(os.fspath(path)))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(os, "open", watching_open)
    result = _apm("list", "-f", "json")
    assert result.exit_code == 0
    assert "personal:" not in result.stdout
    assert record not in opened


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("acme/review#release=2", "acme/review#release=2"),
        ("https://user:tok@host.example/o/r#ref=x", "https://host.example/o/r#ref=x"),
    ],
)
def test_save_removes_userinfo_and_keeps_every_other_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str, stored: str
) -> None:
    """Persistence removes credentials, never masks: the ref survives save then load."""
    from apm_cli.personal.store import load_profile

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.chdir(tmp_path)
    result = _apm("profile", "save", "remote", given)
    assert result.exit_code == 0
    assert "tok" not in result.stdout
    saved = (home / ".apm" / "profiles" / "remote.yml").read_text(encoding="utf-8")
    assert stored in saved and "***" not in saved
    assert load_profile("remote").sources == (stored,)


@pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX mode bits; Windows goes through the same owner"
)
def test_profile_and_record_writers_are_private(applied: tuple[Path, Path], tmp_path: Path) -> None:
    """Dir 0700 and file 0600, narrowing a pre-seeded 0755 dir and 0644 file."""
    import stat

    project, _source = applied
    profiles = Path(os.environ["APM_HOME"]) / "profiles"
    record = _git_dir_record(project)
    for folder, file in ((profiles, profiles / "mine-a.yml"), (record.parent, record)):
        os.chmod(folder, 0o755)  # noqa: S103 -- a too-open folder the writer must narrow
        os.chmod(file, 0o644)
    assert _apm("profile", "save", "mine-a", str(tmp_path / "pa")).exit_code == 0
    assert _apm("profile", "apply", "mine-a").exit_code == 0
    for folder, file in ((profiles, profiles / "mine-a.yml"), (record.parent, record)):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700, folder
        assert stat.S_IMODE(file.stat().st_mode) == 0o600, file


def test_reset_keeps_a_file_saved_after_the_preflight_read_it(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save between the preflight and the delete keeps the new bytes, recorded for retry."""
    project, source = applied
    members = _three_members(project, source)
    last = os.path.realpath(members[2])
    real_open = os.open
    saved: list[bool] = []

    def editing_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.path.realpath(os.fspath(path)) == last and not saved:
            saved.append(True)  # the preflight just read the last member: an editor saves file 1
            members[0].write_text("my late edit\n", encoding="ascii")
        return fd

    monkeypatch.setattr(os, "open", editing_open)
    result = _apm("profile", "reset", "mine-a")
    assert result.exit_code != 0
    assert f"Kept {_DEST}/SKILL.md: changed after it was checked" in result.stdout
    assert members[0].read_text(encoding="ascii") == "my late edit\n"
    assert not members[1].exists() and not members[2].exists()
    assert _git_dir_record(project).exists()


def test_reset_never_deletes_through_a_parent_swapped_after_the_preflight(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A parent replaced by a link to an outside folder: nothing outside is deleted."""
    project, source = applied
    members = _three_members(project, source)
    outside = tmp_path / "outside-refs"
    outside.mkdir()
    for name in ("more.md", "notes.md"):
        (outside / name).write_text("outside\n", encoding="ascii")
    last = os.path.realpath(members[2])
    real_open = os.open
    swapped: list[bool] = []

    def swapping_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.path.realpath(os.fspath(path)) == last and not swapped:
            swapped.append(True)  # preflight done: refs/ becomes a link to an outside folder
            refs = project / _DEST / "refs"
            refs.rename(project / _DEST / "refs-moved")
            refs.symlink_to(outside, target_is_directory=True)
        return fd

    monkeypatch.setattr(os, "open", swapping_open)
    result = _apm("profile", "reset", "mine-a")
    assert result.exit_code != 0
    assert "Traceback" not in result.stdout + result.stderr
    assert sorted(p.name for p in outside.iterdir()) == ["more.md", "notes.md"]
    assert _git_dir_record(project).exists()


def test_reset_removes_every_member_when_nothing_changed_after_the_preflight(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Negative control for the two cells above: the same hook point, no change.

    The hook fires where those cells edit a file or swap a parent, but only
    writes outside the checkout, so every identity re-check holds: reset
    removes all three members through ``dir_fd`` and drops the record.
    """
    project, source = applied
    members = _three_members(project, source)
    last = os.path.realpath(members[2])
    real_open = os.open
    real_unlink = os.unlink
    fired: list[bool] = []
    removed: list[str] = []

    def idle_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.path.realpath(os.fspath(path)) == last and not fired:
            fired.append(True)
            (tmp_path / "unrelated.txt").write_text("elsewhere\n", encoding="ascii")
        return fd

    def counting_unlink(path, *args, **kwargs):
        removed.append(_unlink_target(path, kwargs))
        through_fd.append(kwargs.get("dir_fd") is not None)
        return real_unlink(path, *args, **kwargs)

    through_fd: list[bool] = []
    monkeypatch.setattr(os, "open", idle_open)
    _patch_unlink(monkeypatch, counting_unlink)
    result = _apm("profile", "reset", "mine-a")
    assert result.exit_code == 0, result.stdout
    assert fired == [True]
    assert "Kept" not in result.stdout
    assert not any(m.exists() for m in members)
    wanted = sorted(os.path.realpath(m) for m in members)
    assert sorted(r for r in removed if r in wanted) == wanted
    assert not _git_dir_record(project).exists()
    if getattr(os, "O_NOFOLLOW", 0) and getattr(os, "O_DIRECTORY", 0):
        members_via_fd = [fd for r, fd in zip(removed, through_fd, strict=True) if r in wanted]
        assert members_via_fd == [True, True, True]


def test_reset_keeps_records_it_cannot_confirm_are_gone(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only ENOENT proves a file gone; an unlistable folder keeps its records for a retry."""
    project, _source = applied
    refs = os.path.abspath(project / _DEST / "refs")
    real_lstat = os.lstat

    def denied_lstat(path, *args, **kwargs):
        # abspath, not realpath: realpath itself calls os.lstat.
        real = os.path.abspath(os.fspath(path)) if kwargs.get("dir_fd") is None else ""
        if real.startswith(refs + os.sep):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", denied_lstat)
    result = _apm("profile", "reset", "mine-a")
    assert result.exit_code != 0
    assert f"Kept {_DEST}/refs/notes.md: cannot be read" in result.stdout
    assert _git_dir_record(project).exists()
    assert f"{_DEST}/refs/notes.md" in _git_dir_record(project).read_text(encoding="utf-8")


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


def test_reapply_never_deletes_a_stale_copy_through_a_parent_swapped_after_hashing(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stale copy's folder swapped for a link after it was hashed: nothing outside is deleted."""
    project, source = applied
    (source / "refs" / "notes.md").unlink()  # refs/notes.md becomes stale on reapply
    outside = tmp_path / "outside-refs"
    outside.mkdir()
    (outside / "notes.md").write_text("notes v1\n", encoding="ascii")
    stale = os.path.realpath(project / _DEST / "refs" / "notes.md")
    real_open = os.open
    reads: list[bool] = []

    def swapping_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if kwargs.get("dir_fd") is None and os.path.realpath(os.fspath(path)) == stale:
            reads.append(True)
            if len(reads) == 2:  # planning read it; this is the cleanup's hash read
                refs = project / _DEST / "refs"
                refs.rename(project / _DEST / "refs-moved")
                refs.symlink_to(outside, target_is_directory=True)
        return fd

    monkeypatch.setattr(os, "open", swapping_open)
    result = _apm("profile", "apply", "mine-a")
    assert len(reads) >= 2
    assert "Traceback" not in result.output
    assert (outside / "notes.md").exists(), "a file outside the checkout was deleted"
    assert (outside / "notes.md").read_text(encoding="ascii") == "notes v1\n"
    assert f"{_DEST}/refs/notes.md" in result.output
    # Not proven gone: still recorded, so the next apply or reset retries it.
    assert f"{_DEST}/refs/notes.md" in _git_dir_record(project).read_text(encoding="utf-8")


def _record_text(project: Path) -> str:
    return _git_dir_record(project).read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_reapply_keeps_ownership_of_a_retired_folder_it_cannot_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retired target folder without search permission: its copies stay owned and retried."""
    project, _source = _applied_to(tmp_path, monkeypatch, ["claude", "copilot"])
    record = json.loads(_record_text(project))["profiles"]["mine-a"]
    retired = sorted(
        {rel.rsplit("/SKILL.md", 1)[0] for rel in record["files"] if not rel.startswith(".claude/")}
    )
    assert retired, record
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="ascii"))
    manifest["targets"] = ["claude"]
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    assert _apm("install").exit_code == 0
    folder = project / retired[0]
    blocked = os.path.abspath(folder) + os.sep
    real_lstat = os.lstat
    denying = [True]

    def searchless_lstat(path, *args, **kwargs):
        # As root chmod 000 does not deny search; refuse it the way the kernel would.
        if denying[0] and kwargs.get("dir_fd") is None:
            if os.path.abspath(os.fspath(path)).startswith(blocked):
                raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    os.chmod(folder, 0)
    try:
        if os.geteuid() == 0:
            monkeypatch.setattr(os, "lstat", searchless_lstat)
        result = _apm("profile", "apply", "mine-a")
    finally:
        denying[0] = False
        os.chmod(folder, 0o700)
    assert result.exit_code == 0, result.output
    assert f"{retired[0]}/SKILL.md" in result.output
    owned = json.loads(_record_text(project))["profiles"]["mine-a"]
    assert f"{retired[0]}/SKILL.md" in {*owned["files"], *owned.get("previous", {})}
    again = _apm("profile", "reset", "mine-a")
    assert again.exit_code == 0, again.output
    assert not (folder / "SKILL.md").exists()
    assert not folder.exists()


def test_an_interrupted_reapply_keeps_a_stale_member_whose_delete_fails(
    applied: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale member known only from the interrupted run's baselines stays recorded."""
    project, source = applied
    stale = f"{_DEST}/refs/notes.md"
    body = json.loads(_record_text(project))
    entry = body["profiles"]["mine-a"]
    digest = entry["files"].pop(stale)
    entry["state"] = "applying"  # what a reapply killed after its journal leaves
    entry["previous"] = {stale: [digest]}
    _git_dir_record(project).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    (source / "refs" / "notes.md").unlink()
    blocked = os.path.realpath(project / stale)
    real_unlink = os.unlink

    def failing_unlink(path, *args, **kwargs):
        if _unlink_target(path, kwargs) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_unlink(path, *args, **kwargs)

    _patch_unlink(monkeypatch, failing_unlink)
    result = _apm("profile", "apply", "mine-a")
    assert "Traceback" not in result.output
    assert result.exit_code == 0, result.output
    assert stale in result.output
    owned = json.loads(_record_text(project))["profiles"]["mine-a"]
    assert owned["state"] == "applied"
    assert digest in [owned["files"].get(stale), *owned.get("previous", {}).get(stale, [])]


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
