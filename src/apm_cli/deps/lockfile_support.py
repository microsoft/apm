"""Helpers of :mod:`apm_cli.deps.lockfile`, kept here so that module stays under the length cap.

Re-exported by :mod:`apm_cli.deps.lockfile`; behaviour is unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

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


def _replay_pairing(
    skill_subset: list[str], target_subset: list[str], records: Any
) -> SkillTargetSelection | None:
    """Return the exact pairing a lock entry replays, or ``None`` for a product.

    Invalid records degrade to the flat product (what earlier writers
    deployed); audit and frozen install reject them via ``selection()``.
    """
    try:
        pairing = SkillTargetSelection.from_lock_fields(skill_subset, target_subset, records)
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


def mcp_origin_fields(lock: Any) -> dict[str, Any]:
    """The fields that say where a lock's MCP servers come from, as written; empty ones are left out."""
    fields: dict[str, Any] = {}
    if lock.mcp_config_provenance:
        fields["mcp_config_provenance"] = _normalized_mcp_provenance(lock.mcp_config_provenance)
    if lock.mcp_registries:
        fields["mcp_registries"] = dict(sorted(lock.mcp_registries.items()))
    return fields


def record_mcp_registries(lock: Any, installed: Mapping[tuple[str, str], str]) -> None:
    """Merge the registry of each ``(runtime, server name)`` an install wrote into the rows.

    A row stands for every target that holds the server. When an install brings
    only some of them to another registry, no single URL is true, so the row is
    dropped and audit fails until an install reaches them all.
    """
    reached: dict[str, dict[str, str]] = {}
    for (runtime, name), url in installed.items():
        reached.setdefault(name, {})[runtime] = url
    held: dict[str, set[str]] = {}
    for runtime, names in lock.mcp_target_servers.items():
        for name in names:
            held.setdefault(name, set()).add(runtime)
    for name, urls in reached.items():
        url = next(iter(urls.values()))
        if held.get(name, set()) <= urls.keys():
            lock.mcp_registries[name] = url
        elif lock.mcp_registries.get(name) != url:
            lock.mcp_registries.pop(name, None)


def prune_mcp_registries(lock: Any) -> None:
    """Drop ``mcp_registries`` rows for servers no longer recorded or now self-defined."""
    live = set(lock.mcp_servers)
    lock.mcp_registries = {
        name: url
        for name, url in lock.mcp_registries.items()
        if name in live and (lock.mcp_configs.get(name) or {}).get("registry") is not False
    }


# The first release that writes ``mcp_registries``.
_FIRST_RELEASE_WITH_MCP_REGISTRIES = "1.1.0"


def _writes_mcp_registries(generator: object) -> bool:
    """Whether the APM named *generator* maintains ``mcp_registries``.

    Prereleases of the first release count. The running APM always does: a
    development build still carries the version of the last release.
    """
    from ..utils.version_checker import release_precedence
    from .lockfile import installed_apm_version

    if not isinstance(generator, str) or generator == "unknown":
        return False
    if generator == installed_apm_version():
        return True
    release = release_precedence(generator)
    first = release_precedence(_FIRST_RELEASE_WITH_MCP_REGISTRIES)
    return release is not None and first is not None and release[:3] >= first[:3]


def recorded_mcp_registries(data: Mapping[str, Any]) -> dict[str, str]:
    """The ``mcp_registries`` evidence a parsed lockfile holds: server name -> registry base URL.

    An older APM carries the rows over unchanged while it installs servers from
    elsewhere, so rows in a lockfile it wrote count as missing.
    """
    raw = data.get("mcp_registries")
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(
        isinstance(name, str) and isinstance(url, str) for name, url in raw.items()
    ):
        raise ValueError("lockfile mcp_registries must map MCP server names to registry URLs")
    return dict(raw) if _writes_mcp_registries(recorded_generator(data)) else {}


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
