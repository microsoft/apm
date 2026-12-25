"""Helpers of :mod:`apm_cli.deps.lockfile`, kept here so that module stays under the length cap.

Re-exported by :mod:`apm_cli.deps.lockfile`; behaviour is unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, TypedDict

from ..core.deployment_state import DeploymentLedger
from ..models.dependency.subsets import (
    SkillTargetSelection,
)


def _copy_extension_map(value: object) -> dict[str, Any]:
    """Copy a vendor-extension mapping, or return {} for empty/invalid input.

    Non-mapping values (corrupt lockfiles) become an empty map so readers do
    not raise. String-coerced keys keep declaration order.
    """
    if not isinstance(value, dict) or not value:
        return {}
    return {str(key): item for key, item in value.items()}


def _replayed(skill_subset: list[str], skill_exclude: list[str] | None) -> list[str] | None:
    """The resolved skills a replay deploys.

    The writer records an exclusion that left no skill as the explicit sentinel,
    so a non-empty exclusion with no kept list is an unresolved row, not a zero.
    """
    if skill_subset:
        return sorted(skill_subset)
    if skill_exclude:
        raise ValueError(
            f"skills exclusion {sorted(skill_exclude)} has no resolved skill list in the lock"
        )
    return None


class _RecordedSkills(TypedDict):
    skill_subset: list[str]
    skill_exclude: list[str] | None


def _recorded_skills(source: Any, *, from_reference: bool = False) -> _RecordedSkills:
    """``skill_subset`` and ``skill_exclude`` of a lock row.

    *source* is a parsed lock mapping, or with *from_reference* a ``DependencyReference``.
    An exclusion that removed every skill keeps its ``<no-skills>`` name in
    ``skill_subset``: an APM that predates ``skill_exclude`` cannot match it, so it
    refuses the row instead of reading an absent subset as "every skill".
    """
    if not from_reference:
        return {
            "skill_subset": list(source.get("skill_subset") or []),
            "skill_exclude": _exclude_list(source.get("skill_exclude")),
        }
    subset = getattr(source, "skill_subset", None)
    exclude = _exclude_list(getattr(source, "skill_exclude", None), sort=True)
    if exclude and not subset:
        raise ValueError(
            f"skills exclusion {exclude} was never resolved against the package's skills"
        )
    return {
        "skill_subset": sorted(subset) if isinstance(subset, list) else [],
        "skill_exclude": exclude,
    }


def _exclude_list(value: Any, *, sort: bool = False) -> list[str] | None:
    """A copy of a recorded or declared ``skills: {exclude}`` list; ``None`` when not an exclusion."""
    if not isinstance(value, (list, tuple)):
        return None
    return sorted(value) if sort else list(value)


def _replay_pairing(
    skill_subset: list[str],
    target_subset: list[str],
    records: Any,
    skill_exclude: list[str] | None = None,
) -> SkillTargetSelection | None:
    """Return the exact pairing a lock entry replays, or ``None`` for a product.

    Invalid records degrade to the flat product (what earlier writers
    deployed); audit and frozen install reject them via ``selection()``.
    """
    try:
        skills = _replayed(skill_subset, skill_exclude)
        pairing = SkillTargetSelection.from_lock_fields(skills, target_subset, records)
    except ValueError:
        return None
    return None if pairing.is_product else pairing


def _declared_target_names(
    root: Path, *, user_scope: bool, pending: Any = None
) -> list[str] | None:
    """Targets the apm.yml beside a lockfile declares ([] for auto-detect).

    ``None`` when no manifest sits beside it (a scratch snapshot). *pending* is the
    manifest a caller writes right after the lock (#6550), so the pair agrees.
    """
    from apm_cli.core.scope import manifest_file

    if pending is None and not manifest_file(root).is_file():
        return None
    from apm_cli.install.manifest_reconcile import declared_target_names

    return declared_target_names(root, user_scope=user_scope, data=pending)


def recorded_generator(data: Mapping[str, Any]) -> object:
    """The ``apm_version`` a parsed lockfile records for the generator gate.

    An explicit ``apm_version: null`` is unverifiable, unlike an absent key, so
    both the project and the bundle reader warn on it the same way (#3963).
    """
    if "apm_version" in data and data["apm_version"] is None:
        return "null"
    return data.get("apm_version")


class LockfileFormatError(ValueError):
    """Raised when a lockfile container does not match its schema."""


class UnsupportedLockfileValueError(LockfileFormatError):
    """A known lockfile field holds a value only a newer APM writes (#5549).

    The format gate and the parser share this type, so both refuse the same
    values. *located* marks a message that already names its row.
    """

    def __init__(self, message: str, *, field: str, value: object, located: bool = False):
        super().__init__(message)
        self.field, self.value, self.located = field, value, located

    def at(self, path: Path) -> UnsupportedLockfileValueError:
        """This error as :meth:`LockFile.read` reports it for *path*."""
        if self.located:
            return self
        return type(self)(f"Invalid lockfile at {path}: {self}", field=self.field, value=self.value)


class LockfileConflictError(LockfileFormatError):
    """Raised when a lockfile still contains git merge conflict markers."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            f"{path} contains unresolved git merge conflict markers.\n"
            "Resolve the conflict in that file or restore a known-good lockfile, "
            "then retry your original command."
        )


class LockfileRefusal(Exception):
    """Marker for canonical refusals to write a lockfile.

    Its message is the user's next step; render sites show it verbatim
    instead of a generic write-failure hint.
    """


class LockfileSymlinkError(OSError, LockfileRefusal):
    """Raised instead of replacing a symlinked lockfile with a regular file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.target = os.readlink(path)
        except OSError:
            self.target = "<unreadable>"
        super().__init__(
            f"{path} is a symbolic link to {self.target}. APM does not write "
            "lockfiles through symbolic links, so the link and its target were "
            "left unchanged.\nReplace the link with a regular file (for example, "
            "copy the target over it), then retry your original command."
        )


def _normalized_mcp_provenance(
    provenance: dict[str, str | list[str]],
) -> dict[str, str | list[str]]:
    """Return deterministic MCP provenance with list-valued owners sorted."""
    return {
        server: sorted(owners) if isinstance(owners, list) else owners
        for server, owners in sorted(provenance.items())
    }


def _normalize_exec_allowed_types(raw: Any) -> tuple[str, ...]:
    """Validate the executable types a partially gated row deployed (#3991)."""
    if raw is None:
        return ()
    from apm_cli.security.executables import ALL_EXEC_TYPES

    message = f"lockfile exec_allowed_types must be a list of executable types: {', '.join(ALL_EXEC_TYPES)}"
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(message)
    for item in raw:
        if item not in ALL_EXEC_TYPES:
            raise UnsupportedLockfileValueError(message, field="exec_allowed_types", value=item)
    return tuple(sorted(set(raw)))


def _ledger_without_owner(ledger: DeploymentLedger, owner: str) -> DeploymentLedger:
    """Return *ledger* with *owner*'s claims removed (records it alone owned drop)."""
    records = {}
    for key, record in ledger.records.items():
        owners = tuple(claimant for claimant in record.owners if claimant != owner)
        if not owners:
            continue
        if owners != record.owners:
            active = record.active_owner if record.active_owner in owners else owners[0]
            record = replace(record, owners=owners, active_owner=active)
        records[key] = record
    return DeploymentLedger(records=records)


def index_marketplace_labels(
    labelled: Iterable[tuple[tuple[str | None, str | None], Any]],
) -> dict[tuple[str, str], Any]:
    """Index items by their ``(marketplace, package)`` discovery label.

    The one marketplace declaration association rule: an unlabelled item is
    skipped, and a label two items share maps to ``None`` (ambiguous).
    """
    index: dict[tuple[str, str], Any] = {}
    for (via, plugin), item in labelled:
        if via and plugin:
            pair = (via, plugin)
            index[pair] = None if pair in index else item
    return index


def locked_marketplace_sources(lock: Any) -> dict[tuple[str, str], Any]:
    """The verified source each ``(marketplace, package)`` label locked, by the label rule.

    The audit reads them from ``apm.lock.yaml`` as install reads its resolution (#6611).
    """
    rows = getattr(lock, "dependencies", {}).values()
    index = index_marketplace_labels(
        ((row.discovered_via, row.marketplace_plugin_name), row) for row in rows
    )
    return {pair: row.to_dependency_ref() for pair, row in index.items() if row is not None}


def policy_source(dep: Any, verified: Mapping[tuple[str, str], Any]) -> Any:
    """The identity ``dependencies.allow`` and ``deny`` judge for *dep* (#6321, #6611).

    A marketplace declaration is judged as the verified source it resolved to when
    *verified* proves one; any other dependency is judged as declared.
    """
    if getattr(dep, "is_marketplace", False):
        return verified.get((dep.marketplace_name, dep.marketplace_plugin_name), dep)
    return dep
