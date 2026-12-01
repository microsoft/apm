"""The committed-symlink Lint step (#5696) refuses absolute and out-of-repository targets."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_committed_symlinks.py"


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    # Bytes in, so no platform newline translation reaches git's stdin parsers.
    return (
        subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(repo), *args],
            input=None if stdin is None else stdin.encode("utf-8"),
            capture_output=True,
            check=True,
        )
        .stdout.decode("utf-8")
        .strip()
    )


def _repo(tmp_path: Path, links: dict[str, str], *, commit: bool = False) -> Path:
    """A repository whose index holds *links* (path -> target) as mode 120000 entries.

    The entries are written to the index directly, so no OS symlink support is needed.
    """
    repo = tmp_path / "repo"
    _git(tmp_path, "init", "-q", str(repo))
    (repo / "README.md").write_text("readme\n", encoding="ascii")
    _git(repo, "add", "README.md")
    for path, target in links.items():
        sha = _git(repo, "hash-object", "-w", "--stdin", stdin=target)
        _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{sha},{path}")
    if commit:
        _git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "x")
    return repo


def _run(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(repo)],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("path", "target", "reason"),
    [
        pytest.param(".venv-link", "/home/dev/.venv", "absolute target", id="absolute"),
        pytest.param(
            "a/b/link",
            "../../../outside",
            "target resolves outside the repository",
            id="out-of-repo",
        ),
        pytest.param("win-link", "C:\\Users\\dev\\.venv", "absolute target", id="windows-drive"),
        pytest.param(
            "a/b/win-rel",
            "..\\..\\..\\outside",
            "target resolves outside the repository",
            id="backslash-escape",
        ),
    ],
)
def test_a_link_leaving_the_repository_fails_the_step(
    tmp_path: Path, path: str, target: str, reason: str
) -> None:
    repo = _repo(tmp_path, {path: target, "docs/ok": "../README.md"})

    result = _run(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    offenders = [line for line in result.stdout.splitlines() if line.startswith(f"[x] {path} ")]
    assert offenders == [f"[x] {path} -> {target}: {reason}. Remove it with: git rm -- {path}"]
    assert "docs/ok" not in result.stdout


def test_a_committed_absolute_link_fails_the_step(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {".venv-link": "/home/dev/.venv"}, commit=True)
    assert _git(repo, "ls-files", "-s", ".venv-link").startswith("120000 ")

    result = _run(repo)

    assert result.returncode == 1
    assert "[x] .venv-link -> /home/dev/.venv: absolute target." in result.stdout


@pytest.mark.parametrize(
    "links",
    [
        pytest.param({"docs/guide": "../README.md", "same": "README.md"}, id="in-repo-links"),
        pytest.param({}, id="no-links"),
    ],
)
def test_links_inside_the_repository_pass_the_step(tmp_path: Path, links: dict[str, str]) -> None:
    result = _run(_repo(tmp_path, links))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[x]" not in result.stdout


def test_a_bad_target_at_a_later_merge_stage_is_named_once(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {})
    ours = _git(repo, "hash-object", "-w", "--stdin", stdin="README.md")
    theirs = _git(repo, "hash-object", "-w", "--stdin", stdin="/abs")
    _git(
        repo,
        "update-index",
        "--index-info",
        stdin=(
            f"120000 {ours} 1\tconflicted\n"
            f"120000 {ours} 2\tconflicted\n"
            f"120000 {theirs} 3\tconflicted\n"
        ),
    )

    result = _run(repo)

    assert result.returncode == 1
    assert result.stdout.count("[x] conflicted -> /abs") == 1


def test_the_removal_command_names_only_the_offending_link(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"docs/*": "/abs", "docs/keep.md": "../README.md"})

    result = _run(repo)

    assert result.returncode == 1
    assert "Remove it with: git --literal-pathspecs rm -- 'docs/*'" in result.stdout


def test_the_removal_command_for_a_non_ascii_link_removes_exactly_that_link(
    tmp_path: Path,
) -> None:
    name = "caf\u00e9-link"
    # The display escape of the name is a different, valid file name: the
    # remedy must never reach it.
    decoy = "caf\\xe9-link"
    repo = _repo(tmp_path, {name: "/home/dev/.venv"})
    (repo / decoy).write_text("decoy\n", encoding="ascii")
    _git(repo, "add", "--", decoy)

    result = _run(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.isascii()
    [remedy] = [
        line.partition("Remove it with: ")[2]
        for line in result.stdout.splitlines()
        if "Remove it with: " in line
    ]
    subprocess.run(["bash", "-c", remedy], cwd=repo, capture_output=True, check=True)
    tracked = _git(repo, "-c", "core.quotepath=false", "ls-files").splitlines()
    assert name not in tracked
    assert decoy in tracked
