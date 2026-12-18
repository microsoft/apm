"""Uninstall's apm.yml edit commits with its lockfile, through install's manifest journal (#6966).

The edit is staged when uninstall drops the declarations: this command reads the
new apm.yml, while the file keeps the user's bytes until the lockfile commits and
is written just before it. A lockfile commit that fails, or an uninstall that stops
before it, leaves apm.yml as the user had it.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

# The journal this uninstall staged apm.yml in, with its prior bytes, until it binds.
_PENDING: list[tuple[Any, bytes]] = []


def stage_manifest(
    apm_yml_path: Path, data: Any, modules_dir: Path, *, user_scope: bool, packages: Any = ()
) -> None:
    """Stage *data* as apm.yml under a manifest journal; written by :func:`bind_to_lock_commit`."""
    from ...install.manifest_journal import ManifestJournal, _regular_or_none, retry_options

    prior = _regular_or_none(apm_yml_path)
    if prior is not None:
        workspace = Path(os.path.abspath(modules_dir)).parent
        options, _ = retry_options(user_scope=user_scope, dev=False)
        # A record a kill leaves names this uninstall; the install that replays it restores apm.yml.
        journal = ManifestJournal(
            apm_yml_path, workspace, prior, list(packages), (options, []), command="uninstall"
        )
        _PENDING.append((journal, prior))
    write_manifest(apm_yml_path, data)


def write_manifest(path: Path, data: Any) -> None:
    """Write round-trip *data* to apm.yml *path* (journaled or direct), then drop parsed
    apm.yml memos so this command's later reads see the new bytes (#6966)."""
    from ...install.manifest_journal import _forget_manifest_reads, publish_journaled_manifest

    if not publish_journaled_manifest(path, data):
        from ...utils.yaml_io import dump_yaml_roundtrip

        dump_yaml_roundtrip(data, path)
    _forget_manifest_reads()


def bind_to_lock_commit(logger: Any) -> None:
    """apm.yml goes to disk with the staged lockfile, or now when none is staged.

    A lockfile commit that fails or is abandoned restores apm.yml (install's
    rollback); the commit drops the journal.
    """
    if not _PENDING:
        return
    journal, prior = _PENDING.pop()
    from ...deps.lockfile_write_authority import after_lockfile_commit, unless_lockfile_commits
    from ...install.manifest_journal import _regular_or_none, publish_now, rollback_manifest

    def abandoned() -> None:
        rollback_manifest(journal.manifest_path, prior, logger, True, journal=journal)
        if _regular_or_none(journal.manifest_path) == prior:
            journal.discard()  # otherwise the record stays for the next install to replay

    if unless_lockfile_commits(abandoned):
        after_lockfile_commit(journal.discard, first=True)
    else:
        publish_now(journal)()


def drop_unbound_edit() -> None:
    """The lockfile was never staged: apm.yml keeps the user's bytes (#6966)."""
    while _PENDING:
        _PENDING.pop()[0].discard()  # staged only: nothing was written


def drops_unbound_manifest(command: Callable[..., Any]) -> Callable[..., Any]:
    """An uninstall that fails before its commit point never writes apm.yml.

    One that succeeds always does: an edit no lockfile commit bound is written as
    the command ends, never dropped.
    """

    @functools.wraps(command)
    def run(*args: Any, **kwargs: Any) -> Any:
        try:
            result = command(*args, **kwargs)
        except SystemExit as exit_:
            if exit_.code in (None, 0):
                bind_to_lock_commit(None)
            raise
        except BaseException:
            drop_unbound_edit()
            raise
        bind_to_lock_commit(None)
        return result

    return run
