"""Report native target files a failed install leaves on disk.

``InstallTransaction`` restores ``apm.yml``, ``apm_modules`` staging and,
until the staged lockfile commits, every native target file the integrators
wrote (``install/deploy_snapshot.py``). Output the lockfile does not record
can still remain (for example when no journal was open), so this module
names it truthfully instead of letting the failure read as a full rollback
(#3525). It never deletes, restores, or records ownership of any file.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext
    from apm_cli.models.results import InstallResult


@dataclass(frozen=True)
class FailedInstallResidue:
    """Untracked native target output, split by how a user can remove it."""

    files: tuple[str, ...]
    entries: tuple[str, ...]
    user_scope: bool


def _normalize(path: object) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def _without_aggregate_directories(paths: set[str]) -> set[str]:
    """Drop directory claims whose members are claimed individually.

    Skills record their directory and every member. Only the members were
    written by APM; the directory may also hold unrelated user files.
    """
    ancestors: set[str] = set()
    for path in paths:
        parts = path.split("/")
        ancestors.update("/".join(parts[:index]) for index in range(1, len(parts)))
    return paths - ancestors


def _lockfile_recorded_paths(ctx: InstallContext) -> set[str]:
    """Return the deployed claims the on-disk lockfile records right now."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lockfile = None
    # An unreadable lockfile records nothing the next run can rely on.
    with contextlib.suppress(Exception):
        lockfile = LockFile.read(get_lockfile_path(ctx.apm_dir))
    if lockfile is None:
        return set()
    return {
        _normalize(path) for path in DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile)
    }


def unrecorded_deployed_paths(ctx: InstallContext) -> list[str]:
    """Return deployed claims from this attempt that no lockfile records.

    These are the outputs a later install would treat as not managed by APM.
    """
    deployed = {_normalize(path) for path in ctx.local_deployed_files}
    for paths in ctx.package_deployed_files.values():
        deployed.update(_normalize(path) for path in paths)
    deployed.discard("")
    if not deployed:
        return []
    deployed = _without_aggregate_directories(deployed)
    return sorted(deployed - _lockfile_recorded_paths(ctx))


def _decode_locator(ctx: InstallContext, locator: str) -> str | None:
    """Resolve a file-backed target locator (for example ``cowork://``)."""
    for target in ctx.targets or ():
        root = getattr(target, "managed_deploy_root", None)
        schemes = getattr(target, "lockfile_uri_schemes", ()) or ()
        if root is None or not any(locator.startswith(scheme) for scheme in schemes):
            continue
        with contextlib.suppress(Exception):
            decoded = target.decode_external_locator(locator, root)
            if decoded is not None:
                return str(decoded)
    return None


def failed_install_residue(ctx: InstallContext) -> FailedInstallResidue:
    """Classify this attempt's untracked native target output for display."""
    from apm_cli.core.scope import InstallScope

    user_scope = ctx.scope is InstallScope.USER
    files: list[str] = []
    entries: list[str] = []
    for claim in unrecorded_deployed_paths(ctx):
        if "://" not in claim:
            files.append(f"~/{claim}" if user_scope else claim)
            continue
        decoded = _decode_locator(ctx, claim)
        if decoded is None:
            entries.append(claim)
        else:
            files.append(decoded)
    return FailedInstallResidue(tuple(files), tuple(entries), user_scope)


def record_install_outcome(
    ctx: InstallContext, result: InstallResult | None
) -> InstallResult | None:
    """Mark the attempt finished unless finalize returned a ``FAILED`` result."""
    from apm_cli.models.results import InstallDisposition

    ctx.install_finished = result is None or result.disposition is not InstallDisposition.FAILED
    return result


def report_failed_install_residue(ctx: InstallContext) -> None:
    """Name the native target output a failed install attempt left behind.

    Runs on every pipeline exit and returns early once the install finished.
    It runs while the original failure propagates, so it never raises: a
    rendering error must not replace the install error.
    """
    if ctx.install_finished or ctx.logger is None or ctx.dry_run or ctx.lockfile_only:
        return
    if getattr(getattr(ctx, "transaction", None), "restores_deploy_targets", False) is True:
        # The transaction puts these files back once the pipeline exits.
        return
    with contextlib.suppress(Exception):
        residue = failed_install_residue(ctx)
        if residue.files or residue.entries:
            ctx.logger.failed_install_residue(residue)


def _report_kept_journal(exc: Any, logger: Any) -> None:
    """Name each path of a journal replay kept, and where its copies are."""
    if logger is None:
        return
    if exc.home is not None:
        _report_group_writable_home(exc, logger)
        return
    if exc.applied:
        logger.error("An interrupted install left deployed files that could not all be restored:")
    else:
        logger.error(
            "An interrupted install left a deploy journal that cannot be replayed "
            "safely; nothing was restored:"
        )
    for path, reason in exc.issues:
        logger.error(f"  {path}: {reason}")
    logger.error(kept_journal_remedy(exc.store))


def kept_journal_remedy(store: Path, *, windows: bool = os.name == "nt") -> str:
    """The one next step after a kept journal: review, remove the journal, rerun (#5648)."""
    import shlex

    if windows:  # PowerShell: a literal path, single quotes doubled
        quoted = "'" + str(store).replace("'", "''") + "'"
        remove = f"Remove-Item -Recurse -LiteralPath {quoted}"
    else:
        remove = f"rm -r {shlex.quote(str(store))}"
    return (
        f"Review the listed paths against their pre-install copies in {store}, then run "
        f'"{remove}" and run the command again.'
    )


def _report_group_writable_home(exc: Any, logger: Any) -> None:
    """Name APM_HOME, its fix and the paths an interrupted install left (#5385)."""
    logger.warning(
        f"An interrupted install left deployed files, but APM_HOME ({exc.home}) is group "
        "writable and its group cannot be shown private to you, so they were not restored:"
    )
    for path, _reason in exc.issues:
        logger.warning(f"  {path}")
    import shlex

    logger.warning(
        f"Run 'chmod g-w {shlex.quote(str(exc.home))}', then run the command again; "
        f"the journal is kept at {exc.store} and is replayed then."
    )
