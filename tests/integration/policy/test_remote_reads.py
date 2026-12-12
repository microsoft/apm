"""The project-remote read is fresh, except inside the record's write-time render."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from apm_cli.policy import _remote

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-policy-remote-origin-reader")]


def _assert_origin(root: Path, expected: str | None) -> None:
    """The remote policy discovery reads for *root* (the owner's observable answer)."""
    assert _remote._git_remote_origin_url(root) == expected


def _repo(tmp_path: Path, url: str) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", url], check=True)
    return tmp_path


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_changed_remote_is_read_fresh_outside_the_render_seam(tmp_path: Path) -> None:
    root = _repo(tmp_path, "https://github.com/acme/one.git")
    _assert_origin(root, "https://github.com/acme/one.git")
    subprocess.run(
        ["git", "-C", str(root), "remote", "set-url", "origin", "https://github.com/acme/two.git"],
        check=True,
    )
    _assert_origin(root, "https://github.com/acme/two.git")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_render_seam_reuses_the_read_without_spawning_git(tmp_path: Path) -> None:
    root = _repo(tmp_path, "https://github.com/acme/one.git")
    _assert_origin(root, "https://github.com/acme/one.git")
    shutil.rmtree(root / ".git")  # a fresh read would now find no remote
    with _remote.reuse_remote_reads():
        _assert_origin(root, "https://github.com/acme/one.git")
    _assert_origin(root, None)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_user_code_between_reads_makes_the_render_seam_read_fresh(tmp_path: Path) -> None:
    """A lifecycle script may change the remote: forget_invocation_memos ends the reuse."""
    from apm_cli.core.invocation_memo import forget_invocation_memos

    root = _repo(tmp_path, "https://github.com/acme/one.git")
    _assert_origin(root, "https://github.com/acme/one.git")
    forget_invocation_memos()
    shutil.rmtree(root / ".git")
    with _remote.reuse_remote_reads():
        _assert_origin(root, None)


# Three states: a remote, no remote (None), or GitRemoteUnreadableError.


@pytest.mark.parametrize("folder", ["repo", "r with space"])
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_repository_git_refuses_is_an_error_naming_the_remedy_that_clears_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    """The printed remedy, run verbatim in a shell, makes the remote readable."""
    root = _repo(tmp_path / folder, "https://github.com/acme/one.git")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")  # a host may trust every directory
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    with pytest.raises(_remote.GitRemoteUnreadableError, match="dubious ownership") as raised:
        _remote._git_remote_origin_url(root)

    message = str(raised.value)
    remedy = message[message.index("git config --global --add safe.directory ") :]
    subprocess.run(remedy, shell=True, check=True)
    _assert_origin(root, "https://github.com/acme/one.git")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_refused_repository_whose_path_is_not_printable_names_the_step_without_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No command is printed that would not work as shown; the message stays ASCII."""
    root = _repo(tmp_path / "r\u00e9p", "https://github.com/acme/one.git")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")  # a host may trust every directory
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    with pytest.raises(_remote.GitRemoteUnreadableError, match="dubious ownership") as raised:
        _remote._git_remote_origin_url(root)

    message = str(raised.value)
    assert message.endswith("add this repository's path to git's safe.directory")
    assert "git config" not in message
    assert message.isascii()


@pytest.mark.parametrize("remotes", [(), ("upstream", "fork")], ids=["none", "several"])
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_git_that_times_out_is_an_error_never_no_remote_nor_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remotes: tuple[str, ...]
) -> None:
    root = _repo(tmp_path, "https://github.com/acme/one.git")
    for name in remotes:
        subprocess.run(
            ["git", "-C", str(root), "remote", "add", name, f"https://x/{name}"], check=True
        )
    real_run = subprocess.run
    seen: list[list[str]] = []

    def slow_git(argv, *args, **kwargs):
        seen.append(list(argv[1:]))
        if argv[1:2] == ["remote"]:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow_git)
    with pytest.raises(_remote.GitRemoteUnreadableError, match="did not finish within 15s"):
        _remote._git_remote_origin_url(root)
    assert seen == [["remote", "get-url", "origin"]]


def test_the_remote_reads_of_one_lookup_share_one_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No origin, one other remote: three git reads within one 15-second budget."""
    budgets: list[float] = []

    def git(argv, *args, **kwargs):
        budgets.append(kwargs["timeout"])
        time.sleep(0.05)
        answers = {
            ("remote", "get-url", "origin"): (2, "", "error: No such remote 'origin'\n"),
            ("remote",): (0, "upstream\n", ""),
            ("remote", "get-url", "upstream"): (0, "https://github.com/acme/up.git\n", ""),
        }
        rc, out, err = answers[tuple(argv[1:])]
        return subprocess.CompletedProcess(argv, rc, out, err)

    monkeypatch.setattr(subprocess, "run", git)
    _assert_origin(tmp_path, "https://github.com/acme/up.git")
    assert len(budgets) == 3
    assert budgets[0] <= _remote.REMOTE_READ_DEADLINE_SECONDS == 15
    assert budgets[0] > budgets[1] > budgets[2] > budgets[0] - 1


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (FileNotFoundError(2, "No such file or directory"), "could not run git"),
        (subprocess.CompletedProcess([], 128, "", "fatal: bad config line 1\n"), "exited 128"),
    ],
    ids=["git-missing", "rc-128"],
)
def test_git_failures_other_than_no_remote_are_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: object, message: str
) -> None:
    def git(argv, *args, **kwargs):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(subprocess, "run", git)
    with pytest.raises(_remote.GitRemoteUnreadableError, match=message):
        _remote._git_remote_origin_url(tmp_path)


@pytest.mark.parametrize(
    ("returncode", "message"),
    [(2, "error: No such remote 'origin'\n"), (128, "fatal: No such remote 'origin'\n")],
    ids=["git-2.30+", "git-before-2.30"],
)
def test_a_missing_origin_is_no_remote_on_every_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, message: str
) -> None:
    """Git before 2.30 exits 128 for a missing remote; that is still no remote."""

    def git(argv, *args, **kwargs):
        if argv[1:] == ["remote"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, returncode, "", message)

    monkeypatch.setattr(subprocess, "run", git)
    _assert_origin(tmp_path, None)


@pytest.mark.parametrize("layout", ["not-a-repository", "no-remote"])
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_no_repository_and_no_remote_stay_no_remote_in_any_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    monkeypatch.setenv("LC_ALL", "fr_FR.UTF-8")
    monkeypatch.setenv("LANGUAGE", "fr")
    if layout == "no-remote":
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _assert_origin(tmp_path, None)
