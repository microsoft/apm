"""A Git host that answers without a ref listing fails by name (#5620).

Git falls back to the dumb-HTTP protocol when ``info/refs`` answers 200 with a
page that is not a ref advertisement. Depending on the Git version the clone
then fails ("not valid: is this a git repository?") or succeeds empty. Both
end in one named error: the dependency, the host, and that the server did not
answer as a Git smart-HTTP endpoint, never a raw subprocess error or a scratch
clone path.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.bare_cache import build_clone_failure_message
from apm_cli.deps.git_reference_resolver import NotAGitEndpointError
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_NAMED = "did not answer as a Git smart-HTTP endpoint"


def _assert_named_error(message: str, *, leaked: list[str]) -> None:
    """The user-visible error names the host and repository and leaks no scratch path."""
    assert _NAMED in message, message
    assert re.search(r"\bgit\.example\.org returned no ", message), message
    assert re.search(r"\bfor acme/rules\b", message), message
    assert "rev-parse" not in message and "Cloning into" not in message, message
    assert not any(path in message for path in leaked), message


def _downloader() -> GitHubPackageDownloader:
    auth = MagicMock()
    ctx = MagicMock()
    ctx.token = None
    auth.resolve.return_value = ctx
    return GitHubPackageDownloader(auth_resolver=auth)


@pytest.mark.parametrize("ref", [None, "main", "0123456789abcdef0123456789abcdef01234567"])
def test_an_empty_clone_raises_the_named_error(tmp_path: Path, ref) -> None:
    downloader = _downloader()
    dep = DependencyReference(repo_url="acme/rules", host="git.example.org", reference=ref)
    scratch: list[str] = []

    def empty_clone(_url, target, **_kwargs):
        scratch.append(str(target))
        subprocess.run(["git", "init", "-q", str(target)], check=True, capture_output=True)

    with (
        patch.object(downloader, "_clone_with_fallback", side_effect=empty_clone),
        pytest.raises(NotAGitEndpointError) as raised,
    ):
        downloader._refs.resolve(dep)

    assert scratch
    _assert_named_error(str(raised.value), leaked=scratch)
    assert "(empty repository or not a Git endpoint)" in str(raised.value)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.parametrize("kind", ["branch", "tag", "sha"])
def test_a_dangling_head_still_resolves_a_declared_ref(tmp_path: Path, kind: str) -> None:
    """No new rejection: HEAD -> master while only main exists; #main, #v1 and a sha pin
    each resolve to their commit, as in v0.39.2."""
    work, bare = tmp_path / "work", tmp_path / "origin.git"
    _git("init", "-q", "-b", "main", str(work))
    _git("-C", str(work), "commit", "-q", "--allow-empty", "-m", "a")
    tip = _git("-C", str(work), "rev-parse", "HEAD")
    _git("-C", str(work), "tag", "v1")
    _git("clone", "-q", "--bare", str(work), str(bare))
    _git("--git-dir", str(bare), "symbolic-ref", "HEAD", "refs/heads/master")
    downloader = _downloader()
    ref = {"branch": "main", "tag": "v1", "sha": tip}[kind]
    dep = DependencyReference(repo_url="acme/rules", host="git.example.org", reference=ref)

    def real_clone(_url, target, **kwargs):
        options = []
        if kwargs.get("branch"):
            options += ["--branch", kwargs["branch"]]
        if kwargs.get("depth"):
            options += ["--depth", str(kwargs["depth"])]
        _git("clone", "-q", *options, bare.resolve().as_uri(), str(target))

    with patch.object(downloader, "_clone_with_fallback", side_effect=real_clone):
        resolved = downloader._refs.resolve(dep)

    assert resolved.resolved_commit == tip
    assert (bare / "HEAD").read_text(encoding="ascii").strip() == "ref: refs/heads/master"


def test_a_dumb_http_refusal_names_the_dependency_without_the_scratch_path() -> None:
    scratch = "/tmp/apm-scratch/tmpabc123"
    error = subprocess.CalledProcessError(
        128,
        ["git", "clone", "https://git.example.org/acme/rules.git", scratch],
        stderr=(
            f"Cloning into '{scratch}'...\n"
            "fatal: https://git.example.org/acme/rules.git/info/refs not valid: "
            "is this a git repository?\n"
        ),
    )
    dep = DependencyReference(repo_url="acme/rules", host="git.example.org")
    plan = SimpleNamespace(strict=True, attempts=[SimpleNamespace(label="HTTPS", scheme="https")])

    message = build_clone_failure_message(
        repo_url_base="acme/rules",
        plan=plan,
        dep_ref=dep,
        dep_host="git.example.org",
        is_ado=False,
        is_generic=True,
        has_ado_token=False,
        has_token=False,
        auth_resolver=MagicMock(),
        configured_github_host="",
        default_host_fn=lambda: "github.com",
        last_error=error,
        last_attempt_scheme="https",
    )

    _assert_named_error(message, leaked=[scratch])
