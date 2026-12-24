"""Obstructed deployment paths are reported once, by path, with a remedy (#3678)."""

from __future__ import annotations

import errno
import os
import socket
import sys
from pathlib import Path

import pytest

from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationResult
from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.integration.targets import materialize_project_target_profiles
from apm_cli.utils import file_ops
from apm_cli.utils.file_ops import describe_path_obstruction, special_file_message
from apm_cli.utils.path_security import PathTraversalError

pytestmark = [pytest.mark.component, pytest.mark.windows_compat]

_REMEDY = "Move it aside, then run the command again."


def test_directory_in_place_of_deployed_file_is_named(tmp_path: Path) -> None:
    blocked = tmp_path / ".claude/rules/alpha.md"
    blocked.mkdir(parents=True)
    with pytest.raises(OSError) as raised:
        blocked.read_bytes()

    message = describe_path_obstruction(raised.value, tmp_path)

    assert (
        message
        == f".claude/rules/alpha.md is a directory that blocks an APM-managed path. {_REMEDY}"
    )


def test_file_in_place_of_parent_directory_is_named(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/rules").write_text("user notes\n", encoding="ascii")
    with pytest.raises(OSError) as raised:
        (tmp_path / ".claude/rules/alpha.md").write_text("x", encoding="ascii")

    message = describe_path_obstruction(raised.value, tmp_path)

    assert message == f".claude/rules is a file that blocks an APM-managed path. {_REMEDY}"


def test_windows_directory_open_error_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows opens a directory as a file with EACCES rather than EISDIR.
    monkeypatch.setattr(file_ops.sys, "platform", "win32")
    blocked = tmp_path / ".claude/rules/alpha.md"
    blocked.mkdir(parents=True)
    error = PermissionError(errno.EACCES, "Permission denied", str(blocked))

    assert describe_path_obstruction(error, tmp_path) == (
        f".claude/rules/alpha.md is a directory that blocks an APM-managed path. {_REMEDY}"
    )


def test_windows_file_parent_error_is_named(tmp_path: Path) -> None:
    # Windows reports a file standing in for a parent as ERROR_PATH_NOT_FOUND (ENOENT).
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/rules").write_text("user notes\n", encoding="ascii")
    error = FileNotFoundError(
        errno.ENOENT, "No such file or directory", str(tmp_path / ".claude/rules/alpha.md")
    )

    assert describe_path_obstruction(error, tmp_path) == (
        f".claude/rules is a file that blocks an APM-managed path. {_REMEDY}"
    )


def test_posix_permission_error_on_directory_keeps_its_own_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_ops.sys, "platform", "linux")
    denied = tmp_path / ".claude/rules"
    denied.mkdir(parents=True)

    assert describe_path_obstruction(OSError(errno.EACCES, "denied", str(denied)), tmp_path) is None


def test_missing_path_without_file_ancestor_keeps_its_own_text(tmp_path: Path) -> None:
    missing = tmp_path / ".claude/rules/alpha.md"

    assert (
        describe_path_obstruction(OSError(errno.ENOENT, "missing", str(missing)), tmp_path) is None
    )


def test_other_errors_keep_their_own_text(tmp_path: Path) -> None:
    assert (
        describe_path_obstruction(OSError(errno.EACCES, "denied", str(tmp_path)), tmp_path) is None
    )
    assert describe_path_obstruction(ValueError("boom"), tmp_path) is None


def test_skill_member_obstruction_carries_the_blocked_path(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: s\n---\n", encoding="ascii")
    destination = tmp_path / ".claude/skills/s"
    (destination / "SKILL.md").mkdir(parents=True)

    with pytest.raises(IsADirectoryError) as raised:
        SkillIntegrator().copy_directory_files(
            source,
            destination,
            ignore=lambda _directory, _names: [],
            path_entry=lambda path: path.relative_to(tmp_path).as_posix(),
            is_managed=lambda _entry: True,
            recorded_hashes={},
        )

    assert describe_path_obstruction(raised.value, tmp_path) == (
        f".claude/skills/s/SKILL.md is a directory that blocks an APM-managed path. {_REMEDY}"
    )


def test_target_root_replaced_by_file_is_not_a_resolution_failure(tmp_path: Path) -> None:
    (tmp_path / ".cursor").write_text("user notes\n", encoding="ascii")

    with pytest.raises(PathTraversalError) as raised:
        materialize_project_target_profiles(tmp_path, ["cursor"])

    assert str(raised.value) == f".cursor is a file that blocks an APM-managed path. {_REMEDY}"
    assert (tmp_path / ".cursor").read_text(encoding="ascii") == "user notes\n"


def test_merged_compile_results_report_a_shared_error_once() -> None:
    def result(path: str) -> CompilationResult:
        return CompilationResult(
            success=False,
            output_path=path,
            content="",
            warnings=[],
            errors=["Failed to write distributed output batch: denied"],
            stats={},
        )

    merged = AgentsCompiler()._merge_results([result("AGENTS.md"), result("CLAUDE.md")])

    assert merged.errors == ["Failed to write distributed output batch: denied"]


def test_a_target_root_records_each_component_it_creates_even_when_a_later_one_fails(
    tmp_path, monkeypatch
) -> None:
    """#7012 review: ~/.pi made, ~/.pi/agent refused (ENOSPC): .pi is still recorded,
    so the failed install's cleanup removes it."""
    import importlib

    from apm_cli.integration import targets

    # The seam is make_target_root's collaborator: replaced, never the owner.
    real = importlib.import_module("apm_cli.integration.write_seam").mkdir

    def failing(path, **kwargs):
        if path.name == "agent":
            raise OSError(28, "No space left on device")
        return real(path, **kwargs)

    monkeypatch.setattr("apm_cli.integration.write_seam.mkdir", failing)
    created: list = []
    with pytest.raises(OSError):
        targets.make_target_root(tmp_path / ".pi" / "agent", created)
    assert created == [tmp_path / ".pi"]


def test_a_target_root_never_records_a_component_another_actor_made_first(
    tmp_path, monkeypatch
) -> None:
    """#7012 review: another process creates ~/.pi between the scan and the mkdir: it is
    theirs, so it is never recorded (never removed); APM's own ~/.pi/agent is."""
    import importlib

    from apm_cli.integration import targets

    # The seam is make_target_root's collaborator: replaced, never the owner.
    real = importlib.import_module("apm_cli.integration.write_seam").mkdir

    def racing(path, **kwargs):
        if path.name == ".pi":
            path.mkdir()  # the other actor wins the race
        return real(path, **kwargs)

    monkeypatch.setattr("apm_cli.integration.write_seam.mkdir", racing)
    created: list = []
    targets.make_target_root(tmp_path / ".pi" / "agent", created)
    assert created == [tmp_path / ".pi" / "agent"]
    assert (tmp_path / ".pi" / "agent").is_dir()


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes and socket files are POSIX")
@pytest.mark.parametrize(("kind", "noun"), [("fifo", "named pipe"), ("socket", "socket")])
def test_a_special_file_is_named_by_its_real_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, noun: str
) -> None:
    """#7554: where a file or a folder goes, a special file is neither "file" nor "directory"."""
    monkeypatch.chdir(tmp_path)
    if kind == "fifo":
        os.mkfifo("special")
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind("special")
    special = tmp_path / "special"
    expected = (
        f"Refusing to install: special is not a regular file (it is a {noun}), so it was "
        "not read. Move it aside, then run the same 'apm install' command again to finish "
        "the install."
    )

    as_file = OSError(errno.EISDIR, "Is a directory", str(special))
    as_folder = OSError(errno.ENOTDIR, "Not a directory", str(special / "alpha.md"))

    assert describe_path_obstruction(as_file, tmp_path) == expected
    assert describe_path_obstruction(as_folder, tmp_path) == expected
    assert special.exists()  # naming it never removes it


@pytest.mark.skipif(sys.platform == "win32", reason="/dev/null is POSIX")
def test_only_a_special_file_is_refused_as_one(tmp_path: Path) -> None:
    regular = tmp_path / "regular"
    regular.write_text("x", encoding="ascii")

    assert "/dev/null is not a regular file (it is a device)" in (
        special_file_message(Path("/dev/null")) or ""
    )
    assert special_file_message(regular) is None
    assert special_file_message(tmp_path) is None
    assert special_file_message(tmp_path / "missing") is None
    assert regular.read_text(encoding="ascii") == "x"
