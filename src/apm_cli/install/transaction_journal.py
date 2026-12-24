"""Deploy-journal helpers of the install transaction owner (install/transaction.py).

Moved verbatim from transaction.py, which imports them back and stays the
one completion and rollback owner.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.install.deploy_snapshot import DeployJournal


def _defer_to_lockfile_commit(journal: DeployJournal) -> bool:
    """Bind *journal* to the staged lockfile: restored unless it commits, else discarded."""
    from apm_cli.deps.lockfile_write_authority import (
        after_lockfile_commit,
        unless_lockfile_commits,
    )

    if not unless_lockfile_commits(lambda: _put_back(journal)):
        return False
    after_lockfile_commit(journal.discard)
    return True


def _put_back(journal: DeployJournal) -> list:
    """Restore every path *journal* recorded, naming each one that could not be."""
    # restore() discards the journal once every path is back, and otherwise keeps
    # the pre-command copies in a recovery folder: never delete that folder here.
    issues = journal.restore()
    if issues:  # never let a failed commit read as "nothing changed"
        from apm_cli.install.deploy_snapshot import RETAINED_COPIES_REASON
        from apm_cli.utils.console import _rich_error, _rich_warning

        for path, why in issues:
            if why == RETAINED_COPIES_REASON:
                _rich_warning(f"The pre-command copies are kept in {path}.")
            else:
                _rich_error(f"Could not put {path} back after the failed command: {why}")
    return issues


# The journal of the local-bundle install running now, with its record and seam.
_BUNDLE_JOURNAL: contextvars.ContextVar[tuple | None] = contextvars.ContextVar(
    "apm_local_bundle_journal", default=None
)


class BundleRecord:
    """Whether the running local-bundle install staged its own lockfile record.

    A lockfile staged before that (a scope re-check retiring another bundle's
    hooks drops its rows) does not record this deploy (#7294).
    """

    __slots__ = ("notes", "staged")

    def __init__(self) -> None:
        self.staged = False
        self.notes: list[Callable[[bool], None]] = []

    def settle_notes(self, kept: bool) -> None:
        """Run each note once with whether this deploy kept its writes.

        Runs once the outcome is final, so a note that cannot be written (a closed
        output pipe) changes nothing and must not skip the lockfile's other actions.
        """
        notes, self.notes = self.notes, []
        for note in notes:
            with contextlib.suppress(OSError):
                note(kept)


@contextlib.contextmanager
def local_bundle_deploy_journal(
    journal: DeployJournal, record: BundleRecord, seam
) -> Iterator[None]:
    """Make *journal* the one :func:`deploy_put_back_on_failure` restores from."""
    token = _BUNDLE_JOURNAL.set((journal, record, seam))
    try:
        yield
    finally:
        _BUNDLE_JOURNAL.reset(token)


def after_bundle_outcome(note: Callable[[bool], None]) -> None:
    """Run *note* with whether the running local-bundle deploy keeps its writes.

    :func:`bind_bundle_journal` runs it once the outcome is final: after the put-back,
    or after the lockfile commit, so a message about those writes says what stays
    on disk, not what one stage saw (#7294). With no journal active nothing puts the
    writes back, so they are kept.
    """
    active = _BUNDLE_JOURNAL.get()
    if active is None:
        note(True)
    else:
        active[1].notes.append(note)


def note_bundle_recorded() -> None:
    """Mark the running local-bundle install's lockfile record as staged."""
    active = _BUNDLE_JOURNAL.get()
    if active is not None:
        active[1].staged = True


@contextlib.contextmanager
def deploy_put_back_on_failure() -> Iterator[None]:
    """Put back the local-bundle deploy this block wrote when it raises (#7229).

    Wraps only the deploy itself: a refused deploy leaves every path as it
    found it. A later failure before the bundle's lockfile record is staged
    (MCP wiring) is put back by :func:`bind_bundle_journal` (#7290); one after
    it (a kept LSP entry, an unproven legacy skill) keeps what the lockfile
    records.
    """
    active = _BUNDLE_JOURNAL.get()
    try:
        yield
    except BaseException:
        if active is not None:
            restore_unrecorded_deploy(*active)
        raise


def restore_unrecorded_deploy(journal: DeployJournal, record: BundleRecord, seam) -> None:
    """Put back a local-bundle deploy that failed before its lockfile record (#7229).

    Once the bundle's own lockfile record is staged, nothing is put back. Before
    it, every journaled write goes back; :func:`_local_bundle_journal` then
    commits nothing it staged (#7294).
    """
    from apm_cli.integration import write_seam

    write_seam.stop_listening(seam)
    if record.staged:
        return
    # What it staged is discarded once, where the failure reaches the journal's owner.
    _put_back(journal)
    # Copies kept after a partial restore stay for the user: settling never removes them.
    journal.store = None


def bind_bundle_journal(
    journal: DeployJournal,
    settle: Callable[[], None],
    *,
    abandoned: bool = False,
    announce: bool = False,
    outcome: Callable[[bool], None] | None = None,
) -> None:
    """Settle a local-bundle install's deploy journal with its lockfile (#5046, #7262).

    An *abandoned* install (an interrupt, a check refusal, or a failure before
    its lockfile was staged, which commit nothing) puts every journaled write
    back now, as the install transaction's rollback does, so one rerun is a
    clean install (#7290); *announce* says so, as the install transaction does.
    A staged lockfile that never reaches disk puts them back too; one that
    commits settles the journal. *outcome* then hears whether the writes were
    kept, once that is final (#7294).
    """
    from apm_cli.deps import lockfile_write_authority as authority

    said = outcome or (lambda _kept: None)

    def put_back_once() -> None:
        # A journal put back or settled already (#7229's restore of a raising deploy
        # discards its store) has nothing left to restore: never restore it twice.
        if journal.store is not None:
            _put_back(journal)

    if abandoned:
        if journal.store is not None:
            wrote = bool(journal.units)
            if not _put_back(journal) and wrote and announce:
                from apm_cli.utils.console import _rich_info

                _rich_info("Deployed files restored to their previous state.", symbol="info")
        said(False)
        return

    def put_back_uncommitted() -> None:
        put_back_once()
        said(False)

    authority.unless_lockfile_commits(put_back_uncommitted)
    authority.before_lockfile_write(journal._note_intent)
    authority.after_lockfile_commit(settle, first=True)
    authority.after_lockfile_commit(lambda: said(True))


def _deploy_root_of(apm_modules_dir: Path) -> Path:
    """The deploy root of the workspace whose ``apm_modules`` is *apm_modules_dir*."""
    from apm_cli.core.scope import get_workspace_deploy_root

    return get_workspace_deploy_root(Path(os.path.abspath(apm_modules_dir)).parent)


def _receipts_directory(root: Path) -> Path:
    """The deployment receipts directory: the parent of every receipt file."""
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    return materialization_evidence_paths(root, InstallScope.PROJECT)[0].parent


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


class ApplyRestoreIncomplete(Exception):
    """A failed fast apply could not put every path back; the full run must not start."""

    def __init__(self, issues: list[tuple[Path, str]]) -> None:
        from apm_cli.install.deploy_replay_state import restore_headline

        self.issues = issues
        super().__init__(restore_headline(issues))


@contextlib.contextmanager
def journaled_apply(
    contain: Path, *, until_lockfile_commits: bool = False
) -> Iterator[DeployJournal]:
    """Journal one verified fast apply (install/diff_apply.py) like an install's deploys.

    The caller records each path it creates; every path written at the
    integrator write seam inside the block is recorded, with its expected
    bytes and its post-write seal, too. If the block raises, every recorded
    path is restored before the exception propagates; a restore that leaves
    any path behind raises :class:`ApplyRestoreIncomplete`. Call it under the
    lifecycle lock, after the install entry replayed any journal a killed
    install left (#4863).

    *until_lockfile_commits* keeps the journal past a successful block while
    the command's writer scope holds a staged lockfile: a commit that fails, or
    a command abandoned before it, restores every recorded path too, and the
    commit discards the journal.
    """
    from apm_cli.core.scope import get_apm_home
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration import write_seam

    store_parent = get_apm_home() / "install-snapshots"
    journal = DeployJournal(store_parent)
    # *contain* (the project) bounds the rollback only; nothing is persisted for replay.
    journal.contain = Path(os.path.abspath(contain))

    def seam(
        path: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        journal.record(path, contents=contents, expected=expected, size=size)

    write_seam.listen(seam, journal.after_write, journal=journal.token)
    try:
        yield journal
    except BaseException as exc:
        write_seam.stop_listening(seam)
        if issues := journal.restore():
            raise ApplyRestoreIncomplete(issues) from exc
        raise
    write_seam.stop_listening(seam)
    from apm_cli.install.transaction_journal import _defer_to_lockfile_commit

    if until_lockfile_commits and _defer_to_lockfile_commit(journal):
        return
    journal.discard()
