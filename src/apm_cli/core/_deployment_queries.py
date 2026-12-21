"""Read-only projections of recorded deployment evidence for the ledger codec."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.utils.path_security import (
    resolve_for_containment,
    resolved_relative_within,
    user_link_logical_path,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence, ValuesView

    from apm_cli.core.deployment_state import DeploymentRecord
    from apm_cli.deps.lockfile import LockFile


def locator_path(path: Path | str) -> Path:
    """*path* resolved for a locator; a followed user link keeps its spelling (#5578)."""
    path = Path(path)
    return user_link_logical_path(path) or resolve_for_containment(path)


def recorded_rows(lockfile: LockFile) -> ValuesView[DeploymentRecord] | None:
    """Return recorded rows, or None if the only possible evidence is legacy inference."""
    ledger = lockfile.deployment_ledger
    if not lockfile._deployments_present or ledger is None:
        return None
    return ledger.records.values()


def group_owner_records(
    records: Iterable[DeploymentRecord],
) -> dict[str, tuple[DeploymentRecord, ...]]:
    """Index already scope-filtered deployment rows by recorded owner."""
    grouped: dict[str, list[DeploymentRecord]] = {}
    for record in records:
        for owner in dict.fromkeys(record.owners):
            grouped.setdefault(owner, []).append(record)
    return {owner: tuple(rows) for owner, rows in grouped.items()}


class CallRoots:
    """Roots resolved at most once within ONE ledger call, then dropped with it.

    Lazy, so a root is observed exactly when it is first needed, as before;
    never stored on the ledger or reused by a later call.
    """

    def __init__(self) -> None:
        self._resolved: dict[str, Path] = {}

    def __call__(self, root: Path) -> Path:
        key = os.fspath(root)
        if key not in self._resolved:
            self._resolved[key] = locator_path(root)
        return self._resolved[key]


def _rebased_target(
    candidate: Path,
    checked: Sequence[tuple[Any, Path]],
) -> Any | None:
    """Retry *checked* (target, root) pairs with resolved HOME rebased to configured HOME.

    Called only after every normal root check missed, so normal (non-symlinked
    HOME) calls do zero extra HOME lookups or ``realpath`` calls.
    """
    from apm_cli.utils.path_security import _home_spellings, user_link_policy_active

    if not checked or not user_link_policy_active():
        return None
    home, real_home = _home_spellings()
    if not home or not real_home or home == real_home:
        return None
    prefix = real_home + os.sep
    for target, root in checked:
        text = os.path.abspath(root)
        if not text.startswith(prefix):
            continue
        logical_root = Path(home + text[len(real_home) :])
        if resolved_relative_within(candidate, locator_path(logical_root)) is not None:
            return target
    return None


def _skills_checked(ledger: Any, targets: Sequence[Any]) -> list[tuple[Any, Path]]:
    return [
        (target, target.skills_deploy_path(ledger.root))
        for target in targets
        if target.supports("skills")
    ]


def _write_checked(ledger: Any, targets: Sequence[Any]) -> list[tuple[Any, Path]]:
    checked: list[tuple[Any, Path]] = []
    for target in targets:
        checked.append((target, target.deploy_path(ledger.root)))
        if target.resolved_deploy_root is None:
            checked.extend(
                (target, ledger.root / mapping.deploy_root)
                for mapping in target.primitives.values()
                if mapping.deploy_root
            )
    return checked


def skills_locator(
    ledger: Any,
    path: Path,
    targets: Sequence[Any],
    roots: Callable[[Path], Path] | None = None,
    candidate: Path | None = None,
    *,
    _allow_rebase: bool = True,
) -> Any:
    """Locate *path* under a target's skills root (*candidate*: *path* resolved now)."""
    resolve_root = roots or locator_path
    if candidate is None:
        candidate = locator_path(path)
    checked = _skills_checked(ledger, targets)
    for target, skills_root in checked:
        if resolved_relative_within(candidate, resolve_root(skills_root)) is not None:
            return ledger._encode(candidate, target, roots(ledger.root) if roots else None)
    if _allow_rebase and (target := _rebased_target(candidate, checked)) is not None:
        return ledger._encode(candidate, target, roots(ledger.root) if roots else None)
    return None


def write_locator(
    ledger: Any,
    path: Path,
    targets: Sequence[Any],
    roots: Callable[[Path], Path] | None = None,
    candidate: Path | None = None,
) -> Any:
    """Locate a final-rendered write inside a target's roots, resolving *path* once."""
    resolve_root = roots or locator_path
    if candidate is None:
        candidate = locator_path(path)
    locator = skills_locator(ledger, path, targets, roots, candidate, _allow_rebase=False)
    if locator is not None:
        return locator
    checked = _write_checked(ledger, targets)
    for target, root in checked:
        if resolved_relative_within(candidate, resolve_root(root)) is not None:
            return ledger._encode(candidate, target, roots(ledger.root) if roots else None)
    if (
        target := _rebased_target(candidate, [*_skills_checked(ledger, targets), *checked])
    ) is not None:
        return ledger._encode(candidate, target, roots(ledger.root) if roots else None)
    return None
