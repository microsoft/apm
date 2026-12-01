"""Which hook owners a record may prove an entry for: the live ones (R163b).

A record in ``apm-hooks.json`` proves an on-disk entry for its owner. When
several owners record identical content, each LIVE owner (one a lockfile this
command read still records, or a local bundle) proves its own copy; a record
of an owner no lockfile records (stale, or written by hand) proves nothing
beside a live one, so it never adopts a user's byte-identical twin.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

LOCK_ROWS_READ = "lock-rows-read"  # filled by LockFile.read for the current command
_LIVE = "hook-live-owners"


def live_hook_owners() -> frozenset[str] | None:
    """The markers of every row a lockfile read this command records, or ``None``.

    ``None`` outside a command or before any lockfile read: the caller then
    keeps one record per content. Cost: each read row's markers, once.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    read, cache = invocation_memo(LOCK_ROWS_READ), invocation_memo(_LIVE)
    if not read or cache is None:
        return None
    done = cache.setdefault("done", 0)
    live: set[str] = cache.setdefault("live", set())
    for rows in list(read.values())[done:]:
        for key, row in rows:
            live.add(key)
            try:  # entries older than collision-resistant markers carry the leaf name
                ref = row.to_dependency_ref()
                live.add(dependency_hook_source_marker(ref))
                live.add(ref.get_install_path(Path("apm_modules")).name)
            except (ValueError, AttributeError):
                continue
    cache["done"] = len(read)
    return frozenset(live)


def proving_owners(owners: Sequence[str], live: frozenset[str] | None) -> list[str]:
    """The owners whose identical records each prove one entry, in record order.

    Without a live set, only the first record proves (R163). With one, every
    live owner proves its own copy; a non-live owner proves only when no live
    owner records this content (its first record, as before).
    """
    if live is None:
        return list(owners[:1])
    from apm_cli.integration.hook_ownership import is_local_bundle_hook_source

    alive = [o for o in owners if o in live or is_local_bundle_hook_source(o)]
    return alive or list(owners[:1])
