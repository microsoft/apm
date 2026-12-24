"""Canonical completion and rollback owner for one install attempt."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import weakref
from collections.abc import Callable, Iterator, Sequence
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from apm_cli.cache.commit_reachability import open_verdict_stage
from apm_cli.core.scope import manifest_file
from apm_cli.install.locking import acquire_lifecycle_lock
from apm_cli.install.manifest_journal import manifest_link_identity, register_manifest_owner
from apm_cli.install.manifest_journal import (  # noqa: F401 -- historical import path
    restore_manifest_from_snapshot as _restore_manifest_from_snapshot,
)
from apm_cli.install.manifest_journal import rollback_manifest as _maybe_rollback_manifest
from apm_cli.install.resolution_staging import ResolutionStagingSession
from apm_cli.marketplace.version_pins import open_ref_pin_stage
from apm_cli.models.results import InstallDisposition, InstallResult
from apm_cli.utils.path_security import entries_named, present, read_regular_or_none, rename_in

if TYPE_CHECKING:
    from apm_cli.cache.deploy_store import StagedEvidence
    from apm_cli.core.command_logger import InstallLogger, _ValidationOutcome
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.install.manifest_journal import ManifestJournal


def journaled_local_bundle(install: Callable[..., Any]) -> Callable[..., Any]:
    """Journal a local-bundle install's deploy writes like a package install's (#5046).

    The journal follows the bundle's lockfile: it names the lockfile once it
    is on disk and settles; an abandoned command (an interrupt, a refusal, a
    failure before its lockfile is staged, an uncommitted lockfile) puts every
    journaled path back in process (#7262, #7290). Only a
    process killed mid-deploy leaves it for the next install, which replays
    it under the #4863 rules. Wrap the install inside its lockfile writer,
    under the lifecycle lock; a dry run writes nothing and is not journaled.
    """

    @wraps(install)
    def journaled(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("dry_run"):
            return install(*args, **kwargs)
        with _local_bundle_journal(user_scope=bool(kwargs.get("global_"))):
            return install(*args, **kwargs)

    return journaled


@contextlib.contextmanager
def _local_bundle_journal(*, user_scope: bool) -> Iterator[None]:
    from apm_cli.core.scope import InstallScope, get_apm_home, get_modules_dir
    from apm_cli.deps import lockfile_write_authority as authority
    from apm_cli.install import transaction_journal as journals
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration import write_seam

    apm_modules_dir = get_modules_dir(InstallScope.USER if user_scope else InstallScope.PROJECT)
    workspace = Path(os.path.abspath(apm_modules_dir)).parent
    journal = DeployJournal(
        get_apm_home() / "install-snapshots",
        root=journals._deploy_root_of(apm_modules_dir),
        workspace=workspace,
    )

    def seam(
        path: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        journal.record(path, contents=contents, expected=expected, size=size)

    def settle() -> None:  # the lockfile is on disk before the journal names it (#6383)
        committed = journal.intent or _committed_lockfile(workspace)
        if journal.store is not None and committed is not None:
            journal.mark_commit(committed)
        journal.discard()

    record = journals.BundleRecord()
    write_seam.listen(seam, journal.after_write)
    try:
        with journals.local_bundle_deploy_journal(journal, record, seam):
            yield
    except BaseException as error:
        write_seam.stop_listening(seam)
        # A failure before the bundle's lockfile record is staged records nothing:
        # put every write back and commit nothing it staged, a scope re-check's
        # retirement of another bundle's hooks included (#7290, #7294).
        unrecorded = not record.staged
        if unrecorded:
            authority.discard_staged_lockfile_writes()
        commits = authority.commits_on_failure(error)
        journals.bind_bundle_journal(
            journal,
            settle,
            abandoned=unrecorded or not commits,
            announce=unrecorded and commits,
            outcome=record.settle_notes,
        )
        raise
    write_seam.stop_listening(seam)
    journals.bind_bundle_journal(journal, settle, outcome=record.settle_notes)


def _committed_lockfile(apm_dir: Path) -> str | None:
    """The identity of the lockfile on disk in *apm_dir*, or ``None``."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.lockfile_regular import read_lockfile_text
    from apm_cli.install.deploy_snapshot import lockfile_identity

    try:
        return lockfile_identity(read_lockfile_text(get_lockfile_path(apm_dir)))
    except (OSError, UnicodeDecodeError):
        return None


def replay_abandoned_deploys(apm_modules_dir: Path, logger: Any, manifest_path: Path) -> None:
    """Replay the deploy journal and manifest record a killed install left (#4863, #5454).

    The one recovery owner: every install entry that mutates deployed state
    calls it under the lifecycle lock, before it changes anything. A journal
    that cannot be proven against the deployment ledger, or a path that
    cannot be restored, keeps the journal, names each path and raises
    ``InstallFailureAlreadyRendered``.
    """
    from apm_cli.core.scope import get_apm_home
    from apm_cli.install.deploy_replay_state import PRIOR_LOCK, ledger_hashes
    from apm_cli.install.deploy_snapshot import JournalReplayError, replay_abandoned_journals
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import replay_abandoned_manifest, settle_marker
    from apm_cli.install.transaction_journal import _deploy_root_of, _receipts_directory
    from apm_cli.utils.atomic_io import discard_staging_leftovers

    try:
        apm_dir = Path(os.path.abspath(apm_modules_dir)).parent
        store_parent = get_apm_home() / "install-snapshots"
        stores = entries_named(store_parent, "deploy-", probe=True)  # unlistable: raise
        from apm_cli.install.deploy_replay_state import recall_settled_commit, settle_commit_marker

        recall_settled_commit(apm_dir)  # a recovery killed before it published (#7007)
        # apm.yml first: the command reads it next (#5454). After a rollback a kill cut
        # short, the lockfile goes back first: the manifest record is bound to it (#6398).
        aborted = any(present(store / PRIOR_LOCK) for store in stores)
        if not aborted:
            replay_abandoned_manifest(apm_dir, logger, manifest_path)
        if not stores:
            return
        try:
            root = _deploy_root_of(apm_modules_dir)
            outcome = replay_abandoned_journals(
                store_parent,
                root,
                lambda *prior: ledger_hashes(apm_dir, *prior),
                receipts=_receipts_directory(root),
                committed=lambda: _committed_lockfile(apm_dir),
                workspace=apm_dir,
            )
        except JournalReplayError as exc:
            _report_kept_journal(exc, logger)
            raise InstallFailureAlreadyRendered(str(exc)) from None
        if aborted:
            replay_abandoned_manifest(apm_dir, logger, manifest_path)
        if outcome.settled:
            settle_commit_marker({"workspace": str(apm_dir)})  # a kept journal settles again
        if logger is None:
            return
        from apm_cli.core.remediation import kept_note

        copies = ", ".join(str(store) for store in outcome.retained)
        for path, reason in outcome.kept:
            note = kept_note(
                path,
                f"{reason}, so it was not restored",
                f"Review it; the pre-install copies are kept at {copies}.",
            )
            logger.warning(note)
        if outcome.restored:
            logger.progress(
                f"Restored {outcome.restored} deployed path(s) left by an interrupted install."
            )
    finally:  # a replay that completed unmarks, even one ending "No apm.yml found"
        if sys.exc_info()[0] is None:
            settle_marker(Path(os.path.abspath(apm_modules_dir)).parent, manifest_path)
            # Then the project root's staging leftovers; never APM home (-g) (#7223).
            discard_staging_leftovers(manifest_path.parent, unless=get_apm_home())


def replay_before_install_entry(scope: Any, *, dry_run: bool, logger: Any) -> None:
    """Replay before any ``apm install`` entry writes; a dry run changes nothing.

    The local-bundle and ``--mcp`` entries never open an install transaction.
    """
    if not dry_run:
        from apm_cli.core.scope import get_manifest_path, get_modules_dir

        replay_abandoned_deploys(get_modules_dir(scope), logger, get_manifest_path(scope))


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
    from apm_cli.install.transaction_journal import kept_journal_remedy

    for path, reason in exc.issues:
        logger.error(f"  {path}: {reason}")
    logger.error(kept_journal_remedy(exc.store))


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


class InstallTransaction:
    """Own install completion meaning and rollback-scoped filesystem state.

    The resolution journal is limited to paths prepared below ``apm_modules``.
    From :meth:`journal_deploy_writes` on, the transaction listens at the
    integrator write seam (``integration/write_seam.py``) and records the
    prior state of each path the first time it is written (#4282). A rollback
    restores the recorded paths and discards the staged lockfile, so disk and
    ``apm.lock.yaml`` keep their pre-command state. After
    :meth:`release_deploy_targets` (every gate that scans deployed bytes
    passed) the journal is discarded as soon as the staged lockfile reaches
    disk: from then on the lockfile records what was written. On every
    rollback, target roots the attempt created
    (:meth:`track_created_target_roots`) are removed when left empty.
    """

    def __init__(
        self,
        *,
        manifest_path: Path,
        apm_modules_dir: Path,
        validation: _ValidationOutcome | None,
        logger: InstallLogger,
        acquire_lock: bool = True,
        recover_deploys: bool = True,
        journal_packages: Sequence[str] = (),
        journal_options: tuple[list[str], list[str]] = ([], []),
        accept_ref_changes: bool = False,
    ) -> None:
        """Capture the manifest and create one resolution staging session.

        *recover_deploys* is ``False`` for a lock-only run (``apm lock``) or a
        dry run, which never change deployed files, not even to replay a journal.
        *journal_packages* are the packages ``apm install <package>`` adds: the
        pre-install manifest is then kept on disk until the lockfile commits.
        *accept_ref_changes* (``--accept-ref-change``) lets this attempt accept
        marketplace plugin refs that contradict their recorded pins.
        """
        from apm_cli.cache.deploy_store import process_umask

        # Read the umask now, before the pipeline starts any worker thread.
        process_umask()
        self.manifest_path = manifest_path
        self.apm_modules_dir = apm_modules_dir
        self._validation = validation
        self._logger = logger
        self._workspace_lock = acquire_lifecycle_lock() if acquire_lock else None
        # Finalize this acquisition, not the shared FileLock object's lifetime.
        self._workspace_lock_finalizer = (
            weakref.finalize(self, self._workspace_lock.release)
            if self._workspace_lock is not None
            else None
        )
        self._manifest_journal: ManifestJournal | None = None
        self._rolled_back = False
        try:
            if self._workspace_lock is not None and recover_deploys:
                # Under the lifecycle lock, before this attempt reads or changes anything.
                self._replay_abandoned_deploys()
            self._manifest_snapshot = read_regular_or_none(manifest_path, follow_links=True)
            self._manifest_existed = self._manifest_snapshot is not None
            self._manifest_link = manifest_link_identity(manifest_path)
            self._resolution = ResolutionStagingSession(apm_modules_dir)
            # Marketplace ref pins resolved by this attempt; written on commit only.
            self._ref_pins = open_ref_pin_stage(accept_changes=accept_ref_changes)
            # Commit reachability verdicts of this attempt; written on commit only.
            self._verdicts = open_verdict_stage()
            self._staged_consent: tuple | None = None  # a trust "yes" and its baseline (#6825)
            if journal_packages:
                self._journal_manifest(list(journal_packages), journal_options)
        except BaseException:
            self._release_workspace_lock()
            raise
        self._lock = threading.RLock()
        self._deploy_journal: DeployJournal | None = None
        self._journal_released = False
        self._journal_held_until_commit = False
        self._install_ctx: Any = None  # the install whose deploys this journal records
        self._manifest_waits = False  # the manifest record settles after the deploy mark
        self._manifest_settle: Callable[[], None] | None = None
        self._created_target_roots: list[Path] = []
        self._migrated_lockfile: tuple[Path, Path, bytes] | None = None
        self._materialization_moves: tuple[tuple[Path, Path, tuple[Path, ...]], ...] = ()
        self.committed = False
        self._completed = False
        self._deploy_evidence: StagedEvidence = ([], [])
        if self._workspace_lock is not None:
            register_manifest_owner(self)  # held weakly: abandonment still releases the lock

    @property
    def resolution(self) -> ResolutionStagingSession:
        """Return the single resolution journal owned by this attempt."""
        return self._resolution

    def _journal_manifest(
        self,
        packages: list[str],
        options: tuple[list[str], list[str]],
        command: str = "install",
    ) -> None:
        """Keep the pre-install apm.yml on disk until the lockfile commits (#5454).

        A process killed before then leaves it for the next install entry,
        which restores apm.yml while the lockfile is still the one found here.
        The record is keyed by the lockfile workspace and names the source
        manifest, which ``--root`` keeps elsewhere.
        """
        from apm_cli.install.manifest_journal import ManifestJournal

        if self._workspace_lock is None:
            return
        workspace = Path(os.path.abspath(self.apm_modules_dir)).parent
        self._manifest_journal = ManifestJournal(
            self.manifest_path, workspace, self._manifest_snapshot, packages, options, command
        )

    def journal_manifest_write(self, text: str) -> bool:
        """Publish *text* as apm.yml under this attempt's crash journal (#5454, #5676).

        A command that rewrites apm.yml after consent (``apm update`` migrating
        a marketplace root) keeps the pre-attempt bytes on disk until the lock
        commits, and rollback restores them. Returns ``False`` without the
        lifecycle lock, where nothing can be journaled.
        """
        if self._manifest_journal is None and not self._rolled_back:
            # Only `apm update` rewrites apm.yml: replay repeats that update (#5676).
            from apm_cli.install.manifest_journal import journaled_command_args

            command, packages, options = journaled_command_args()
            self._journal_manifest(packages, (options, []), command=command)
        if self._manifest_journal is None:
            return False
        self._manifest_journal.publish(text, exact=True)
        self._manifest_journal.seal()
        if self.committed:
            self._settle_manifest_journal()
        return True

    def publish_manifest(self, text: str) -> None:
        """Publish a bootstrapped apm.yml: journaled and atomic under an add (#5454)."""
        if self._manifest_journal is not None:
            self._manifest_journal.publish(text)
            return
        self.manifest_path.write_text(text, encoding="utf-8")  # platform newlines, as before

    def record_validation(self, validation: _ValidationOutcome) -> None:
        """Attach the validation outcome produced after transaction creation."""
        self._validation = validation
        if self._manifest_journal is not None and not validation.all_failed:
            self._manifest_journal.seal()  # nothing validated: nothing was written

    def _settle_manifest_journal(self) -> None:
        """Drop the manifest record once the lockfile this attempt staged is on disk."""
        from apm_cli.deps.lockfile_write_authority import (
            after_lockfile_commit,
            unless_lockfile_commits,
        )
        from apm_cli.install.manifest_journal import publish_now

        journal = self._manifest_journal
        if journal is None:
            return

        def settle() -> None:  # the lock is on disk: name it, then drop the record (#6383)
            if (committed := _committed_lockfile(journal.workspace)) is not None:
                journal.mark_commit(committed)
            journal.discard()

        def abandoned() -> None:  # the lock this attempt staged never reached disk (#5676)
            self._restore_manifest()
            if self._manifest_restored():
                journal.discard()

        staged = unless_lockfile_commits(abandoned)
        if staged and self._manifest_waits:
            # After the deploy journal's mark, so a failed mark restores apm.yml too (#6398).
            self._manifest_settle = settle
        else:
            after_lockfile_commit(settle if staged else publish_now(journal), first=True)

    def _manifest_restored(self) -> bool:
        """Whether apm.yml holds its pre-attempt state; otherwise replay keeps trying."""
        try:
            current = read_regular_or_none(self.manifest_path, follow_links=True)
        except OSError:
            return False
        return current == self._manifest_snapshot

    def _discard_manifest_journal(self) -> None:
        journal, self._manifest_journal = self._manifest_journal, None
        if journal is not None:
            journal.discard()

    def validation_result(self) -> InstallResult | None:
        """Return the terminal result for an all-invalid positional batch."""
        if self._validation is None or not self._validation.all_failed:
            return None
        self.rollback()
        return InstallResult(disposition=InstallDisposition.VALIDATION_FAILED, exit_code=1)

    def commit(self, result: InstallResult) -> InstallResult:
        """Finalize staged resolution paths and mark *result* committed."""
        with self._lock:
            if self._rolled_back:
                raise RuntimeError("Cannot commit an install transaction after rollback")
            try:
                if not self.committed:
                    from apm_cli.core.termination import raise_if_terminated

                    if self._deploy_journal is not None:  # nothing durable yet (#6457)
                        raise_if_terminated()
                    if not self._settle_at_lockfile_commit():
                        self._settle_deploy_journal()
                    cleanup_issues = self._resolution.commit() or []
                    self.committed = True
                    self._settle_materialization_moves()
                    self._ref_pins.commit()
                    self._verdicts.commit()
                    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit
                    from apm_cli.install.trust_question import persist_staged_trust

                    # A trust "yes" is saved once the lockfile write lands (#6825 review).
                    after_lockfile_commit(lambda: persist_staged_trust(self._staged_consent))
                    self._completed = True
                    self._report_resolution_cleanup_issues(cleanup_issues)
                    after_lockfile_commit(  # a dead run's backups are recovery data until then
                        lambda: self._report_resolution_cleanup_issues(
                            self._resolution.remove_abandoned_roots(reclaim_redeployed=True)
                        )
                    )
                    self._publish_deploy_evidence()
                    self._settle_manifest_journal()
                if (
                    self._validation is not None
                    and self._validation.has_failures
                    and result.disposition is InstallDisposition.SUCCESS
                ):
                    result.disposition = InstallDisposition.PARTIAL_SUCCESS
                result.committed = True
                return result
            except BaseException:
                self.rollback()
                raise
            finally:
                if self.committed:
                    self._release_workspace_lock()

    def hold_deploy_evidence(self) -> None:
        """Take what the pipeline staged for the deploy store into this attempt.

        Called when the pipeline returns, before any post-install script runs:
        a script resets the invocation memos the evidence was staged in.
        """
        from apm_cli.cache.deploy_store import take_staged

        files, records = take_staged()
        with self._lock:
            self._deploy_evidence[0].extend(files)
            self._deploy_evidence[1].extend(records)

    def _publish_deploy_evidence(self) -> None:
        """Store the deployed bytes and package records this committed attempt staged.

        The store is a best-effort cache: failing to fill it never fails an install.
        """
        from apm_cli.cache.deploy_store import commit_staged

        taken, self._deploy_evidence = self._deploy_evidence, ([], [])
        with contextlib.suppress(Exception):
            commit_staged(taken)

    def _discard_deploy_evidence(self) -> None:
        """Forget what an attempt that did not commit staged for the deploy store."""
        from apm_cli.cache.deploy_store import discard_staged

        self._deploy_evidence = ([], [])
        discard_staged()

    def _report_resolution_cleanup_issues(self, issues: list[tuple[Path, str]]) -> None:
        """Report cleanup paths that require safe manual recovery."""
        if not issues or self._logger is None:
            return
        self._logger.warning(
            "Install recovery or staging cleanup is incomplete. Close programs using the "
            "affected paths, then inspect the retained data before retrying. "
            "Do not delete backups needed to recover the prior installation."
        )
        for path, reason in issues:
            self._logger.warning(f"Resolution recovery path {path}: {reason}")

    def complete(self, result: InstallResult) -> InstallResult:
        """Finalize one result according to its canonical disposition."""
        if result.disposition is InstallDisposition.DRY_RUN:
            with self._lock:
                if self._rolled_back:
                    # A preview whose staging already rolled back changed nothing.
                    return result
                try:
                    self._discard_deploy_evidence()
                    self._settle_deploy_journal()
                    self._ref_pins.discard()
                    self._verdicts.discard()
                    cleanup_issues = self._resolution.rollback() or []
                    self._report_resolution_cleanup_issues(cleanup_issues)
                    self._completed = True
                finally:
                    self._release_workspace_lock()
            return result
        if result.disposition in {
            InstallDisposition.CANCELLED,
            InstallDisposition.FAILED,
            InstallDisposition.VALIDATION_FAILED,
        }:
            self.rollback()
            return result
        return self.commit(result)

    def _replay_abandoned_deploys(self) -> None:
        """Replay the deploy journal a killed install left for this deploy root (#4863)."""
        replay_abandoned_deploys(self.apm_modules_dir, self._logger, self.manifest_path)

    def journal_deploy_writes(self, ctx: Any = None) -> None:
        """Record, at the integrator write seam, the prior state of every path written from now on.

        ``--frozen`` withholds the lockfile, so its no-rewrite check runs after
        the pipeline: the journal is then kept until this install commits and
        a refusal there rolls back every journaled path (#4638).
        """
        from apm_cli.cache.deploy_store import discard_staged
        from apm_cli.core.scope import get_apm_home
        from apm_cli.install.deploy_snapshot import DeployJournal
        from apm_cli.install.transaction_journal import _deploy_root_of
        from apm_cli.integration import write_seam

        with self._lock:
            if self._deploy_journal is not None or self.committed or self._rolled_back:
                return
            # Deploy-store evidence counts only from this attempt's integrate phase on.
            discard_staged()
            if ctx is not None:
                from apm_cli.install.service import InstallService

                frozen = InstallService.frozen_disposition(ctx).withhold_lockfile_writes
                self._journal_held_until_commit = frozen
                self._install_ctx = ctx
            store_parent = get_apm_home() / "install-snapshots"
            # The pipeline's write root; replay matches it to the workspace root.
            root = getattr(ctx, "project_root", None) or _deploy_root_of(self.apm_modules_dir)
            self._deploy_journal = DeployJournal(
                store_parent, root=root, workspace=self.apm_modules_dir.parent
            )
            token = self._deploy_journal.token
            write_seam.listen(self._record_deploy_write, self._seal_deploy_write, journal=token)

    def _record_deploy_write(
        self, path: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        """Keep *path*'s prior state the first time this attempt touches it."""
        journal = self._deploy_journal
        if journal is not None:
            journal.record(path, contents=contents, expected=expected, size=size)

    def wrote(self, path: Path) -> bool | None:
        """Whether this attempt wrote *path* (``None`` when no deploy journal is open)."""
        journal = self._deploy_journal
        if journal is None:
            return None
        # The journal's own first-touch index (no file system call): the path, or a folder
        # holding it, was recorded before this attempt wrote it.
        return journal._unit_of(Path(os.path.abspath(path))) is not None

    def _seal_deploy_write(self, path: Path) -> None:
        """Seal what this attempt just wrote at *path* (#4863)."""
        journal = self._deploy_journal
        if journal is not None:
            journal.after_write(path)

    def undo_lockfile_migration_on_rollback(self, apm_dir: Path) -> None:
        """A rollback moves the ``apm.lock.yaml`` just migrated back to ``apm.lock`` (#4826)."""
        from apm_cli.deps.lockfile import LEGACY_LOCKFILE_NAME, get_lockfile_path
        from apm_cli.deps.lockfile_regular import read_lockfile_bytes

        current = get_lockfile_path(apm_dir)
        with contextlib.suppress(OSError):
            legacy = Path(apm_dir) / LEGACY_LOCKFILE_NAME
            self._migrated_lockfile = (current, legacy, read_lockfile_bytes(current))

    def _undo_lockfile_migration(self) -> None:
        """Put the legacy lockfile back when this attempt left its bytes unchanged."""
        migrated, self._migrated_lockfile = self._migrated_lockfile, None
        if migrated is None:
            return
        current, legacy, snapshot = migrated
        from apm_cli.deps.lockfile_regular import read_lockfile_bytes

        with contextlib.suppress(OSError):
            if not present(legacy) and read_lockfile_bytes(current) == snapshot:
                rename_in(None, current, legacy)

    def journal_materialization_moves(
        self, moved: tuple[tuple[Path, Path, tuple[Path, ...]], ...]
    ) -> None:
        """Follow ``apm_modules`` copies this attempt moved (#5418 re-key).

        A rollback, or a declined update, moves them back
        (:func:`apm_cli.core.deployment_reanchor.restore_materializations`);
        a commit removes the parent directories the moves left empty.
        """
        self._materialization_moves = (*self._materialization_moves, *moved)

    def _restore_materialization_moves(self, moved: tuple = ()) -> None:
        moved = moved or self._materialization_moves
        self._materialization_moves = ()
        if not moved:
            return
        if not self._lock_keeps_legacy_keys():
            # Native registration flushed the re-keyed lock: slots stay where it names them.
            self._remove_emptied_parents(moved)
            return
        from apm_cli.core.deployment_reanchor import restore_materializations
        from apm_cli.core.remediation import LOCAL_SLOT_RESTORE

        for path in restore_materializations(moved, self.apm_modules_dir):
            if self._logger is None:
                continue
            self._logger.warning(f"Could not move {path} back. {LOCAL_SLOT_RESTORE.sentence()}")

    def _settle_materialization_moves(self) -> None:
        """Keep the moves until the staged lockfile reaches disk.

        An outer writer (``apm update``) commits after this transaction: a
        failed or abandoned write moves the copies back, so the unchanged
        lock still names them; a successful one removes the emptied parents.
        """
        moved, self._materialization_moves = self._materialization_moves, ()
        if not moved:
            return
        from apm_cli.deps.lockfile_write_authority import (
            after_lockfile_commit,
            unless_lockfile_commits,
        )

        unless_lockfile_commits(lambda: self._restore_materialization_moves(moved))
        after_lockfile_commit(lambda: self._remove_emptied_parents(moved))

    def _remove_emptied_parents(self, moved: tuple) -> None:
        from apm_cli.integration.base_integrator import BaseIntegrator

        BaseIntegrator.cleanup_empty_parents(
            [current for current, _target, _created in moved], stop_at=self.apm_modules_dir
        )

    def _lock_keeps_legacy_keys(self) -> bool:
        """Whether the lockfile on disk still records the re-keyed rows by legacy keys."""
        from apm_cli.deps.lockfile import get_lockfile_path
        from apm_cli.deps.lockfile_regular import read_lockfile_bytes
        from apm_cli.install.phases.lockfile_rekey import legacy_local_keys

        try:
            data = read_lockfile_bytes(get_lockfile_path(self.apm_modules_dir.parent))
        except OSError:
            return True
        return legacy_local_keys(data, self.manifest_path.parent) != set()

    def track_created_target_roots(self, roots: list[Path]) -> None:
        """Follow the target roots this attempt creates; rollback removes empty ones."""
        self._created_target_roots = roots

    def _remove_created_target_roots(self) -> None:
        """Remove target roots this attempt created that a failure left empty (#4159)."""
        from apm_cli.install.deploy_snapshot import remove_empty_directories

        remove_empty_directories(self._created_target_roots)

    @property
    def restores_deploy_targets(self) -> bool:
        """Whether rollback will restore the paths the deploy journal recorded."""
        journal = self._deploy_journal
        return journal is not None and bool(journal.units)

    def release_deploy_targets(self) -> None:
        """Every gate that scans deployed bytes passed: keep the journal until the lock commits.

        With nothing staged that settlement would run at once, before the install's
        services verdict can refuse and roll back: when that verdict is pending (a
        skipped plugin beside declared servers), the journal waits for the services
        phase, which releases it once the verdict is settled (#7570 review).
        """
        from apm_cli.deps import lockfile_write_authority as authority
        from apm_cli.install.outcome import result_from_install_context, service_verdict_pending

        ctx, self._install_ctx = self._install_ctx, None
        if (
            ctx is not None
            and not ctx.lockfile_only
            and ctx.reconcile_services is not None
            and authority.nothing_staged()
            and service_verdict_pending(result_from_install_context(ctx))
        ):
            ctx.journal_awaits_services = self
            return
        with self._lock:
            journal = self._deploy_journal
            if journal is None or self._journal_released:
                return
            self._journal_released = True
            if self._journal_held_until_commit:
                return
        # The journal names the lockfile bytes before their write, marks the commit after (#6383).
        authority.before_lockfile_write(journal._note_intent)
        # Settle at the durable commit, before any fallible post-commit action.
        self._manifest_waits = True
        authority.after_lockfile_commit(self._settle_deploy_then_manifest, first=True)

    def _settle_deploy_then_manifest(self) -> None:
        """Settle the deploy journal, then the manifest record that waited for it (#6398)."""
        self._manifest_waits = False
        self._settle_deploy_journal()
        settle, self._manifest_settle = self._manifest_settle, None
        if settle is not None:
            settle()

    def _settle_at_lockfile_commit(self) -> bool:
        """Keep a released journal until the staged lockfile reaches disk (#4664).

        A command running the pipeline in its own lockfile writer (``apm update``,
        ``apm deps update``) completes this transaction before the writer commits.
        The journal then still restores every deployed path if that commit fails or
        the command is abandoned; a successful commit settles it (release_deploy_targets).
        """
        from apm_cli.deps.lockfile_write_authority import unless_lockfile_commits

        if not self._journal_released or self._deploy_journal is None:
            return False
        return unless_lockfile_commits(self._undo_deploys)

    def _undo_deploys(self) -> None:
        """Restore the journaled paths and drop target roots this attempt created.

        Rollback and an uncommitted completed transaction (#4664) both undo here.
        """
        self._restore_deploy_targets()
        self._remove_created_target_roots()

    def _take_deploy_journal(self) -> DeployJournal | None:
        """Stop listening at the write seam and hand over the journal."""
        from apm_cli.integration import write_seam

        with self._lock:
            journal, self._deploy_journal = self._deploy_journal, None
        write_seam.stop_listening(self._record_deploy_write)
        return journal

    def _settle_deploy_journal(self) -> None:
        """The lockfile records what was written: drop the pre-write copies.

        The journal first names the lockfile on disk (the bytes its intent
        named before the write, else the lockfile read back), so a kill before
        the copies are gone settles it too (#4863). A mark that fails rolls the
        attempt back (:meth:`_abort_commit`), as a failed commit does (#6383).
        """
        journal = self._take_deploy_journal()
        if journal is None:
            return
        if journal.store is not None:
            committed = journal.intent or _committed_lockfile(self.apm_modules_dir.parent)
            if committed is not None:
                try:
                    journal.mark_commit(committed)
                except BaseException:
                    self._abort_commit(journal)
                    raise
        journal.discard()

    def _abort_commit(self, journal: DeployJournal) -> None:
        """Put back the journaled paths, the lockfile the commit replaced, then apm.yml.

        The journal is kept, with a durable record of both lockfiles, until both are back (#6398).
        """
        from apm_cli.deps import lockfile_write_authority as authority
        from apm_cli.deps.lockfile import get_lockfile_path
        from apm_cli.install.deploy_replay_state import report_deploy_restore
        from apm_cli.install.journal_modes import note_abort

        lock = get_lockfile_path(self.apm_modules_dir.parent)
        written, prior = authority.replaced_lockfile(lock)
        if written:  # durable if it can be; the rollback below runs from memory either way
            note_abort(journal, prior)
        issues = journal.restore(keep=written)
        report_deploy_restore(self._logger, issues)  # before the commit error is re-raised
        authority.put_back_replaced_lockfile(lock)
        self._restore_manifest()
        if self._manifest_restored():
            self._discard_manifest_journal()
        if not issues:
            journal.discard()

    def _restore_deploy_targets(self) -> None:
        """Put every journaled path back and discard the lockfile this attempt staged."""
        from apm_cli.deps.lockfile_write_authority import discard_staged_lockfile_writes

        journal = self._take_deploy_journal()
        if journal is None:
            return
        # A rolled-back attempt never publishes its staged lockfile, even lockfile-only.
        discard_staged_lockfile_writes()
        if not journal.units:
            journal.discard()
            return
        from apm_cli.install.deploy_replay_state import report_deploy_restore

        report_deploy_restore(self._logger, journal.restore())

    def stage_consent(self, *consent: Any) -> None:
        """Hold a trust "yes" (allow, deny, baseline, user scope) until the lockfile lands."""
        self._staged_consent = consent

    def rollback(self) -> None:
        """Restore the manifest, journaled deploy paths and resolution paths."""
        with self._lock:
            if self.committed or self._rolled_back:
                return
            try:
                self._discard_deploy_evidence()
                self._ref_pins.discard()
                try:
                    self._verdicts.discard()
                    self._undo_deploys()
                finally:
                    try:
                        cleanup_issues = self._resolution.rollback() or []
                        self._report_resolution_cleanup_issues(cleanup_issues)
                    finally:
                        self._restore_materialization_moves()
                        self._restore_manifest()
                        if self._manifest_restored():
                            self._discard_manifest_journal()
                        self._undo_lockfile_migration()
                self._rolled_back = True
                self._completed = True
            finally:
                self._release_workspace_lock()

    def fail(self, error: BaseException) -> InstallResult:
        """Rollback and return a structured failed install result."""
        self.rollback()
        return InstallResult(disposition=InstallDisposition.FAILED, exit_code=1, error=error)

    def __enter__(self) -> InstallTransaction:
        """Enter this install attempt."""
        return self

    def __exit__(self, exc_type, exc, tb) -> Literal[False]:
        """Rollback every uncommitted exit and preserve exception semantics."""
        if exc is not None or not self._completed:
            self.rollback()
        return False

    def _restore_manifest(self) -> None:
        """Atomically restore the byte-exact manifest snapshot when present (or drop a staged one)."""
        _maybe_rollback_manifest(
            self.manifest_path,
            self._manifest_snapshot,
            self._logger,
            self._manifest_existed,
            link=getattr(self, "_manifest_link", None),
            journal=self._manifest_journal,
        )

    def _release_workspace_lock(self) -> None:
        """Release this transaction's nested lifecycle acquisition once."""
        register_manifest_owner(self, live=False)
        if self._workspace_lock_finalizer is not None:
            self._workspace_lock_finalizer()


def resolution_for_context(ctx: Any) -> ResolutionStagingSession:
    """Return the context transaction's journal, creating a legacy adapter."""
    if ctx.transaction is None:
        ctx.transaction = InstallTransaction(
            manifest_path=manifest_file(ctx.source_root),
            apm_modules_dir=ctx.apm_modules_dir,
            validation=None,
            logger=ctx.logger,
            acquire_lock=False,
        )
    return cast(ResolutionStagingSession, ctx.transaction.resolution)


def transactional_pipeline(
    run: Callable[..., InstallResult | None],
) -> Callable[..., InstallResult]:
    """Supply a compatibility transaction and rollback every exceptional exit."""

    @wraps(run)
    def wrapped(*args: Any, **kwargs: Any) -> InstallResult:
        transaction = kwargs.get("transaction")
        owns_transaction = transaction is None
        if transaction is None:
            from apm_cli.core.scope import InstallScope, get_manifest_path, get_modules_dir

            scope = kwargs.get("scope") or InstallScope.PROJECT
            try:
                manifest_path = get_manifest_path(scope)
                modules_dir = get_modules_dir(scope)
            except (AttributeError, TypeError):
                manifest_path = manifest_file(Path.cwd())
                modules_dir = Path.cwd() / "apm_modules"
            transaction = InstallTransaction(
                manifest_path=manifest_path,
                apm_modules_dir=modules_dir,
                validation=None,
                logger=kwargs.get("logger"),
                # apm lock and a dry run never touch deployed files (#4863).
                recover_deploys=not (kwargs.get("lockfile_only") or kwargs.get("dry_run")),
            )
            kwargs["transaction"] = transaction
        try:
            result = run(*args, **kwargs)
        except BaseException:
            transaction.rollback()
            raise
        if result is None:
            result = InstallResult()
        if owns_transaction:
            result = transaction.complete(result)
        return result

    return wrapped


def stage_existing_copy(ctx: Any, path: Path, locked: Any, *, skip: bool = False) -> None:
    """Preserve an existing ``apm_modules`` copy before a re-fetch replaces it.

    The install transaction restores it byte for byte when the attempt is
    refused (for example on a content hash mismatch) and discards it once the
    attempt completes, so a refused install leaves ``apm_modules`` as it was.
    Only a copy whose *locked* row records a ``content_hash`` is staged: that is
    the row a content hash refusal can reject. *skip* marks a copy this attempt
    already fetched (it is staged already).
    """
    if skip or not getattr(locked, "content_hash", None):
        return
    if present(path):
        resolution_for_context(ctx).prepare_path(path)


def __getattr__(name: str) -> Any:
    """``journaled_apply`` and ``ApplyRestoreIncomplete`` live in install/transaction_journal.py
    (light, so ``apm prune`` never loads this module, #7250); this historical import path
    resolves them lazily, so importing the install transaction loads no extra module."""
    if name in ("journaled_apply", "ApplyRestoreIncomplete"):
        from apm_cli.install import transaction_journal

        return getattr(transaction_journal, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
