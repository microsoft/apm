"""Infer a shared project's team harness set when apm.yml declares no ``targets:``.

On a shared project the lockfile records only the TEAM's harnesses; any other
harness a developer has detected is a personal overlay that never enters the
lock (#5955). Without a declaration the team is inferred from what the team
already shares in git: the harnesses the committed ``apm.lock.yaml`` records,
plus the harnesses whose root marker (``.claude/``, ``CLAUDE.md``, ``.cursor/``
and so on) is git-tracked. Everything else detected is personal.

:func:`infer_team_set` is pure: callers pass the committed lock's deployment
records and the repo-relative paths ``git ls-files`` reports. It never touches
the filesystem, so an untracked ``.cursor/`` or a home ``~/.cursor`` cannot
leak into the team set.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from apm_cli.core.deployment_state import DeploymentRecord
from apm_cli.core.target_catalog import canonical_target_token

INFERRED_FROM_LOCK = "apm.lock.yaml (team)"
"""Provenance when the committed lock alone names the team."""

INFERRED_FROM_LOCK_AND_MARKERS = "apm.lock.yaml and git-tracked harness markers (team)"
"""Provenance when a git-tracked root marker added a harness the lock lacks."""

_PROJECT_SCOPE = "project"


@dataclass(frozen=True)
class InferredTeam:
    """The inferred team harness set and the provenance shown to the user."""

    team: frozenset[str]
    source: str


def infer_team_set(
    lock_records: Mapping[str, DeploymentRecord] | Iterable[DeploymentRecord] | None,
    tracked_root_markers: Iterable[str] | None,
) -> InferredTeam | None:
    """Return the team set shared through git, or ``None`` to keep today's behaviour.

    *lock_records* are the committed lock's deployment ledger records (a
    mapping keyed by locator key, or the records themselves); ``None`` means
    the project has no lock. *tracked_root_markers* are repo-relative POSIX
    paths from ``git ls-files``; ``None`` means the project is not in git.

    A lock-recorded harness is always team: it is never demoted to personal.
    Service rows (MCP, LSP, legacy) and user-scope rows are not harnesses.
    An empty lock with no tracked marker yields an empty team, not ``None``.
    """
    if lock_records is None or tracked_root_markers is None:
        return None
    from apm_cli.core.target_detection import _NON_HARNESS_LEDGER_TARGETS

    records = lock_records.values() if isinstance(lock_records, Mapping) else lock_records
    recorded = {
        canonical_target_token(record.locator.target)
        for record in records
        if _persisted_project_row(record.locator)
        and record.locator.target not in _NON_HARNESS_LEDGER_TARGETS
    }
    tracked = _tracked_harnesses(tracked_root_markers)
    source = INFERRED_FROM_LOCK if tracked <= recorded else INFERRED_FROM_LOCK_AND_MARKERS
    return InferredTeam(frozenset(recorded | tracked), source)


def _persisted_project_row(locator) -> bool:
    """Whether the ledger codec places *locator* in project scope by its PERSISTED scope
    (#6616): a user row at a path whose legacy scope is user too (.copilot/...) passes
    locator_in_scope alone, so it must also fail the user-scope test; a project row at
    such a path is still the team's. A personal harness never becomes team."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    if not DeploymentLedgerCodec.locator_in_scope(locator, _PROJECT_SCOPE):
        return False
    if DeploymentLedgerCodec.legacy_scope(locator.value) == _PROJECT_SCOPE:
        return True
    return not DeploymentLedgerCodec.locator_in_scope(locator, "user")


def _tracked_harnesses(paths: Iterable[str]) -> set[str]:
    """Harnesses with a root marker among the git-tracked *paths*."""
    from apm_cli.core.target_detection import SIGNAL_WHITELIST

    found: set[str] = set()
    for raw in paths:
        path = _repo_relative(raw)
        for target, kind, marker in SIGNAL_WHITELIST:
            if target in found:
                continue
            if path == marker or (kind == "dir" and path.startswith(marker + "/")):
                found.add(target)
    return found


def _repo_relative(path: str) -> str:
    """Normalize one ``git ls-files`` path: no leading ``./``, no trailing ``/``."""
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/")
