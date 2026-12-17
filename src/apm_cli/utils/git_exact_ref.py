"""Exact ref-to-commit resolution in a local repository, never a name expansion."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence

from apm_cli.utils import git_env
from apm_cli.utils.object_format import refuse_unsupported_object_id

_HEX_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _git_out(git: Sequence[str], env: dict[str, str], *args: str) -> str:
    result = git_env.run_git_text(
        [*git, *args],
        capture_output=True,
        timeout=30,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    return (result.stdout or "").strip() if result.returncode == 0 else ""


def _peeled_commit(git: Sequence[str], env: dict[str, str], oid: str) -> str | None:
    sha = _git_out(git, env, "rev-parse", "--verify", "--quiet", f"{oid}^{{commit}}").lower()
    refuse_unsupported_object_id(sha)
    return sha if _FULL_SHA_RE.match(sha) else None


def _listed_commit(git: Sequence[str], names: Sequence[str], env: dict[str, str]) -> str | None:
    """The commit of the first of *names* that exists exactly as a ref."""
    listing = _git_out(git, env, "for-each-ref", "--format=%(objectname) %(refname)", *names)
    found = {}
    for line in listing.splitlines():
        oid, _, refname = line.partition(" ")
        found[refname] = oid
    for name in names:
        if name in found:
            return _peeled_commit(git, env, found[name])
    return None


def exact_named_commit(git: Sequence[str], ref: str, env: dict[str, str]) -> str | None:
    """Resolve *ref* exactly in the repository *git* (a command prefix) addresses.

    A full commit resolves as itself. Any other name resolves as
    ``refs/heads/<ref>`` then ``refs/tags/<ref>`` (or a fully spelled
    ``refs/heads/`` or ``refs/tags/`` name), as Git prefers a ref; only when
    no such ref exists does a hex name expand as a unique commit
    abbreviation. Never a ``rev-parse`` name expansion, so a ref in another
    namespace cannot answer for *ref*.
    """
    if not ref:
        return None
    if _HEX_RE.match(ref) and len(ref) == 40:
        return _peeled_commit(git, env, ref.lower())
    if ref.startswith(("refs/heads/", "refs/tags/")):
        return _listed_commit(git, (ref,), env)
    if ref.startswith("refs/"):
        return None
    commit = _listed_commit(git, (f"refs/heads/{ref}", f"refs/tags/{ref}"), env)
    if commit is not None or not _HEX_RE.match(ref):
        return commit
    matches = _git_out(git, env, "rev-parse", f"--disambiguate={ref.lower()}").split()
    commits = [oid for oid in matches if _git_out(git, env, "cat-file", "-t", oid) == "commit"]
    return commits[0].lower() if len(commits) == 1 else None
