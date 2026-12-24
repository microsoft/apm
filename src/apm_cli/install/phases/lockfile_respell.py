"""Keep one lock row for a package apm.yml now spells in another letter case (#7831).

An enterprise host keeps ``owner/repo`` casing in the lock key, so a re-spelled
package resolves under a new key. A partial install keeps every row it did not
process, which left the old spelling beside the new one. This owner renames the
old row instead: cleanup then compares the package with its own previous files,
and the merge replaces that one row.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

from apm_cli.install.phases.lockfile_rekey import with_portable_local_keys

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext


def respelled_keys(
    lockfile: LockFile, selected: Iterable[Any], declared_keys: Collection[str]
) -> dict[str, str]:
    """Return old -> new keys of rows a *selected* package holds in another casing.

    A row whose own key the complete graph still holds (*declared_keys*) is
    another package and stays, as does any row on a host where casing counts.
    """
    from apm_cli.install.skill_pin_identity import same_declared_package

    candidates = {
        key: row.to_dependency_ref()
        for key, row in lockfile.dependencies.items()
        if key not in declared_keys and row.replacement is None and row.source != "local"
    }
    renames: dict[str, str] = {}
    for ref in selected:
        new = ref.get_unique_key()
        if ref.is_local or ref.replacement is not None or new in lockfile.dependencies:
            continue
        for old, locked in candidates.items():
            same_source = (locked.source == "registry") == (ref.source == "registry")
            if old not in renames and same_source and same_declared_package(locked, ref):
                renames[old] = new
                break
    return renames


def _rename_rows(lockfile: LockFile, renames: dict[str, str]) -> None:
    from apm_cli.core.deployment_reanchor import rekey_requests, rekey_rows, rename_ledger_owners

    if not renames:
        return
    rename_ledger_owners(lockfile, renames)
    rekey_rows(lockfile, renames)
    for row in lockfile.dependencies.values():
        rekey_requests(row.replacement, renames)


def settle_respelled_rows(ctx: InstallContext) -> None:
    """Rename the selected packages' re-spelled rows in the lock this install read.

    An incomplete graph cannot prove the old spelling is gone, so a failed
    resolution renames nothing.
    """
    if not ctx.only_packages or ctx.existing_lockfile is None or ctx.callback_failures:
        return
    from apm_cli.install.package_selection import selected_subtree_dependencies

    selected = selected_subtree_dependencies(
        ctx.only_packages, ctx.dependency_graph.dependency_tree, ctx.deps_to_install
    )
    ctx.respelled_dep_keys = respelled_keys(
        ctx.existing_lockfile, selected, ctx.update_plan_complete_dep_keys
    )
    _rename_rows(ctx.existing_lockfile, ctx.respelled_dep_keys)


def with_current_keys(
    lockfile: LockFile | None, updated: LockFile, ctx: InstallContext
) -> LockFile | None:
    """The re-read *lockfile* under current keys, ready to merge *updated* into.

    Only a row *updated* replaces is renamed: a package that failed to install
    keeps its old row whole.
    """
    lockfile = with_portable_local_keys(lockfile, ctx.source_root)
    if lockfile is not None:
        respelled = getattr(ctx, "respelled_dep_keys", {})
        _rename_rows(
            lockfile, {old: new for old, new in respelled.items() if new in updated.dependencies}
        )
    return lockfile
