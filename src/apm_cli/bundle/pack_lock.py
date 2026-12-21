"""The lock every bundle format packs from (#3994, #7443).

One owner for every format: a project that declares dependencies and has no
``apm.lock.yaml`` is refused, with the same line, before anything is written;
a lock that lacks a declared dependency still packs and names what it leaves
out, so nothing is skipped silently.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.remediation import PACK_LOCKFILE_MISSING
from ..deps.lockfile import LockFile, resolve_lockfile_path_for_read

if TYPE_CHECKING:
    from pathlib import Path

    from ..models.apm_package import APMPackage


def _needs_lock(package: APMPackage | None, *, servers_from_manifest: bool) -> bool:
    if package is None:
        return False
    if package.get_apm_dependencies():
        return True
    return not servers_from_manifest and bool(
        package.get_mcp_dependencies() or package.get_lsp_dependencies()
    )


def read_pack_lockfile(
    project_root: Path,
    package: APMPackage | None,
    *,
    dry_run: bool,
    required: bool = False,
    servers_from_manifest: bool = False,
) -> LockFile | None:
    """Read the project lock, refusing when packing without it would drop content.

    *required* refuses a missing lock even with nothing declared (the ``apm``
    format always embeds the project lock). *servers_from_manifest* marks a
    format that packs declared MCP and LSP servers from apm.yml itself, so
    only APM package dependencies need the lock.
    """
    lockfile = LockFile.read(resolve_lockfile_path_for_read(project_root, read_only=dry_run))
    if lockfile is None and (
        required or _needs_lock(package, servers_from_manifest=servers_from_manifest)
    ):
        raise FileNotFoundError(f"apm.lock.yaml not found -- {PACK_LOCKFILE_MISSING.clause()}.")
    return lockfile


def unlocked_dependency_warnings(
    package: APMPackage | None, lockfile: LockFile | None
) -> list[str]:
    """One pack warning naming each declared dependency the lock does not record.

    Returned for the format's ``PackResult.warnings``, which ``apm pack`` prints
    once and ``--json`` reports. A row is found the way install wrote it
    (``locked_row_for``), so an explicit-proxy row keyed by its host counts.
    """
    if package is None or lockfile is None:
        return []
    from ..deps.lockfile_lookup import locked_row_for

    index = lockfile.marketplace_index()
    missing = sorted(
        {
            str(dep)
            for dep in package.get_apm_dependencies()
            if not dep.is_local and locked_row_for(lockfile, dep, marketplace_index=index) is None
        }
    )
    if not missing:
        return []
    pronoun = "it" if len(missing) == 1 else "them"
    return [
        f"Not packed: {', '.join(missing)} -- apm.yml declares {pronoun} but "
        f"apm.lock.yaml does not record {pronoun}; {PACK_LOCKFILE_MISSING.clause()}."
    ]
