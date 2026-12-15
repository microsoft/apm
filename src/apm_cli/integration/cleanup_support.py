"""Leaf helpers for stale-file cleanup: outcome constants, claim keys and member checks.

Moved verbatim from ``cleanup.py`` for file-length headroom; ``cleanup``
re-exports every name, so callers keep importing from there.
"""

from __future__ import annotations

import copy
import os
import posixpath
import shlex
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.remediation import (
    UNINSTALL_EVIDENCE_REINSTALL,
    UNINSTALL_EVIDENCE_REMOVE,
    UNINSTALL_EVIDENCE_TRUST_LOCKFILE,
)
from apm_cli.integration import write_seam
from apm_cli.utils.file_ops import retry_on_sharing_violation

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile


EDITED = "edited"


UNPROVEN = "unproven"


UNREADABLE = "unreadable"


# A member of a claimed directory replaced by a symlink: cleanup keeps the directory (#4451).
SYMLINKED = "symlinked"


def _claim_key(path: str) -> str:
    """One spelling per claimed file for consent's hash, owner and refusal keys (#4295).

    Backslashes become ``/`` and ``.`` segments and trailing slashes go, so
    every spelling the cleanup validation accepts for a file shares one key.
    """
    scheme, sep, rest = path.replace("\\", "/").rpartition("://")
    normalized = posixpath.normpath(rest) if rest else rest
    return f"{scheme}{sep}{'' if normalized == '.' else normalized}"


def _recorded_owner_hashes(lockfile: LockFile) -> dict[str, frozenset[str]]:
    """Map each owned path to every hash apm.lock.yaml records for it under its owners."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    owners = set(lockfile.dependencies)
    hashes: dict[str, set[str]] = {}
    for record in DeploymentLedgerCodec.from_lockfile(lockfile).records.values():
        if record.content_hash and owners.intersection(record.owners):
            hashes.setdefault(_claim_key(record.locator.value), set()).add(record.content_hash)
    for dependency in lockfile.dependencies.values():
        for path, content_hash in dependency.deployed_file_hashes.items():
            if content_hash:
                # One spelling per file, as cleanup looks it up (#4295).
                hashes.setdefault(_claim_key(path), set()).add(content_hash)
    return {path: frozenset(values) for path, values in hashes.items()}


def _locked_subset(lockfile: LockFile, owner: str) -> LockFile:
    """Return *lockfile* narrowed to *owner* and the local parents anchoring it."""
    subset = copy.deepcopy(lockfile)
    keep = {owner}
    by_url = {dependency.repo_url: key for key, dependency in subset.dependencies.items()}
    parent = subset.dependencies[owner].resolved_by if owner in subset.dependencies else None
    while parent and by_url.get(parent) not in (None, *keep):
        keep.add(by_url[parent])
        parent = subset.dependencies[by_url[parent]].resolved_by
    for key in list(subset.dependencies):
        if key not in keep:
            del subset.dependencies[key]
    return subset


def _is_skill_directory_entry(rel_path: str) -> bool:
    """Return True when *rel_path* matches a skill directory pattern.

    Skill directories are deployed under ``<skills root>/<name>`` where the
    skills root is a target's ``<root>/<subdir>`` (e.g. ``.github/skills``,
    ``agent-data/workflows``).  The path must have exactly one component after
    the skills root (the skill name) to qualify -- deeper entries or the
    skills root itself do not match.
    """
    from apm_cli.integration.targets import skills_root_prefixes

    # Legacy ``deployed_skills`` migrations record directories with a trailing slash.
    normalized = rel_path.replace("\\", "/").rstrip("/")
    parent, _, name = normalized.rpartition("/")
    if not name:
        return False
    if parent in skills_root_prefixes():
        return True
    # Legacy/foreign roots (cowork URIs, bespoke prefixes): ``<prefix>/skills/<name>``.
    parts = Path(rel_path).parts
    if len(parts) < 3:
        return False
    try:
        skills_idx = parts.index("skills")
    except ValueError:
        return False
    return skills_idx == len(parts) - 2 and skills_idx >= 1


class _GateChanged(Exception):
    """A deletion gate failed on a retry; ``record`` writes the kept/rejected outcome."""

    def __init__(self, record: Callable[[], None]) -> None:
        super().__init__("deletion gate changed during retry")
        self.record = record


def _unlink_rechecked(target: Path, recheck: Callable[[], Callable[[], None] | None]) -> None:
    """Unlink *target*, re-running the deletion gates before every retry (#5441).

    A held file may be rewritten while the retry waits, so the same gates that
    authorized the first attempt must authorize each later one. *recheck*
    returns None while they pass, else the callable recording the outcome.
    """
    attempts = 0

    def attempt() -> None:
        nonlocal attempts
        if attempts:
            record = recheck()
            if record is not None:
                raise _GateChanged(record)
        attempts += 1
        write_seam.unlink(target)

    retry_on_sharing_violation(attempt, "unlink")


def _member_still_safe(skill_dir: Path, member: Path) -> bool:
    """Return whether *member* is still a regular file inside *skill_dir*, via no link."""
    from apm_cli.utils.path_security import PathTraversalError, ensure_path_within

    try:
        if member.is_symlink() or not member.is_file():
            return False
        if not _member_parents_safe(skill_dir, member):
            return False
        ensure_path_within(member, skill_dir)
    except (OSError, PathTraversalError):
        return False
    return True


def _member_parents_safe(skill_dir: Path, member: Path) -> bool:
    """Return whether *member* is reached from *skill_dir* through no symlinked directory."""
    try:
        if skill_dir.is_symlink():
            return False
        parent = member.parent
        while parent != skill_dir:
            if parent.is_symlink() or parent == parent.parent:
                return False
            parent = parent.parent
    except OSError:
        return False
    return True


def _emit_dir_failure(diagnostics, rel_path, exc, dep_key, failed_path_retained):
    """Emit a diagnostic for a failed directory removal."""
    if failed_path_retained:
        diagnostics.warn(
            (
                f"Could not remove skill directory {rel_path}: {exc}. "
                "Path retained in lockfile; will retry on next "
                "'apm install'."
            ),
            package=dep_key,
        )
    else:
        diagnostics.warn(
            (
                f"Could not remove skill directory {rel_path}: {exc}. "
                "The owning package is no longer in apm.yml -- "
                "remove the directory manually."
            ),
            package=dep_key,
        )


_REFUSAL_REASONS = {
    UNPROVEN: "no local deployment receipt or render of the locked package version",
    EDITED: "edited since APM deployed it",
    UNREADABLE: "its content could not be read to verify it",
    SYMLINKED: "replaced by a symbolic link, so its directory cannot be removed",
}


def refusal_reason(verdict: str) -> str:
    """Name why deployment evidence does not authorize deleting a file."""
    return _REFUSAL_REASONS.get(verdict, _REFUSAL_REASONS[UNPROVEN])


def uninstall_evidence_remedies(
    *, user_scope: bool, trust_lockfile: bool = False, packages: Iterable[str] = ()
) -> tuple[str, ...]:
    """Return the runnable remedies when uninstall lacks deletion evidence.

    The ``--trust-lockfile`` remedy is offered only when *trust_lockfile*: at
    least one refused file is deletable under that consent (#4295). It reruns
    the uninstall of *packages*, the identifiers the user passed.
    """
    remove = UNINSTALL_EVIDENCE_REMOVE
    reinstall = UNINSTALL_EVIDENCE_REINSTALL
    trust = UNINSTALL_EVIDENCE_TRUST_LOCKFILE
    if user_scope:
        reinstall = reinstall.with_command("apm install -g")
        remove = remove.with_command("apm uninstall -g")
        trust = trust.with_command("apm uninstall -g {packages} --trust-lockfile")
    trust = trust.bind(packages=" ".join(shlex.quote(package) for package in packages))
    reinstall = reinstall.bind(uninstall=remove.command)
    remedies = (reinstall.sentence(), remove.sentence())
    return (*remedies, trust.sentence()) if trust_lockfile else remedies


def _cowork_gate_passes(stale_path: str, cowork_root: Path, resolved_root: Path) -> bool:
    """Whether a cowork entry still resolves inside its (originally resolved) cowork root."""
    from ..utils.path_security import ensure_path_within_resolved
    from .copilot_cowork_paths import cowork_locator

    try:
        locator = cowork_locator(stale_path, cowork_root, reject_linked_ancestors=True)
        ensure_path_within_resolved(locator.parent, resolved_root)
    except Exception:
        return False
    return True


def inside_own_source(dep_key: str, project_root: Path, rel_path: str) -> bool:
    """Whether *rel_path* is, or lies inside, the source folder of local dependency *dep_key*.

    A local dependency is keyed by its path (``./x``, ``~/x``, an absolute path or
    ``local:<anchored>``, absolute or not); any other key returns ``False``. The
    comparison is lexical, on normalized project-relative POSIX paths, so cleanup
    makes no extra filesystem calls. It is case-folded: on a case-insensitive
    filesystem a differently cased spelling is the same folder, and a false match
    only releases a claim, never deletes a file.
    """
    anchored = dep_key.startswith("local:")
    raw = dep_key.removeprefix("local:").replace("\\", "/")
    expanded = os.path.expanduser(raw)  # user-scope keys such as ~/skills/x
    if Path(expanded).is_absolute():
        try:
            raw = os.path.relpath(expanded, project_root).replace("\\", "/")
        except ValueError:  # another Windows drive is never inside the project
            return False
    elif not anchored and not raw.startswith(("./", "../")):
        return False
    source = posixpath.normpath(raw).casefold()
    path = posixpath.normpath(rel_path.replace("\\", "/").rstrip("/")).casefold()
    return (
        source not in (".", "..")
        and not source.startswith("../")
        and (path == source or path.startswith(source + "/"))
    )
