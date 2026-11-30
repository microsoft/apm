"""A Git host that answers without a ref listing fails by name (#5620).

Git falls back to the dumb-HTTP protocol when ``info/refs`` answers 200 with a
page that is not a ref advertisement. Depending on the Git version the clone
then fails ("not valid: is this a git repository?") or succeeds empty. Both
end in one named error: the dependency, the host, and that the server did not
answer as a Git smart-HTTP endpoint, never a raw subprocess error or a scratch
clone path.
"""

from __future__ import annotations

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

    message = str(raised.value)
    assert _NAMED in message and "git.example.org" in message and "acme/rules" in message
    assert "rev-parse" not in message
    assert scratch and not any(path in message for path in scratch)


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

    assert _NAMED in message and "git.example.org" in message and "acme/rules" in message
    assert scratch not in message and "Cloning into" not in message
