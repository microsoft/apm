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


def _put_back(journal: DeployJournal) -> None:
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


# The journal of the local-bundle install running now, with its workspace and seam.
_BUNDLE_JOURNAL: contextvars.ContextVar[tuple | None] = contextvars.ContextVar(
    "apm_local_bundle_journal", default=None
)


@contextlib.contextmanager
def local_bundle_deploy_journal(journal: DeployJournal, workspace: Path, seam) -> Iterator[None]:
    """Make *journal* the one :func:`deploy_put_back_on_failure` restores from."""
    token = _BUNDLE_JOURNAL.set((journal, workspace, seam))
    try:
        yield
    finally:
        _BUNDLE_JOURNAL.reset(token)


@contextlib.contextmanager
def deploy_put_back_on_failure() -> Iterator[None]:
    """Put back the local-bundle deploy this block wrote when it raises (#7229).

    Wraps only the deploy itself: a refused deploy leaves every path as it
    found it. A failure after the deploy (MCP wiring, a kept LSP entry, an
    unproven legacy skill) keeps what it wrote, as before.
    """
    active = _BUNDLE_JOURNAL.get()
    try:
        yield
    except BaseException:
        if active is not None:
            restore_unrecorded_deploy(*active)
        raise


def restore_unrecorded_deploy(journal: DeployJournal, workspace: Path, seam) -> None:
    """Put back a local-bundle deploy that failed before its lockfile was staged (#7229).

    A staged lockfile write or removal means the command recorded its deploy:
    nothing is put back then.
    """
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.lockfile_write_authority import has_staged_lockfile
    from apm_cli.integration import write_seam

    write_seam.stop_listening(seam)
    if has_staged_lockfile(get_lockfile_path(workspace)) is not None:
        return  # a staged write or removal: the command recorded its deploy
    _put_back(journal)
    # Copies kept after a partial restore stay for the user: settling never removes them.
    journal.store = None


def bind_bundle_journal(
    journal: DeployJournal, settle: Callable[[], None], *, abandoned: bool = False
) -> None:
    """Settle a local-bundle install's deploy journal with its lockfile (#5046, #7262).

    An *abandoned* install (an interrupt or a check refusal, which commit nothing)
    puts every journaled write back now, as the install transaction's rollback
    does, so one rerun is a clean install. A staged lockfile that never reaches
    disk puts them back too; one that commits settles the journal.
    """
    from apm_cli.deps import lockfile_write_authority as authority

    def put_back_once() -> None:
        # A journal put back or settled already (#7229's restore of a raising deploy
        # discards its store) has nothing left to restore: never restore it twice.
        if journal.store is not None:
            _put_back(journal)

    if abandoned:
        put_back_once()
        return
    authority.unless_lockfile_commits(put_back_once)
    authority.before_lockfile_write(journal._note_intent)
    authority.after_lockfile_commit(settle, first=True)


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
