"""#5828: a user's Git LFS filter never runs in APM's checkouts.

``git lfs install`` makes the LFS filter required. APM's sources hold no LFS
objects, so a clone or checkout that ran it failed or downloaded every LFS
object. The fixture filter fails and records any run; the pinned checkout must
write each LFS file's committed pointer bytes instead.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.utils.git_env import checkout_git_worktree, clone_git_worktree, get_git_executable

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-portability.byte_deterministic")]

_POINTER = (
    b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"b" * 64 + b"\nsize 12345\n"
)


@pytest.fixture
def lfs_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A HOME whose required LFS filter fails and records that it ran."""
    for name in tuple(os.environ):
        if name.startswith("GIT_") and name != "GIT_EXEC_PATH":
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    ran = tmp_path / "filter-ran"
    filter_script = tmp_path / "lfs-filter.py"
    filter_script.write_text(
        f"from pathlib import Path\nPath({str(ran)!r}).write_text('ran')\nraise SystemExit(1)\n",
        encoding="ascii",
    )
    command = f'"{Path(sys.executable).as_posix()}" "{filter_script.as_posix()}"'
    (home / ".gitconfig").write_text(
        '[filter "lfs"]\n'
        f"\tsmudge = {command}\n\tclean = {command}\n\tprocess = {command}\n\trequired = true\n"
        "[user]\n\tname = Fixture\n\temail = fixture@example.test\n",
        encoding="ascii",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    return ran


def _origin_with_lfs_pointer(tmp_path: Path) -> tuple[Path, str]:
    """A repository whose LFS-tracked file holds a pointer (committed unfiltered)."""
    work = tmp_path / "origin"
    git = get_git_executable()
    plain = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run((git, "init", "-q", "-b", "main", str(work)), check=True, env=plain)
    (work / ".gitattributes").write_text("assets/** filter=lfs diff=lfs merge=lfs -text\n")
    (work / "assets").mkdir()
    (work / "assets" / "deck.pptx").write_bytes(_POINTER)
    (work / "SKILL.md").write_text("# Deck\n")
    subprocess.run((git, "-C", str(work), "add", "-A"), check=True, env=plain)
    subprocess.run(
        (git, "-C", str(work), "-c", "user.name=F", "-c", "user.email=f@e.t", "commit", "-qm", "s"),
        check=True,
        env=plain,
    )
    sha = (
        subprocess.run(
            (git, "-C", str(work), "rev-parse", "HEAD"), check=True, env=plain, capture_output=True
        )
        .stdout.decode()
        .strip()
    )
    return work, sha


def test_clone_and_checkout_write_pointers_without_running_the_lfs_filter(
    tmp_path: Path, lfs_user: Path
) -> None:
    origin, sha = _origin_with_lfs_pointer(tmp_path)

    shallow = tmp_path / "shallow"
    clone_git_worktree(origin.as_uri(), shallow, depth=1, branch="main")
    assert (shallow / "assets" / "deck.pptx").read_bytes() == _POINTER

    full = tmp_path / "full"
    clone_git_worktree(origin.as_uri(), full, no_checkout=True)
    checkout_git_worktree(full, sha)
    assert (full / "assets" / "deck.pptx").read_bytes() == _POINTER
    assert not lfs_user.exists(), "the user's LFS filter must never run"
