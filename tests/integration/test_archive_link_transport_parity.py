"""One package with links lands the same through git, zip and tar.gz (#3110).

Each shape is one real commit. Git installs it from a checkout whose links
Git wrote as link text, materialized by ``git_sparse``; the zip and tar.gz
transports extract that commit's own ``git archive`` output with links
materialized from the member table. The ``transport_parity`` oracle holds
every transport to the same outcome class, deployed bytes, executable bits
and ``content_hash``, and to writing no filesystem link. A refusal extracts
nothing.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from apm_cli.utils.archive import ArchiveError, safe_extract_tar, safe_extract_zip
from apm_cli.utils.content_hash import compute_package_hash
from apm_cli.utils.git_env import git_symlink_pin_args
from apm_cli.utils.git_sparse import materialize_tracked_symlinks
from tests.lifecycle.oracles import (
    TransportOutcome,
    link_refusal_class,
    transport_parity,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-archive-extraction-limits", "req-sc-004", "req-sc-002"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks build the fixture"),
    pytest.mark.skipif(shutil.which("git") is None, reason="git required"),
]

# Path -> bytes (a file), ("x", bytes) (an executable), ("->", target) (a
# link) or ("=>", target) (a hard link: a copy in Git, a link member in tar).
_BASE: dict[str, object] = {
    "CLAUDE.md": b"# agents\n",
    "docs/a.md": b"a\n",
    "docs/deep/b.md": b"b\n",
    "bin/run.sh": ("x", b"#!/bin/sh\necho run\n"),
}
SHAPES: dict[str, dict[str, object]] = {
    "file-link": {"AGENTS.md": ("->", "CLAUDE.md")},
    "dir-link": {"guide": ("->", "docs")},
    "chain": {"one.md": ("->", "two.md"), "two.md": ("->", "docs/a.md")},
    "executable-link": {"run": ("->", "bin/run.sh")},
    "link-through-dir-link": {"guide": ("->", "docs"), "b.md": ("->", "guide/deep/b.md")},
    "hard-link": {"AGENTS.md": ("=>", "CLAUDE.md")},
    "escape": {"AGENTS.md": ("->", "../outside.md")},
    "absolute": {"AGENTS.md": ("->", "/etc/passwd")},
    "broken": {"AGENTS.md": ("->", "missing.md")},
    "loop": {"one": ("->", "two"), "two": ("->", "one")},
}


def _git(env: dict[str, str], *args: str, cwd: Path) -> bytes:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
    ).stdout


def _commit(root: Path, shape: dict[str, object], env: dict[str, str]) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(env, "init", "-q", "--initial-branch=main", cwd=repo)
    for path, spec in {**_BASE, **shape}.items():
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(spec, bytes):
            file.write_bytes(spec)
        elif spec[0] == "x":
            file.write_bytes(spec[1])
            file.chmod(0o755)
        elif spec[0] == "->":
            os.symlink(spec[1], file)
        else:
            file.write_bytes(_BASE[spec[1]])
    _git(env, "add", "-A", cwd=repo)
    _git(env, "commit", "-q", "-m", "shape", cwd=repo)
    return repo


def _observe(root: Path, refusal: str | None) -> TransportOutcome:
    if refusal is not None:
        # Fail closed: a refusal leaves nothing behind.
        assert not root.exists() or not any(root.rglob("*")), sorted(root.rglob("*"))
        return TransportOutcome({}, None, refusal)
    files = {
        p.relative_to(root).as_posix(): (p.read_bytes(), bool(p.stat().st_mode & 0o100))
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }
    links = tuple(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink())
    return TransportOutcome(files, compute_package_hash(root), None, links)


def _by_git(repo: Path, root: Path, env: dict[str, str]) -> TransportOutcome:
    _git(env, *git_symlink_pin_args(), "clone", "-q", str(repo), str(root), cwd=repo.parent)
    try:
        materialize_tracked_symlinks("git", root, None, env=env)
    except Exception as exc:
        shutil.rmtree(root)
        return _observe(root, link_refusal_class(str(exc)))
    shutil.rmtree(root / ".git")
    return _observe(root, None)


def _extract(root: Path, extract: Callable[[Path], object]) -> TransportOutcome:
    try:
        extract(root)
    except ArchiveError as exc:
        return _observe(root, link_refusal_class(str(exc)))
    return _observe(root, None)


def _hard_links_as_members(data: bytes, shape: dict[str, object]) -> bytes:
    """Rewrite the shape's hard links as tar hard-link members of their targets."""
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source,
        tarfile.open(fileobj=out, mode="w:gz") as tar,
    ):
        for member in source.getmembers():
            spec = shape.get(member.name)
            if isinstance(spec, tuple) and spec[0] == "=>":
                member.type, member.linkname, member.size = tarfile.LNKTYPE, spec[1], 0
                tar.addfile(member)
            else:
                tar.addfile(member, source.extractfile(member) if member.isreg() else None)
    return out.getvalue()


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_every_transport_lands_the_same_package(tmp_path: Path, shape: str) -> None:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    repo = _commit(tmp_path, SHAPES[shape], env)
    zipped = _git(env, "archive", "--format=zip", "HEAD", cwd=repo)
    tarred = _hard_links_as_members(
        _git(env, "archive", "--format=tar.gz", "HEAD", cwd=repo), SHAPES[shape]
    )

    def by_zip(root: Path) -> None:
        with zipfile.ZipFile(io.BytesIO(zipped)) as zf:
            safe_extract_zip(zf, root, error_type=ArchiveError, materialize_links=True)

    def by_tar(root: Path) -> None:
        with tarfile.open(fileobj=io.BytesIO(tarred), mode="r:gz") as tar:
            safe_extract_tar(tar, root, error_type=ArchiveError, materialize_links=True)

    outcomes = {
        "git": _by_git(repo, tmp_path / "git", env),
        "zip": _extract(tmp_path / "zip", by_zip),
        "tar.gz": _extract(tmp_path / "tar", by_tar),
    }

    assert transport_parity(outcomes) == []
    expected = {"escape", "absolute", "broken", "loop"}
    assert (outcomes["git"].refusal is not None) == (shape in expected), outcomes["git"]
    if shape == "absolute":
        assert outcomes["git"].refusal == "escape"
    if shape == "file-link":
        assert outcomes["zip"].files["AGENTS.md"] == (b"# agents\n", False)
    if shape == "executable-link":
        assert outcomes["tar.gz"].files["run"][1] is True
