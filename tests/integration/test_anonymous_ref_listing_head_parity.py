"""In-process HEAD listing equals ``git ls-remote --symref`` byte for byte (#5560).

A local bare repository's v0 advertisement is parsed in process and compared
with git's own ``ls-remote --symref <url> HEAD refs/heads/* refs/tags/*``.
"""

from __future__ import annotations

import subprocess as arl_subprocess

import pytest

from apm_cli.deps import anonymous_ref_listing as arl

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-ls-remote-tag-commits"),
]


def _pkt(text: str) -> bytes:
    raw = text.encode("ascii")
    return f"{len(raw) + 4:04x}".encode("ascii") + raw


def test_head_listing_is_byte_identical_to_git_ls_remote_symref(tmp_path):
    """#5560: the in-process answer equals ``git ls-remote --symref url HEAD refs/heads/* refs/tags/*``."""
    from apm_cli.deps.git_remote_ops import HEAD_LISTING_PATTERNS, default_branch_commit

    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    work, bare = tmp_path / "work", tmp_path / "origin.git"
    arl_subprocess.run([*git, "init", "-q", "-b", "trunk", str(work)], check=True)
    arl_subprocess.run(
        [*git, "-C", str(work), "commit", "-q", "--allow-empty", "-m", "a"], check=True
    )
    arl_subprocess.run([*git, "-C", str(work), "tag", "-a", "v1", "-m", "v1"], check=True)
    arl_subprocess.run([*git, "-C", str(work), "branch", "feature/HEAD"], check=True)
    arl_subprocess.run([*git, "clone", "-q", "--bare", str(work), str(bare)], check=True)
    advertised = arl_subprocess.run(
        ["git", "upload-pack", "--stateless-rpc", "--advertise-refs", str(bare)],
        check=True,
        capture_output=True,
    ).stdout
    data = _pkt("# service=git-upload-pack\n") + b"0000" + advertised
    listed = arl_subprocess.run(
        ["git", "ls-remote", "--symref", str(bare), *HEAD_LISTING_PATTERNS],
        check=True,
        capture_output=True,
        text=True,
    ).stdout

    out = arl.parse_advertisement(data, ("refs/tags/", "refs/heads/"), head=True)

    assert out == listed
    tip = arl_subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", "refs/heads/trunk"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert default_branch_commit(out) == tip
