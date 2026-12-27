"""Local edits to APM-managed files: detection and the export hint.

Single owner of the ``apm export-patch`` hint wording shown by
``apm audit`` (drift text output) and ``apm install`` (before it re-syncs
managed files), of which owners count as exportable upstream, and of the
read-only check that tells a local edit (on-disk bytes differ from the
locked hash) from a rendering change (bytes still match the lock but this
APM version renders them differently).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.core.remediation import Remediation
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext
    from apm_cli.install.drift import DriftFinding

_SELF_KEY = "."


def install_keeps_edit(path: str) -> bool:
    """Whether a plain ``apm install`` keeps a local edit to managed *path* (RA-009).

    Every kind is kept: the skill integrator refuses to overwrite a modified
    skill file, and a file-primitive integrator replaces an existing managed
    file only with deployment evidence, which an edited file never has; it
    keeps the file, names it and exits 1 (#4360).
    """
    del path
    return True


def local_edit_hint(count: int, *, overwritten: int | None = None) -> str:
    """Return the audit hint for *count* exportable edits.

    Only *overwritten* of them (default: all) are lost to the next plain
    ``apm install``; edited skills are kept (RA-009) but can still be
    exported upstream.
    """
    from apm_cli.core.remediation import LOCAL_EDITS_EXPORT, scoped_command

    overwritten = count if overwritten is None else overwritten
    install = scoped_command("apm install")
    if overwritten == count:
        return (
            f"{count} local edit(s) to managed files that the next '{install}' overwrites; "
            f"first {LOCAL_EDITS_EXPORT.clause()}"
        )
    if overwritten:
        return (
            f"{count} local edit(s) to managed files ({overwritten} of them the next "
            f"'{install}' overwrites); first {LOCAL_EDITS_EXPORT.clause()}"
        )
    return f"{count} local edit(s) to managed files; {LOCAL_EDITS_EXPORT.clause()}"


def overwrite_notice(paths: Collection[str]) -> str:
    """Return the warning for edited files this install is about to overwrite."""
    shown = ", ".join(sorted(paths)[:5])
    more = f" (+{len(paths) - 5} more)" if len(paths) > 5 else ""
    from apm_cli.core.remediation import LOCAL_EDITS_EXPORT

    return (
        f"This install overwrites {len(paths)} locally edited managed file(s): {shown}{more}. "
        f"To keep such edits, first {LOCAL_EDITS_EXPORT.clause()}"
    )


def edited_bundle_clause() -> str:
    """The restore step for edited files a local bundle deployed, in either scope (#7522).

    The one renderer frozen install, audit --ci and the drift report print (I3) of the
    catalog's ``BUNDLE_EDITS_RESTORE``.
    """
    from apm_cli.core.remediation import BUNDLE_EDITS_RESTORE

    return BUNDLE_EDITS_RESTORE


def edited_bundle_sentence() -> str:
    """:func:`edited_bundle_clause` as a sentence."""
    clause = edited_bundle_clause()
    return f"{clause[0].upper()}{clause[1:]}."


def edited_file_remediations(
    *, user_scope: bool = False, exportable: bool = True
) -> tuple[Remediation, ...]:
    """Return the interchangeable remediations for edited managed files.

    Never destructive (RA-044): the same choice as the Kept line, move the
    file aside and reinstall to restore it, or export the edit with
    ``apm export-patch`` (project scope only: it reads the project lock; and
    only when an edit is *exportable*, i.e. in an upstream package).
    Files a local bundle deployed take :func:`edited_bundle_clause` instead.
    Render the tuple with :func:`remediation.either`.
    """
    from apm_cli.core import remediation

    restore = remediation.RESTORE_EDITED.bind(subject="the edited files")
    if user_scope:
        return (restore.for_scope(user_scope=True),)
    return (restore, remediation.LOCAL_EDITS_EXPORT) if exportable else (restore,)


def rendering_change_hint(count: int) -> str:
    """Return the hint for drift whose on-disk bytes still match apm.lock.yaml."""
    from apm_cli.core.remediation import RENDERING_CHANGED

    return (
        f"{count} file(s) still match apm.lock.yaml but this APM version renders them "
        f"differently; {RENDERING_CHANGED.clause()}"
    )


def is_upstream_package(key: str, lockfile: LockFile | None) -> bool:
    """Return True when edits owned by *key* can be exported upstream.

    Project-local content and local-path packages are excluded: their
    sources already live on disk. An empty key (owner not recorded on the
    finding) stays eligible because ``apm export-patch`` resolves it from
    tracked directory prefixes.
    """
    if key == _SELF_KEY:
        return False
    if lockfile is None or not key:
        return True
    dep = lockfile.get_dependency(key)
    return dep is not None and dep.source != "local" and not dep.local_path


def _differs_from_recorded(path: Path, resolved_root: Path, recorded: str) -> bool | None:
    """Return whether *path* differs from its *recorded* hash.

    Tri-state: ``True`` (edited), ``False`` (matches the lock) or ``None``
    when the file is missing, a symlink, escapes *resolved_root* or cannot be
    read. Callers must compare with ``is True`` / ``is False``, not truthiness.
    """
    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.path_security import PathTraversalError, ensure_path_within_resolved

    try:
        if path.is_symlink() or not path.is_file():
            return None
        ensure_path_within_resolved(path, resolved_root)
        return compute_file_hash(path) != recorded
    except (OSError, PathTraversalError):
        return None


def unedited_modified_paths(
    findings: Iterable[DriftFinding], lockfile: LockFile | None, project_root: Path | None
) -> frozenset[str]:
    """Return ``modified`` finding paths whose on-disk bytes still match the lock.

    Such drift is a rendering change, not a local edit, so it is never
    offered to ``apm export-patch``.
    """
    modified = [finding for finding in findings if finding.kind == "modified"]
    keys = {finding.package for finding in modified if finding.package}
    if lockfile is None or project_root is None or not keys:
        return frozenset()

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    recorded = DeploymentLedgerCodec.cleanup_snapshot(lockfile, keys).hashes
    resolved_root = project_root.resolve()
    return frozenset(
        finding.path
        for finding in modified
        if finding.path in recorded
        and _differs_from_recorded(
            project_root / finding.path, resolved_root, recorded[finding.path]
        )
        is False
    )


def count_exportable_findings(
    findings: Iterable[DriftFinding],
    lockfile: LockFile | None = None,
    *,
    unedited: Collection[str] = (),
) -> int:
    """Count ``modified`` upstream-package local edits ``apm export-patch`` exports."""
    return sum(1 for _ in exportable_edit_paths(findings, lockfile, unedited=unedited))


def exportable_edit_paths(
    findings: Iterable[DriftFinding],
    lockfile: LockFile | None = None,
    *,
    unedited: Collection[str] = (),
) -> list[str]:
    """Return the ``modified`` upstream-package local edits ``apm export-patch`` exports."""
    return [
        finding.path
        for finding in findings
        if finding.kind == "modified"
        and not finding.owned_entries_only
        and finding.path not in unedited
        and is_upstream_package(finding.package, lockfile)
    ]


def local_edit_paths(
    project_root: Path,
    lockfile: LockFile | None,
    dependency_keys: Collection[str],
) -> list[str]:
    """Return managed files of upstream *dependency_keys* edited since deployment.

    Read-only. A file counts when it still exists in the project and its
    content hash differs from the hash recorded at deployment. Files
    without a recorded hash, symlinks, and paths escaping the project are
    ignored.
    """
    if lockfile is None or not dependency_keys:
        return []

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    remote_keys = [key for key in dependency_keys if key and is_upstream_package(key, lockfile)]
    if not remote_keys:
        return []

    snapshot = DeploymentLedgerCodec.cleanup_snapshot(lockfile, remote_keys)
    resolved_root = project_root.resolve()
    return sorted(
        rel_path
        for rel_path, recorded in snapshot.hashes.items()
        if not rel_path.endswith("/")
        and _differs_from_recorded(project_root / rel_path, resolved_root, recorded)
    )


def count_local_edits(
    project_root: Path,
    lockfile: LockFile | None,
    dependency_keys: Collection[str],
) -> int:
    """Count managed files of upstream *dependency_keys* edited since deployment."""
    return len(local_edit_paths(project_root, lockfile, dependency_keys))


@contextmanager
def explain_restored_edit(root: Path, lockfile: LockFile | None) -> Iterator[None]:
    """Explain a failed content proof without extending the receipt's authority."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.receipt_root import RecreatedRootError
    from apm_cli.core.remediation import kept_note

    try:
        yield
    except ValueError as exc:
        reason = exc.__cause__
        if (
            lockfile is None
            or not isinstance(reason, RecreatedRootError)
            or not reason.file_mismatch
        ):
            raise
        path, expected = reason.file_mismatch
        relative = path.relative_to(root.resolve()).as_posix()
        snapshot = DeploymentLedgerCodec.cleanup_snapshot(lockfile, lockfile.dependencies.keys())
        # Personal targets may have no team lock row. A conflicting row, on
        # the other hand, could indicate an altered receipt rather than an edit.
        recorded = snapshot.hashes.get(relative)
        if recorded is None:
            # Root-local and bundle writes have no dependency cleanup row.
            recorded = DeploymentLedgerCodec.deployed_file_hashes(lockfile).get(relative)
        if recorded is not None and recorded != expected:
            raise
        raise ValueError(
            kept_note(
                str(path),
                "it differs from the recorded deployment",
                "Move your edit aside, restore the original file from the backup, "
                "then run the same install command again.",
            )
        ) from exc


def hint_local_edits_before_install(ctx: InstallContext, lockfile: LockFile | None) -> None:
    """Warn, naming the files, before a project install overwrites local edits.

    Losing an edit is never info-level (RA-009). Edited skills are kept by
    the install and reported by the skill integrator, so they are not
    listed; when only kept edits exist, one info line offers the export. Skipped for dry runs, lockfile-only resolution and user-scope
    installs, which do not overwrite project files. Never blocks the install.
    """
    from apm_cli.core.scope import InstallScope

    if (
        ctx.logger is None
        or not lockfile
        or ctx.lockfile_only
        or ctx.dry_run
        or ctx.scope != InstallScope.PROJECT
    ):
        return
    keys = {dep.get_unique_key() for dep in ctx.deps_to_install}
    edited = local_edit_paths(ctx.project_root, lockfile, keys)
    overwritten = [path for path in edited if not install_keeps_edit(path)]
    if overwritten:
        ctx.logger.warning(overwrite_notice(overwritten))
    elif edited:
        ctx.logger.info(local_edit_hint(len(edited), overwritten=0))


def unedited_apm_output(
    deploy_root: Path,
    user_scope: bool,
    lockfile: LockFile,
    targets: Collection,
    drifted: Iterable,
) -> frozenset[str]:
    """Return drifted paths whose bytes are exactly what this installation last wrote.

    A trusted local receipt proves such a file is stale APM output (for
    example after a branch switch), not a local edit, so a frozen install
    may replace it. Without a trusted receipt every mismatch counts as an
    edit.
    """
    from apm_cli.core.deployment_ledger import trusted_receipt_baselines
    from apm_cli.core.scope import InstallScope

    actual = {deploy_root / drift.path: (drift.path, drift.actual) for drift in drifted}
    baselines = trusted_receipt_baselines(
        deploy_root,
        InstallScope.USER if user_scope else InstallScope.PROJECT,
        lockfile,
        list(actual),
        list(targets),
    )
    return frozenset(
        relative for path, (relative, observed) in actual.items() if baselines.get(path) == observed
    )


def frozen_leftover_refusal(ctx):
    """The frozen refusal for receipted leftovers no lock entry claims, or ``None`` (#3188).

    InstallService raises it after every collision and overwrite preflight, so
    the most specific refusal wins, and before any write. It never deletes;
    ``apm audit --ci`` reports the same paths through the same predicate, with
    the same remedy (I3).
    """
    from apm_cli.install.service import InstallService

    if ctx.dry_run or getattr(ctx, "existing_lockfile", None) is None:
        return None
    if not InstallService.frozen_disposition(ctx).replay:
        return None
    from apm_cli.core import remediation
    from apm_cli.core.receipt_orphans import held_orphan_paths
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.policy.ci_checks import resolve_audit_scope, resolve_claim_targets
    from apm_cli.utils.diagnostics import printable_ascii_text

    committed, project_root = ctx.existing_lockfile, ctx.lockfile_path.parent
    deploy_root, user_scope, targets = resolve_audit_scope(project_root, committed)
    targets = resolve_claim_targets(project_root, committed, user_scope=user_scope, targets=targets)
    leftovers = held_orphan_paths(deploy_root, user_scope, committed, targets)
    if not leftovers:
        return None
    return FrozenInstallError(
        "--frozen: deployed files no package in apm.lock.yaml claims; nothing was removed.",
        reasons=[f"  - orphaned: {printable_ascii_text(path)}" for path in leftovers],
        tip=f"Tip: nothing was deployed. {remediation.RESYNC_DEPLOYED.sentence()}",
    )


def edited_hook_refusal(deploy_root: Path, targets, user_scope: bool):
    """The frozen refusal for an edited APM-managed hook entry, or ``None`` (#5688).

    Install would silently rewrite it; ``apm audit --ci`` reports it with the
    same remediation (I3). InstallService raises it before any change.
    """
    from apm_cli.install.drift_replay_support import owned_hook_entry_drift

    edited = owned_hook_entry_drift(deploy_root, list(targets))
    if not edited:
        return None
    from apm_cli.install.errors import FrozenInstallError

    # The one scope-aware owner of the entry-level remedy, as audit renders it (R191).
    advice = " ".join(
        # The reason line names the config; the remedy refers back to it (I9: named once).
        merged_entry_remediation(
            "that file", ", ".join(markers) or "edited", deploy_root, user_scope
        )
        for _rel, markers in edited
    )
    return FrozenInstallError(
        "--frozen: an APM-managed hook entry was edited or removed.",
        reasons=[
            f"  - {rel}: a managed hook entry differs from its recorded copy" for rel, _ in edited
        ],
        tip=f"Tip: nothing was deployed. {advice}",
    )


def is_merged_hook_config(path: str) -> bool:
    """Whether *path* is a hook config several owners merge into, in either scope.

    *path* is deploy-root relative, or absolute under an external target root
    audit reports in full (a relocated ``CLAUDE_CONFIG_DIR``). Both scopes'
    roots count: user scope may use another one (``.codeium/windsurf``).
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    norm = path.replace("\\", "/")
    for name, config in _MERGE_HOOK_TARGETS.items():
        base = KNOWN_TARGETS.get(name)
        try:
            user = scoped_profile_or_none(base, user_scope=True) if base else None
        except Exception:
            user = None
        roots = {getattr(profile, "root_dir", "") for profile in (base, user) if profile}
        if (external := getattr(user, "managed_deploy_root", None)) is not None:
            roots.add(str(external))
        for root in (str(root or "").replace("\\", "/").rstrip("/") for root in roots):
            if root and norm == f"{root}/{config.config_filename}":
                return True
    return False


def merged_entry_remediation(path: str, marker: str, deploy_root: Path, user_scope: bool) -> str:
    """The remedy for an edited APM-managed entry in a merged hook config (#5688, R191).

    The file holds the user's own keys and, shared at HOME, the other scope's
    entries, so it is never moved aside: the entry is restored or removed, and
    a reinstall restores a removed one. Frozen install and audit both use it.
    """
    from apm_cli.integration.cleanup_verdict import shared_entry_next_step
    from apm_cli.integration.hook_shared_scope import shares_home_config

    if shares_home_config(deploy_root, user_scope=user_scope):
        first = shared_entry_next_step(marker, path)  # the R143a owner text
    else:
        first = f"Remove or restore the entry {marker} in {path} yourself; keep the file."
    from apm_cli.core.remediation import scoped_command

    command = scoped_command("apm install", user_scope=user_scope)
    return f"{first} Then run '{command}' to restore a removed entry."


def frozen_file_advice(drifted, lockfile, user_scope: bool, unresolved: bool = False) -> str:
    """The frozen pre-deploy remedy for edited files (RA-044, R191b).

    ``apm export-patch`` is offered only when an edited file belongs to an
    upstream package, as audit's drift render decides: for local-path and
    project-local content it would exit 0 and write nothing. Edited bundle files
    take the bundle step; *unresolved* deployed paths keep the general steps too.
    """
    from apm_cli.core.remediation import either_sentence
    from apm_cli.deps.file_provenance import LOCAL_BUNDLE_OWNER

    others = [drift for drift in drifted if drift.owner != LOCAL_BUNDLE_OWNER]
    advice = []
    if others or unresolved or not drifted:  # unresolved paths keep the general steps
        exportable = any(is_upstream_package(drift.owner, lockfile) for drift in others)
        choices = edited_file_remediations(user_scope=user_scope, exportable=exportable)
        advice.append(either_sentence(*choices))
    if len(others) < len(drifted):
        advice.append(edited_bundle_sentence())
    return " ".join(advice)


def _frozen_scope(lockfile: Path) -> tuple[bool, Path | None]:
    """``(user scope, --root DIR or None)`` of the frozen install that read *lockfile*."""
    from apm_cli.core.scope import get_source_root_override, is_user_workspace

    try:
        user_scope = is_user_workspace(lockfile.parent)  # the one owner of that decision
    except OSError:
        user_scope = False
    return user_scope, lockfile.parent if get_source_root_override() is not None else None


def _root_word(root: str, *, windows: bool) -> str:
    """*root* as one literal word for the shell the tip is pasted into (RA-048, #6713).

    The one quoting owner of the frozen restore's --root word: the bare path when it
    holds nothing a shell reads, else single quotes, so ``$``, a backtick and history's
    ``!`` stay literal -- POSIX shells escape a ``'`` as ``'\\''``, PowerShell doubles
    it. Never double quotes, which both shells expand inside.
    """
    import re
    import shlex

    if not windows:
        if shlex.quote(root) == root:
            return root
        return "'" + root.replace("'", "'\\''") + "'"
    if re.fullmatch(r"[\w@%+=:,./\\-]+", root):
        return root
    return "'" + root.replace("'", "''") + "'"


def frozen_local_content_tip() -> str:
    """The tip when a frozen install finds changed local content, in its own --root (#7752).

    Under ``--root DIR`` the process runs in DIR, so the command names it as the frozen
    restore does (:func:`_root_word`); without it the text is the catalog entry's own.
    """
    import os

    from apm_cli.core import remediation
    from apm_cli.core.scope import InstallScope, get_deploy_root, get_source_root_override

    accept = remediation.FROZEN_LOCAL_CONTENT_CHANGED
    if get_source_root_override() is not None:
        word = _root_word(str(get_deploy_root(InstallScope.PROJECT)), windows=os.name == "nt")
        apm, install, *options = accept.command.split()  # the entry's own words, plus --root
        rooted = " ".join([apm, install, "--root", "{root}", *options])
        accept = accept.with_command(rooted).bind(root=word)
    return f"Restore the locked local content, or {accept.clause()}."


def frozen_deployed_tip(
    drifted,
    unresolved,
    lockfile: Path | None = None,
    *,
    repair: str,
    user_scope: bool = False,
    root: Path | None = None,
) -> str:
    """The tip when a frozen install finds locked files that differ from this APM's render.

    Only files that matched apm.lock.yaml before the deploy reach this check. A file
    a retired renderer proves (retired_renders.keeps_stale_render) is kept, never
    drifted, so every file here lacks that proof: its lock hash may have been edited
    with it, so the tip restores the package content, never adopts a rendering
    (RA-020). An unresolved path keeps the repair tip.
    """
    from apm_cli.core import remediation

    if drifted and not unresolved:
        import dataclasses
        import os

        if lockfile is not None:  # the frozen install's scope, from its lockfile
            user_scope, root = _frozen_scope(lockfile)
        # A frozen install is the context: plain 'apm install' would re-enter frozen mode
        # under CI and refuse the repair, so the restore runs --no-frozen in the same scope
        # (--global or --root DIR, one literal shell word bound through a placeholder so a
        # path holding braces stays literal); a project commits the re-recorded lock, while
        # the user scope has nothing to commit (RA-049).
        command = "apm install --no-frozen" + (" -g" if user_scope else "")
        command += " --root {root}" if root is not None else ""
        bound = remediation.RESTORE_EDITED.with_command(command).bind(
            subject="the listed files",
            root=_root_word(str(root), windows=os.name == "nt") if root is not None else "",
        )
        restore = bound if user_scope else dataclasses.replace(bound, then="commit the result")
        return (
            f"Tip: {len(drifted)} file(s) differ from what the locked packages render; "
            f"{restore.clause()}"
        )
    return (
        f"{repair} To keep local edits, first "
        f"{remediation.LOCAL_EDITS_EXPORT.clause()}, or move them aside."
    )
