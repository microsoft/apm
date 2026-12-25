"""Keep one lock row for a package apm.yml now spells in another letter case (#7831).

An enterprise host keeps ``owner/repo`` casing in the lock key, so a re-spelled
package resolves under a new key. A partial install keeps every row it did not
process, which left the old spelling beside the new one. This owner renames the
old row instead: cleanup then compares the package with its own previous files,
and the merge replaces that one row. A lock that already holds both spellings
converges to one row the same way.

The rename needs the complete graph, so it follows resolution. Until then the
old row answers for the new spelling: the graph must come from the commit the
renamed row keeps, not from what upstream has moved to.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from apm_cli.install.phases.lockfile_rekey import with_portable_local_keys

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.context import InstallContext

    _Claims = tuple[list[str], dict[str, str]]


def _obsolete_rows(
    rows: Mapping[str, LockedDependency], declared_keys: Collection[str]
) -> dict[str, LockedDependency]:
    """The rows another spelling may take over.

    A row whose own key is still declared is another package and never qualifies.
    """
    return {
        key: row
        for key, row in rows.items()
        if key not in declared_keys and row.replacement is None and row.source != "local"
    }


def _disagree(rows: Iterable[LockedDependency]) -> bool:
    """Whether *rows* pin more than one version, so none can stand for the others."""
    return len({(row.resolved_commit, row.version) for row in rows}) > 1


class _RespelledRows(dict[str, "LockedDependency"]):
    """Lock rows whose ``get`` also finds an obsolete row under another casing.

    ``same_declared_package`` decides, as it does for :func:`respelled_keys`. The
    row under the exact key comes first, then the old row. Old rows that disagree
    answer nothing: the rename refuses them.
    """

    def __init__(
        self, rows: Mapping[str, LockedDependency], declared_keys: Collection[str]
    ) -> None:
        super().__init__(rows)
        self._by_folded_key: dict[str, list[LockedDependency]] = {}
        for key, row in _obsolete_rows(rows, declared_keys).items():
            self._by_folded_key.setdefault(key.lower(), []).append(row)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            return self[key]
        from apm_cli.install.skill_pin_identity import same_declared_package

        found: list[LockedDependency] = []
        for row in self._by_folded_key.get(key.lower(), ()):
            start = key.lower().find(row.repo_url.lower())
            spelling = key[start : start + len(row.repo_url)]
            asked = replace(row, repo_url=spelling, materialization_repo_url=None)
            if asked.get_unique_key() == key and same_declared_package(
                row.to_dependency_ref(), asked.to_dependency_ref()
            ):
                found.append(row)
        return found[0] if found and not _disagree(found) else default


@contextmanager
def respelled_rows_readable(ctx: InstallContext) -> Iterator[None]:
    """Let a partial install resolve a re-spelled package at its locked commit.

    Lookups only: the rows and their keys stay as read. A full install writes a
    new row for a new spelling, so it has no old pin to resolve from. Neither has
    a new spelling beside an old one apm.yml still declares. The graph is not
    built yet, so only apm.yml's own declarations are known here.
    """
    lockfile = ctx.existing_lockfile
    if not ctx.only_packages or lockfile is None:
        yield
        return
    rows = lockfile.dependencies
    declared_keys = {ref.get_unique_key() for ref in ctx.all_apm_deps}
    lockfile.dependencies = _RespelledRows(rows, declared_keys)
    try:
        yield
    finally:
        lockfile.dependencies = rows


def respelled_keys(
    lockfile: LockFile, selected: Iterable[Any], declared_keys: Collection[str]
) -> dict[str, str]:
    """Return old -> new keys of every row a *selected* package holds in another casing.

    A row whose own key the complete graph still holds (*declared_keys*) is
    another package and stays, as does any row on a host where casing counts.
    The new key may already have a row: an earlier APM left both. Without one,
    old rows that pin different versions leave no pin to keep, so this refuses.
    """
    from apm_cli.install.skill_pin_identity import same_declared_package

    candidates = {
        key: row.to_dependency_ref()
        for key, row in _obsolete_rows(lockfile.dependencies, declared_keys).items()
    }
    renames: dict[str, str] = {}
    for ref in selected:
        new = ref.get_unique_key()
        if ref.is_local or ref.replacement is not None:
            continue
        for old, locked in candidates.items():
            same_source = (locked.source == "registry") == (ref.source == "registry")
            if old not in renames and same_source and same_declared_package(locked, ref):
                renames[old] = new
    for new in dict.fromkeys(renames.values()):
        olds = sorted(old for old, target in renames.items() if target == new)
        if new not in lockfile.dependencies and _disagree(
            lockfile.dependencies[old] for old in olds
        ):
            raise RuntimeError(
                f"{new} matches {' and '.join(olds)} in apm.lock.yaml, which are locked at "
                "different versions. A partial install cannot choose one; a full install "
                "resolves the package again."
            )
    return renames


def _absorb_row(claims: _Claims, obsolete: LockedDependency) -> _Claims:
    """The kept row's files and hashes with those only *obsolete* claims added."""
    files, hashes = claims
    return (
        list(dict.fromkeys([*files, *obsolete.deployed_files])),
        {**obsolete.deployed_file_hashes, **hashes},
    )


def _rename_rows(
    lockfile: LockFile, renames: Mapping[str, str], repo_urls: Mapping[str, str]
) -> None:
    """Leave one row per new key, identified by its spelling in *repo_urls*.

    A row already under the new key is the current one and stays; otherwise the
    first old row takes the key.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.deployment_reanchor import rekey_requests, rekey_rows, rename_ledger_owners

    rows = lockfile.dependencies
    renames = {old: new for old, new in renames.items() if old in rows}
    if not renames:
        return
    parents = {rows[old].repo_url: repo_urls[new] for old, new in renames.items()}
    rename_ledger_owners(lockfile, renames)
    absorbed: dict[str, _Claims] = {}
    kept = {new: rows[new] for new in renames.values() if new in rows}
    for old, new in renames.items():
        if new in kept:
            claims = absorbed.get(new, (kept[new].deployed_files, kept[new].deployed_file_hashes))
            absorbed[new] = _absorb_row(claims, rows.pop(old))
            continue
        kept[new] = row = rows[old]
        # The row's own key must match, or a replay of the locked source finds no pin.
        row.repo_url, row.materialization_repo_url = repo_urls[new], None
    rekey_rows(lockfile, renames)
    # The kept row takes over the files only a removed row claimed, so cleanup can
    # retire them.
    DeploymentLedgerCodec.replace_legacy_owners(lockfile, absorbed)
    current = {row.repo_url for row in rows.values()}
    for row in rows.values():
        rekey_requests(row.replacement, renames)
        # Without replacements a child names its parent by repository path, not by
        # key; a path another row still holds is ambiguous and stays.
        if lockfile.replacements is None and row.resolved_by not in current:
            row.resolved_by = parents.get(row.resolved_by, row.resolved_by)


def settle_respelled_rows(ctx: InstallContext) -> None:
    """Rename the selected packages' re-spelled rows in the lock this install read.

    An incomplete graph cannot prove the old spelling is gone, so a failed
    resolution renames nothing.
    """
    lockfile = ctx.existing_lockfile
    if not ctx.only_packages or lockfile is None or ctx.callback_failures:
        return
    from apm_cli.install.helpers.ref_seed import seed_locked_refs
    from apm_cli.install.package_selection import selected_subtree_dependencies

    selected = selected_subtree_dependencies(
        ctx.only_packages, ctx.dependency_graph.dependency_tree, ctx.deps_to_install
    )
    renames = respelled_keys(lockfile, selected, ctx.update_plan_complete_dep_keys)
    if not renames:
        return
    ctx.respelled_dep_keys = renames
    _rename_rows(lockfile, renames, {ref.get_unique_key(): ref.repo_url for ref in selected})
    seed_locked_refs(ctx)  # a branch still means the locked commit under its new key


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
            lockfile,
            {old: new for old, new in respelled.items() if new in updated.dependencies},
            {key: row.repo_url for key, row in updated.dependencies.items()},
        )
    return lockfile
