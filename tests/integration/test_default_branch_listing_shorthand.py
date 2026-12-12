"""#6014: a shorthand folder dependency with no ref resolves from the ref listing.

The reporter's shape (``owner/repo/path`` with no ``#ref``) and the manifest's
``git:`` + ``path:`` form parse to the same reference, and the real downloader
resolves it from one ``git ls-remote --symref`` with no clone at all.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-reference.unpinned_uses_remote_default"),
]


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=APM Test", "-c", "user.email=apm@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _local_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """github.com/acme/skills-repo routed to a local bare repo (default branch ``trunk``)."""
    work = tmp_path / "work"
    (work / "skills" / "alpha").mkdir(parents=True)
    (work / "skills" / "alpha" / "SKILL.md").write_text("alpha\n", encoding="ascii")
    _git("init", "-q", "-b", "trunk", str(work))
    _git("add", "-A", cwd=work)
    _git("commit", "-qm", "trunk", cwd=work)
    tip = _git("rev-parse", "HEAD", cwd=work)
    origin = tmp_path / "skills-repo.git"
    _git("clone", "-q", "--bare", str(work), str(origin))

    home = tmp_path / "home"
    home.mkdir()
    for key in ("GITHUB_TOKEN", "GITHUB_APM_PAT", "GH_TOKEN", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    remote = "https://github.com/acme/skills-repo"
    for index, value in enumerate((f"{remote}.git", remote)):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{index}", f"url.{origin.as_uri()}.insteadOf")
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{index}", value)
    return tip


def test_shorthand_without_a_ref_resolves_the_default_branch_without_cloning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tip = _local_origin(tmp_path, monkeypatch)
    remote = "https://github.com/acme/skills-repo"
    shorthand = DependencyReference.parse("acme/skills-repo/skills/alpha")
    manifest = DependencyReference.parse_from_dict({"git": remote, "path": "skills/alpha"})
    assert shorthand.reference is None and manifest.reference is None
    assert (shorthand.repo_url, shorthand.virtual_path, shorthand.host) == (
        manifest.repo_url,
        manifest.virtual_path,
        manifest.host,
    )

    downloader = GitHubPackageDownloader()
    clones: list[tuple] = []

    def refuse_clone(*args, **kwargs):
        clones.append(args)
        raise AssertionError("a default-branch lookup must not clone (#6014)")

    monkeypatch.setattr(downloader, "_clone_with_fallback", refuse_clone)
    resolved = downloader.resolve_git_reference(shorthand)
    assert clones == []
    assert resolved.resolved_commit == tip
    assert resolved.ref_name == "trunk"


def test_a_cross_host_listing_refusal_is_raised_without_a_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD C1: a typed refusal from the default-branch listing is never retried by a clone."""
    _local_origin(tmp_path, monkeypatch)
    real_git = shutil.which("git")
    assert real_git
    shim = tmp_path / "shim"
    shim.mkdir()
    calls = tmp_path / "calls.log"
    refusal = (
        "[x] acme/skills-repo: github.com redirected to elsewhere.example; "
        "not following with credentials. Pin the final URL."
    )
    (shim / "git").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'case " $* " in *" ls-remote "*|*" clone "*)\n'
        f'  echo "{refusal}" >&2; exit 128;;\n'
        "esac\n"
        f'exec "{real_git}" "$@"\n',
        encoding="ascii",
    )
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("GIT_PYTHON_GIT_EXECUTABLE", str(shim / "git"))
    monkeypatch.setattr("apm_cli.utils.git_env._git_executable", str(shim / "git"))

    downloader = GitHubPackageDownloader()
    with pytest.raises(RuntimeError) as raised:
        downloader.resolve_git_reference(DependencyReference.parse("acme/skills-repo/skills/alpha"))
    assert type(raised.value).__name__ == "GitCredentialOriginError", repr(raised.value)
    assert "github.com redirected to elsewhere.example" in str(raised.value)
    contacts = [
        line
        for line in calls.read_text(encoding="ascii").splitlines()
        if " ls-remote " in f" {line} " or " clone " in f" {line} "
    ]
    assert len(contacts) == 1 and " ls-remote " in f" {contacts[0]} ", contacts
