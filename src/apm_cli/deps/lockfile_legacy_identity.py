"""Lock rows an earlier APM keyed by a GITHUB_HOST fold, and their re-key (#5965).

APM before 0.40.2 folded a GitHub Enterprise Server path while GITHUB_HOST
named the host. Such a row loads under the declared spelling it recorded; the
references to its old key move through the #5418 re-key owner
(:mod:`apm_cli.core.deployment_reanchor`), and the next install writes it once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..models.dependency.identity import build_dependency_unique_key

if TYPE_CHECKING:
    from .lockfile import LockedDependency, LockFile


class LegacyKeyView:
    """A re-keyed row under the key an earlier APM recorded for it (#5965)."""

    def __init__(self, row: LockedDependency, key: str) -> None:
        self._row, self._key = row, key

    def get_unique_key(self) -> str:
        return self._key

    def __getattr__(self, name: str) -> Any:
        return getattr(self._row, name)


def legacy_folded_renames(
    dependencies: list[LockedDependency],
) -> tuple[dict[str, str], dict[str, str]]:
    """Old key -> key now, and old repo path -> path now, of legacy folded rows (#5965).

    The key map is the one rename map the #5418 re-key owner applies
    (:mod:`apm_cli.core.deployment_reanchor`). A repository path is a parent
    reference only in a lock without replacements, and only an unambiguous
    one moves.
    """
    rekeyed: dict[str, str] = {}
    paths: dict[str, set[str]] = {}
    for dep in dependencies:
        legacy = getattr(dep, "legacy_folded_repo_url", None)
        if legacy is not None:
            old = build_dependency_unique_key(
                legacy,
                host=dep.host,
                port=dep.port,
                source=dep.source,
                local_path=dep.local_path,
                is_virtual=dep.is_virtual,
                virtual_path=dep.virtual_path,
                registry_prefix=dep.registry_prefix,
                declaring_parent=dep.declaring_parent,
                anchored_local_path=dep.anchored_local_path,
            )
            rekeyed[old] = dep.get_unique_key()
            dep.legacy_unique_key = old
            paths.setdefault(legacy, set()).add(dep.repo_url)
    _refuse_duplicates(dependencies, rekeyed)
    current = {dep.repo_url for dep in dependencies}
    unambiguous = {
        old: next(iter(new)) for old, new in paths.items() if len(new) == 1 and old not in current
    }
    return rekeyed, unambiguous


def _refuse_duplicates(dependencies: list[LockedDependency], rekeyed: dict[str, str]) -> None:
    """Refuse a legacy row whose key now is another row's, before any change.

    Merging them would let one row's receipts vouch for the other's bytes.
    """
    from collections import Counter

    from ..core.remediation import LOCKFILE_UNREADABLE
    from ..utils.diagnostics import printable_ascii_text
    from .lockfile import LockfileFormatError

    keys = Counter(dep.get_unique_key() for dep in dependencies)
    for old, new in sorted(rekeyed.items()):
        if keys[new] > 1:
            label, legacy = printable_ascii_text(new), printable_ascii_text(old)
            raise LockfileFormatError(
                f"apm.lock.yaml records package {label} twice: as {legacy} and as "
                f"{label}. " + LOCKFILE_UNREADABLE.bind(lockfile="apm.lock.yaml").sentence()
            )


def legacy_keyed_view(lock: LockFile) -> LockFile:
    """A copy of *lock* under the keys an earlier APM recorded, to prove its receipts."""
    import copy

    from ..core.deployment_reanchor import rekey_rows, rename_ledger_owners

    inverse = {new: old for old, new in lock.legacy_identity_renames.items()}
    view = copy.deepcopy(lock)
    rekey_rows(view, inverse)
    rename_ledger_owners(view, inverse)
    return view


def apply_legacy_folded_renames(
    lock: LockFile, renames: dict[str, str], parent_paths: dict[str, str]
) -> None:
    """Move every parent reference to a legacy folded key, as the #5418 re-key does."""
    from ..core.deployment_reanchor import rekey_requests, rekey_rows

    rekey_rows(lock, renames)
    for row in lock.dependencies.values():
        rekey_requests(row.replacement, renames)
        if lock.replacements is None and row.resolved_by in parent_paths:
            row.resolved_by = parent_paths[row.resolved_by]
