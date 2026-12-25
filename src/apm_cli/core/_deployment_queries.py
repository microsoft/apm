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


def receipt_owned(session: Any, path: Path, owner: str) -> str | None:
    """The hash this installation receipted at *path* for *owner*, else None (#7990).

    One lookup in the session's physical-path index, as ``receipt_held`` does, so a
    caller asks per member without scanning every receipt. A proven owner rename the
    install admitted is read first, as the session's baseline reads it.
    """
    from apm_cli.utils.realpath import resolve_path

    key = session._physical_keys.get(resolve_path(path).as_posix(), "")
    alias = session._aliases.get(key)
    record = alias[0] if alias is not None else session._records.get(key)
    return record.content_hash if record is not None and owner in record.owners else None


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


def _matched(
    candidate: Path,
    checked: Sequence[tuple[Any, Path]],
    resolve_root: Callable[[Path], Path],
) -> tuple[Any, Path, Path] | None:
    """``(target, root, resolved root)`` of the first *checked* root holding *candidate*.

    Only after every root missed is each retried with resolved HOME spelled as
    configured HOME (``logical_home_path``), so a call without a symlinked HOME
    does no extra work. Every root, rebased ones included, is resolved through
    *resolve_root*: once per ledger call (#7488).
    """
    from apm_cli.utils.path_security import logical_home_path

    for target, root in checked:
        resolved = resolve_root(root)
        if resolved_relative_within(candidate, resolved) is not None:
            return target, root, resolved
    for target, root in checked:
        logical_root = logical_home_path(root)
        if logical_root is None:
            continue
        resolved = resolve_root(logical_root)
        if resolved_relative_within(candidate, resolved) is not None:
            return target, logical_root, resolved
    return None


def _encode_match(ledger: Any, candidate: Path, match: tuple[Any, Path, Path], roots: Any) -> Any:
    """Encode *candidate*, found under *match*'s root.

    A candidate reached through a link the encoder cannot spell (a resolved
    HOME spelled ``/private/var`` beside a configured ``/var``) is spelled under
    the matched root instead, when that root and its resolution are one
    physical folder: the identity ``ci_checks._claim_place`` judges claims by.
    """
    from apm_cli.utils.path_security import physical_identity

    target, root, resolved = match
    try:
        return ledger._encode(candidate, target, roots(ledger.root) if roots else None)
    except RuntimeError:
        relative = resolved_relative_within(candidate, resolved)
        if relative is None or physical_identity(root) != physical_identity(resolved):
            raise
        spelled = Path(os.path.abspath(root)) / relative
        return ledger._encode(spelled, target, Path(os.path.abspath(ledger.root)))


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
) -> Any:
    """Locate *path* under a target's skills root (*candidate*: *path* resolved now)."""
    resolve_root = roots or locator_path
    if candidate is None:
        candidate = locator_path(path)
    match = _matched(candidate, _skills_checked(ledger, targets), resolve_root)
    return None if match is None else _encode_match(ledger, candidate, match, roots)


def write_locator(
    ledger: Any,
    path: Path,
    targets: Sequence[Any],
    roots: Callable[[Path], Path] | None = None,
    candidate: Path | None = None,
) -> Any:
    """Locate a final-rendered write inside a target's roots, resolving *path* once.

    The skills lookup, its HOME rebase included, completes before any general
    root is tried: a general root (Claude's at ``CLAUDE_CONFIG_DIR=$HOME``) never
    claims a skill another target's skills root holds (#7488).
    """
    resolve_root = roots or locator_path
    if candidate is None:
        candidate = locator_path(path)
    locator = skills_locator(ledger, path, targets, roots, candidate)
    if locator is not None:
        return locator
    match = _matched(candidate, _write_checked(ledger, targets), resolve_root)
    return None if match is None else _encode_match(ledger, candidate, match, roots)
