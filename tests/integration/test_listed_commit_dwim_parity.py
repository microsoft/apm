"""A ``heads/x`` or ``tags/x`` ref resolves from a listing the way Git resolves it.

gitrevisions(7) tries ``refs/<ref>``, then ``refs/tags/<ref>``, then
``refs/heads/<ref>``: ``heads/dev`` names ``refs/heads/dev`` even when a branch
literally called ``heads/dev`` (``refs/heads/heads/dev``) also exists. The
listing fallback (Azure DevOps, generic hosts, throttled APIs) must pick the
same commit ``git rev-parse`` picks on the same repository.
"""

from __future__ import annotations

import subprocess

import pytest

from apm_cli.deps.git_reference_resolver import _listed_commit
from apm_cli.deps.git_remote_ops import HEAD_LISTING_PATTERNS, parse_ls_remote_output
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-source.ref_cache_coherent"),
]

_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]


def _git(*args: str) -> str:
    return subprocess.run([*_GIT, *args], check=True, capture_output=True, text=True).stdout.strip()


def _origin(tmp_path, refs: dict[str, int]):
    """A bare repository whose *refs* point at the 1st, 2nd, ... commit."""
    work, bare = tmp_path / "work", tmp_path / "origin.git"
    _git("init", "-q", "-b", "main", str(work))
    commits = []
    for index in range(max(refs.values()) + 1):
        _git("-C", str(work), "commit", "-q", "--allow-empty", "-m", f"c{index}")
        commits.append(_git("-C", str(work), "rev-parse", "HEAD"))
    _git("clone", "-q", "--bare", str(work), str(bare))
    for name, index in refs.items():
        _git("--git-dir", str(bare), "update-ref", name, commits[index])
    return bare


@pytest.mark.parametrize(
    ("ref", "refs"),
    [
        ("heads/dev", {"refs/heads/dev": 0, "refs/heads/heads/dev": 1}),
        ("heads/dev", {"refs/heads/heads/dev": 1}),
        ("tags/v1", {"refs/tags/v1": 0, "refs/heads/tags/v1": 1}),
        ("tags/v1", {"refs/heads/tags/v1": 1}),
    ],
    ids=["both-heads", "literal-heads-only", "both-tags", "literal-tags-only"],
)
def test_listing_resolves_like_git_rev_parse(tmp_path, ref, refs) -> None:
    bare = _origin(tmp_path, refs)
    expected = _git("--git-dir", str(bare), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    listing = subprocess.run(
        ["git", "ls-remote", "--symref", str(bare), *HEAD_LISTING_PATTERNS],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    dep = DependencyReference.parse(f"dev.azure.com/contoso/proj/repo/prompts/t.prompt.md#{ref}")

    assert expected
    assert _listed_commit(dep, ref, parse_ls_remote_output(listing)) == expected
