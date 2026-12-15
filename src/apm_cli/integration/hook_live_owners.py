"""Which hook owners a record may prove an entry for: the live ones (R163b).

A record in ``apm-hooks.json`` proves an on-disk entry for its owner. When
several owners record identical content, each LIVE owner proves its own copy,
once: every marker is first resolved to one owner identity (a lock row, the
project's own root-local content, or a local bundle), so a package recorded
under its canonical marker and a legacy leaf marker still proves one entry. A
legacy leaf two installed packages share stays ambiguous and proves at most
one. A record of an owner no lockfile records (stale, or written by hand)
proves nothing beside a live owner's, so it never takes a user's twin.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

LOCK_ROWS_READ = "lock-rows-read"  # filled by LockFile.read for the current command
_LIVE = "hook-live-owners"
_SELF_KEY = "."

Identity = Any  # a hashable owner identity, or a frozenset of candidates (an ambiguous leaf)


def _root_local_markers(lock_path: Path | None) -> set[str]:
    """The markers the project's own .apm hooks carry beside *lock_path*."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.integration.hook_integrator import HookIntegrator

    markers = {"_local"}
    if lock_path is None:
        return markers
    root = Path(lock_path).parent
    markers.add(f"_local/{HookIntegrator._safe_source_name(root.name)}")
    try:
        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(manifest_file(root))
        if isinstance(data, dict):
            markers.add(f"_local/{HookIntegrator._safe_source_name(data.get('name'))}")
    except Exception:
        pass
    return markers


def owner_identities(
    reads: Mapping[Any, tuple[Mapping[str, Any], frozenset[str]]],
) -> dict[str, Identity]:
    """Map every marker the read lockfiles' rows answer to to ONE owner identity.

    *reads* maps each lock path to (every row read this command, the keys the
    latest read holds). A legacy leaf two installed packages share stays an
    ambiguous candidate set and proves at most one copy; a copy left when both
    packages leave runs their former script and is named by the uninstall
    twin notice, with the script kept (R189c).
    """
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    identities: dict[str, Identity] = {}
    leaves: dict[str, set[Identity]] = {}
    for lock_path, read in reads.items():
        if not isinstance(lock_path, Path):
            continue  # the memo's generation counter
        rows, _latest = read
        self_identity = ("self", str(lock_path))
        for marker in _root_local_markers(lock_path):
            identities.setdefault(marker, self_identity)
        for key, row in rows.items():
            if key == _SELF_KEY:
                continue
            identity = ("dep", key)
            identities.setdefault(key, identity)
            try:
                ref = row.to_dependency_ref()
                identities.setdefault(dependency_hook_source_marker(ref), identity)
                leaf = ref.get_install_path(Path("apm_modules")).name
            except (ValueError, AttributeError):
                continue
            leaves.setdefault(leaf, set()).add(identity)
    for leaf, found in leaves.items():  # entries older than collision-resistant markers
        if leaf in identities:
            continue
        identities[leaf] = next(iter(found)) if len(found) == 1 else frozenset(found)
    return identities


def live_hook_owners() -> Mapping[str, Identity] | None:
    """Each live marker's owner identity, or ``None`` before any lockfile read.

    ``None`` outside a command or before a read: the caller then keeps one
    record per content. Cost: O(locks x rows), recomputed only after a new
    read, with one manifest parse per lock.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    read, cache = invocation_memo(LOCK_ROWS_READ), invocation_memo(_LIVE)
    if not read or cache is None:
        return None
    if cache.get("done") != read.get("generation"):
        cache["live"] = owner_identities(read)
        cache["done"] = read.get("generation")
    return cache["live"]


def proving_owners(owners: Sequence[str], live: Mapping[str, Identity] | None) -> list[str]:
    """The owners whose identical records each prove one entry, in record order.

    Without a live map, only the first record proves (R163). With one, each
    live identity proves one copy whatever marker spells it; a non-live owner
    proves only when no live owner records this content (its first record).
    """
    if live is None:
        return list(owners[:1])
    from apm_cli.integration.hook_ownership import parse_local_bundle_hook_source

    taken: set[Identity] = set()
    proving: list[str] = []
    for owner in owners:
        identity = live.get(owner)
        if identity is None and (bundle := parse_local_bundle_hook_source(owner)) is not None:
            identity = ("bundle", bundle[0])  # one bundle, whichever approval key it recorded
        if identity is None:
            continue
        candidates = identity if isinstance(identity, frozenset) else {identity}
        if candidates & taken:
            continue  # this owner already proves a copy, under another marker
        taken |= candidates
        proving.append(owner)
    return proving or list(owners[:1])
