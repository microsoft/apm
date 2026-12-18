"""Carry the previous lock row of a native plugin a narrowed run never evaluated (#3921)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import NATIVE_PLUGIN_UPDATE_HELD, kept_note
from apm_cli.native_plugins.scopes import carried_native_row, record_harnesses

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile


def carry_unevaluated_native_plugins(ctx: Any, lockfile: LockFile, existing: LockFile) -> None:
    """Keep the previous row of a native plugin this run's targets never reached.

    Per dependency (``carried_native_row``): ``--target copilot`` never
    evaluates a ``targets: [claude]`` plugin, so its previous row carries
    forward whole and integration deployed nothing for it this run; its
    deployed root, declarations and loose files stay as the row records
    (req-na-005's "keep the previous entry"). When its source changed, a
    default-visible note says the update waits. A plugin admission held
    (``native_carried_keys``) keeps its previous row the same way.
    """
    from apm_cli.install.empty_team import native_run_targets

    run_targets = set(native_run_targets(ctx, (target.name for target in ctx.targets or ())))
    held = getattr(ctx, "native_carried_keys", None) or set()
    carried = {}
    for dep_key, locked in lockfile.dependencies.items():
        if locked.native_plugin is not None:
            continue
        prior = carried_native_row(existing, dep_key, locked.target_subset, run_targets)
        if prior is None:
            # Admission held its deployed copy and already said why (#6825 review).
            row = existing.dependencies.get(dep_key) if dep_key in held else None
            if row is not None and row.native_plugin is not None:
                carried[dep_key] = copy.deepcopy(row)
            continue
        carried[dep_key] = copy.deepcopy(prior)
        if (prior.resolved_commit, prior.content_hash) == (
            locked.resolved_commit,
            locked.content_hash,
        ):
            continue
        harnesses = record_harnesses(prior.package_type, prior.native_plugin.marketplace_path)
        if locked.target_subset:
            harnesses &= frozenset(locked.target_subset)
        message = kept_note(
            f"the previous version of native plugin '{prior.native_plugin.name}'",
            f"this run's targets do not include {', '.join(sorted(harnesses))}, so its "
            "update was not applied",
            NATIVE_PLUGIN_UPDATE_HELD.sentence(),
        )
        diagnostics = getattr(ctx, "diagnostics", None)
        if diagnostics is not None:
            diagnostics.warn(message, package=dep_key)
        elif getattr(ctx, "logger", None) is not None:
            ctx.logger.warning(message)
    lockfile.dependencies.update(carried)


def deployed_native_fingerprint(ctx: Any, dep_key: str) -> str | None:
    """The fingerprint of the native plugin the previous lock deployed for *dep_key*,
    only while its deployed root still carries it (#6825 review).

    A missing or modified deployed copy answers ``None``: keeping it would mean
    restoring it, and a non-interactive run writes no ``bin/`` without this
    invocation's ``--trust-bin`` (OpenAPM req-sc-014), so admission parks instead.

    cost: one lock-digest hash of the deployed root, asked only for a non-interactive
    run without ``--trust-bin`` of a plugin that ships ``bin/``.
    """
    existing = getattr(ctx, "existing_lockfile", None)
    prior = (getattr(existing, "dependencies", None) or {}).get(dep_key)
    record = getattr(prior, "native_plugin", None)
    project_root = getattr(ctx, "project_root", None)
    if record is None or project_root is None:
        return None
    from pathlib import Path

    from apm_cli.claude_plugins.admission import (
        ClaudeNativePluginError,
        fingerprint_native_claude_source,
    )
    from apm_cli.core.scope import is_user_scope

    deployed = Path(project_root).absolute() / record.root
    # The lock's own digest for this scope, as the registrar records and compares it.
    portable = not is_user_scope(getattr(ctx, "scope", None))
    try:
        intact = deployed.is_dir() and (
            fingerprint_native_claude_source(deployed, portable=portable) == record.fingerprint
        )
    except (ClaudeNativePluginError, OSError, ValueError):
        intact = False
    return record.fingerprint if intact else None


def deployed_matches_source(ctx: Any, dep_key: str, source: Any) -> bool:
    """Whether the deployed root of *dep_key* equals *source* on this machine, exec bit
    included (#6825 review): only then does keeping it stage nothing, since the
    registrar re-stages a root whose per-machine hash differs (``bin/`` included).

    cost: two per-machine hashes (the deployed root and the source), asked only to
    keep an approved, unchanged plugin that ships ``bin/`` without ``--trust-bin``.
    """
    from pathlib import Path

    from apm_cli.utils.content_hash import compute_native_plugin_hash

    existing = getattr(ctx, "existing_lockfile", None)
    prior = (getattr(existing, "dependencies", None) or {}).get(dep_key)
    record = getattr(prior, "native_plugin", None)
    project_root = getattr(ctx, "project_root", None)
    if record is None or project_root is None:
        return False
    deployed = Path(project_root).absolute() / record.root
    try:
        return compute_native_plugin_hash(deployed) == compute_native_plugin_hash(Path(source))
    except (OSError, ValueError):
        return False


@dataclass(frozen=True)
class DeployedCopy:
    """The copy the previous lock deployed, as admission may keep it (#6825 review).

    *fingerprint* is its lock digest, given only while the deployed root still carries
    it. *exact* answers whether keeping it stages nothing (it equals the source on
    this machine). *denied* answers whether a deny or org policy now refuses the
    deployed copy itself: holding it would keep that copy enabled.
    """

    fingerprint: str
    exact: Callable[[], bool]
    denied: Callable[[], bool]
