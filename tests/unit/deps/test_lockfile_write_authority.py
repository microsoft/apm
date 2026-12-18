"""lockfile-write-authority owner: when apm.lock.yaml reaches disk, and by whom (#4121)."""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Callable
from pathlib import Path

import click
import pytest
import yaml

from apm_cli.core.termination import request_termination
from apm_cli.deps.lockfile_write_authority import (
    LockfileCommitError,
    LockfileWriter,
    after_lockfile_commit,
    before_lockfile_commit,
    before_lockfile_write,
    flush_lockfile_writes,
    has_staged_lockfile,
    lockfile_exists,
    lockfile_write_scope,
    observe_lockfile_writers,
    provisional_lockfile_writes,
    put_back_replaced_lockfile,
    remove_lockfile,
    replaced_lockfile,
    restore_lockfile_bytes,
    stage_document,
    stage_lockfile,
    staged_lockfile_text,
    unless_lockfile_commits,
)
from apm_cli.install.errors import PolicyViolationError

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-lockfile-write-authority")]

DOC_A = "lockfile_version: '4'\ndependencies: []\n"
DOC_B = "lockfile_version: '4'\ndependencies:\n- repo_url: acme/x\n"


@pytest.fixture
def lock(tmp_path: Path) -> Path:
    return tmp_path / "apm.lock.yaml"


# -- outside a writer --------------------------------------------------------------


def test_outside_a_writer_nothing_is_staged(lock: Path) -> None:
    assert stage_lockfile(lock, DOC_A) is False
    assert has_staged_lockfile(lock) is None
    assert staged_lockfile_text(lock) is None
    lock.write_text(DOC_B, encoding="utf-8")
    assert staged_lockfile_text(lock) == DOC_B
    assert lockfile_exists(lock) is True


def test_outside_a_writer_remove_and_restore_hit_disk(lock: Path) -> None:
    lock.write_text(DOC_A, encoding="utf-8")
    remove_lockfile(lock)
    assert not lock.exists()
    remove_lockfile(lock)  # missing is fine
    restore_lockfile_bytes(lock, DOC_B.encode())
    assert lock.read_bytes() == DOC_B.encode()


def test_outside_a_writer_after_commit_runs_at_once_and_flush_is_a_no_op(lock: Path) -> None:
    ran: list[str] = []
    after_lockfile_commit(lambda: ran.append("now"))
    flush_lockfile_writes()
    assert ran == ["now"]
    assert not lock.exists()


# -- staging inside a writer -----------------------------------------------------


def test_a_writer_stages_then_commits_once_on_success(lock: Path) -> None:
    ran: list[str] = []
    with lockfile_write_scope(LockfileWriter.INSTALL):
        assert stage_lockfile(lock, DOC_A) is True
        assert stage_lockfile(lock, DOC_B) is True
        assert not lock.exists()
        assert has_staged_lockfile(lock) is True
        assert staged_lockfile_text(lock) == DOC_B
        assert lockfile_exists(lock) is True
        after_lockfile_commit(lambda: ran.append(lock.read_text(encoding="utf-8")))
        assert ran == []
    assert lock.read_text(encoding="utf-8") == DOC_B
    assert ran == [DOC_B]


def test_a_writer_that_stages_nothing_writes_nothing(lock: Path) -> None:
    ran: list[str] = []
    with lockfile_write_scope(LockfileWriter.LOCK):
        assert has_staged_lockfile(lock) is None
        after_lockfile_commit(lambda: ran.append("now"))
        assert ran == ["now"]
    assert not lock.exists()


def _other_spellings(lock: Path) -> list[Path]:
    """Spellings of *lock* that only an absolute, normalized key folds together."""
    nested = lock.parent / "nested"
    nested.mkdir(exist_ok=True)
    spellings = [nested / ".." / lock.name]
    # A relative spelling exists only on the working directory's drive (Windows).
    if Path.cwd().drive == lock.drive:
        spellings.append(Path(os.path.relpath(lock)))
    return spellings


def test_staged_reads_are_keyed_by_absolute_path(lock: Path) -> None:
    for spelling in _other_spellings(lock):
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(spelling, DOC_A)
            assert staged_lockfile_text(lock) == DOC_A
            assert has_staged_lockfile(lock) is True
        assert lock.read_text(encoding="utf-8") == DOC_A
        lock.unlink()


def test_an_unstaged_path_in_a_writer_reads_disk(lock: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.lock.yaml"
    other.write_text(DOC_B, encoding="utf-8")
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        assert has_staged_lockfile(other) is None
        assert staged_lockfile_text(other) == DOC_B
        assert lockfile_exists(other) is True
        assert lockfile_exists(tmp_path / "missing.yaml") is False


def test_a_removed_lockfile_stays_removed_for_the_rest_of_the_command(lock: Path) -> None:
    lock.write_text(DOC_A, encoding="utf-8")
    with lockfile_write_scope(LockfileWriter.UNINSTALL):
        stage_lockfile(lock, DOC_B)
        remove_lockfile(lock)
        assert not lock.exists()
        assert has_staged_lockfile(lock) is False
        assert staged_lockfile_text(lock) is None
        assert lockfile_exists(lock) is False
    assert not lock.exists()


def test_a_removal_opens_the_scope_and_runs_after_commit_actions(lock: Path) -> None:
    lock.write_text(DOC_A, encoding="utf-8")
    ran: list[bool] = []
    with lockfile_write_scope(LockfileWriter.PRUNE):
        remove_lockfile(lock)
        after_lockfile_commit(lambda: ran.append(lock.exists()))
        assert ran == []
    assert ran == [False]


def test_a_removal_after_a_flushed_commit_reports_the_lockfile_gone(
    lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removal is what the command left: after an earlier flushed commit the
    previous-state owner hears that the lockfile is gone, not the flushed bytes."""
    noted: list[bytes | None] = []
    monkeypatch.setattr(
        "apm_cli.deps.previous_user_state.note_published",
        lambda path, data: noted.append(data),
    )
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        flush_lockfile_writes()
        remove_lockfile(lock)

    assert noted == [DOC_A.encode(), None]
    assert not lock.exists()


def test_a_restore_discards_what_was_staged(lock: Path) -> None:
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_B)
        restore_lockfile_bytes(lock, DOC_A.encode())
        assert has_staged_lockfile(lock) is None
        assert staged_lockfile_text(lock) == DOC_A
    assert lock.read_text(encoding="utf-8") == DOC_A


def test_restore_inside_a_writer_needs_nothing_staged_for_that_path(
    lock: Path, tmp_path: Path
) -> None:
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(tmp_path / "other.yaml", DOC_B)
        restore_lockfile_bytes(lock, DOC_A.encode())
    assert lock.read_text(encoding="utf-8") == DOC_A


def test_reads_alone_never_turn_a_failure_into_a_commit(lock: Path) -> None:
    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        with provisional_lockfile_writes():
            stage_lockfile(lock, DOC_A)
        staged_lockfile_text(lock)
        lockfile_exists(lock)
        raise RuntimeError("failed before changing state")
    assert not lock.exists()


@pytest.mark.skipif(not hasattr(os, "fchmod"), reason="POSIX file modes")
def test_a_new_lockfile_gets_the_umask_mode_not_a_private_one(lock: Path) -> None:
    previous = os.umask(0o022)
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, DOC_A)
    finally:
        os.umask(previous)
    assert lock.stat().st_mode & 0o777 == 0o644


def test_restore_keeps_bytes_exactly(lock: Path) -> None:
    restore_lockfile_bytes(lock, b"a: 1\r\nb: 2\r\n")
    assert lock.read_bytes() == b"a: 1\r\nb: 2\r\n"


def test_a_flush_commits_early_and_staging_continues(lock: Path) -> None:
    ran: list[str] = []
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        after_lockfile_commit(lambda: ran.append("first"))
        flush_lockfile_writes()
        assert lock.read_text(encoding="utf-8") == DOC_A
        assert ran == ["first"]
        assert has_staged_lockfile(lock) is None
        stage_lockfile(lock, DOC_B)
        assert lock.read_text(encoding="utf-8") == DOC_A
    assert lock.read_text(encoding="utf-8") == DOC_B
    assert ran == ["first"]


def test_commits_follow_the_order_of_the_latest_write(tmp_path: Path) -> None:
    first, second = tmp_path / "a.yaml", tmp_path / "b.yaml"
    order: list[str] = []

    def record(path: Path, *_args: object, **_kwargs: object) -> None:
        order.append(Path(path).name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("apm_cli.utils.atomic_io.atomic_write_text", record)
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(first, DOC_A)
            stage_lockfile(second, DOC_A)
            stage_lockfile(first, DOC_B)
    assert order == ["b.yaml", "a.yaml"]


def test_an_unchanged_document_is_not_rewritten(lock: Path) -> None:
    on_disk = "lockfile_version: '4'   # keep this comment\ndependencies: []\n"
    lock.write_text(on_disk, encoding="utf-8")
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
    assert lock.read_text(encoding="utf-8") == on_disk


def test_a_document_staged_as_data_commits_its_rendered_text(lock: Path) -> None:
    with lockfile_write_scope(LockfileWriter.INSTALL):
        assert stage_document(lock, {"lockfile_version": "4", "dependencies": []}) is True
        staged = staged_lockfile_text(lock)
        assert not lock.exists()
    assert staged is not None
    assert lock.read_text(encoding="utf-8") == staged
    assert yaml.safe_load(staged) == {"lockfile_version": "4", "dependencies": []}


def test_a_document_staged_as_data_keeps_disk_bytes_when_unchanged(lock: Path) -> None:
    on_disk = "lockfile_version: '4'   # keep this comment\ndependencies: []\n"
    lock.write_text(on_disk, encoding="utf-8")
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_document(lock, {"lockfile_version": "4", "dependencies": []})
    assert lock.read_text(encoding="utf-8") == on_disk


def test_a_first_after_commit_action_runs_before_every_other(lock: Path) -> None:
    ran: list[str] = []
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        after_lockfile_commit(lambda: ran.append("a"))
        after_lockfile_commit(lambda: ran.append("b"))
        after_lockfile_commit(lambda: ran.append("first"), first=True)
        after_lockfile_commit(lambda: ran.append("c"))
        assert ran == []
    assert ran == ["first", "a", "b", "c"]


class _Killed(Exception):
    """Stands in for the process exit the commit-point kill seam performs."""


@pytest.mark.parametrize("fails", [False, True])
def test_the_kill_seam_fires_only_at_a_successful_commit_point(
    lock: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """``APM_TEST_LOCK_COMMIT=kill`` ends a succeeding command before it commits;
    a failing command that changed state commits without reaching that seam."""

    def killed(code: int) -> None:
        raise _Killed(code)

    monkeypatch.setenv("APM_TEST_LOCK_COMMIT", "kill")
    monkeypatch.setattr(os, "_exit", killed)
    expected = RuntimeError if fails else _Killed
    with pytest.raises(expected), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        if fails:
            raise RuntimeError("deploy failed")
    assert lock.exists() is fails


def test_a_dropped_sigterm_interrupt_stops_at_the_commit_point_before_any_mark(
    lock: Path,
) -> None:
    """A SIGTERM whose interrupt a finalizer dropped abandons the commit (#6457)."""
    ran: list[str] = []
    with pytest.raises(KeyboardInterrupt), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        before_lockfile_commit(lambda: ran.append("mark"))
        unless_lockfile_commits(lambda: ran.append("abandoned"))
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            request_termination()
    assert not lock.exists()
    assert ran == ["abandoned"]


def test_a_sigterm_dropped_in_a_pre_commit_mark_stops_before_publication(lock: Path) -> None:
    """A finalizer drops the SIGTERM after the entry check: nothing publishes (#6457)."""
    ran: list[str] = []

    def mark() -> None:
        ran.append("mark")
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            request_termination()

    with pytest.raises(KeyboardInterrupt), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        before_lockfile_commit(mark)
        unless_lockfile_commits(lambda: ran.append("abandoned"))
    assert not lock.exists()
    assert ran == ["mark", "abandoned"]


def test_a_second_scope_keeps_its_own_safe_points_after_a_first_commit(lock: Path) -> None:
    """One process, two writer scopes: the first commit does not cover the second (#6457)."""
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)

    with pytest.raises(KeyboardInterrupt), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_B)
        with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
            request_termination()
    assert lock.read_text(encoding="utf-8") == DOC_A


def _two_locks(tmp_path: Path) -> tuple[Path, Path]:
    first, second = tmp_path / "a" / "apm.lock.yaml", tmp_path / "b" / "apm.lock.yaml"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(DOC_A.encode("utf-8"))
    return first, second


def test_a_failed_write_over_an_existing_lockfile_names_the_lockfile(
    lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed write changed nothing, so nothing is put back over it (#6457)."""
    lock.write_text(DOC_A, encoding="utf-8")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr("apm_cli.utils.atomic_io.atomic_write_text", fail)
    with pytest.raises(LockfileCommitError) as raised:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, DOC_B)
    assert str(raised.value) == "Could not generate apm.lock.yaml: read-only"
    assert lock.read_text(encoding="utf-8") == DOC_A


def test_a_commit_failing_on_its_second_lockfile_puts_the_first_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing commits until every lockfile is published (#6457)."""
    first, second = _two_locks(tmp_path)
    replace, published = os.replace, []

    def fail_second(source: str, destination: str) -> None:
        published.append(destination)
        if len(published) == 2:
            raise PermissionError("read-only")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second)
    with pytest.raises(LockfileCommitError), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)

    assert first.read_bytes() == DOC_A.encode("utf-8")
    assert not second.exists()
    with pytest.raises(KeyboardInterrupt):  # not durable: a SIGTERM still rolls back
        request_termination()


def test_the_abort_restores_once_and_a_failed_retry_ends_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One owner undoes a publish: the abort's put-back never rewrites a restored lockfile.

    Each attempt publishes the first lockfile and restores it once (2 writes); the abort's
    put-back then finds nothing to restore. The scope-exit retry is ONE fresh all-or-none
    attempt (#6457): it fails on the second lockfile again, so the first gets 4 writes in
    all and every lockfile in the batch ends as it was: the first with its prior bytes,
    the second still absent (#6383).
    """
    first, second = _two_locks(tmp_path)
    replace, writes = os.replace, []

    def fail_second(source: str, destination: str) -> None:
        writes.append(Path(destination))
        if Path(destination) == second:
            raise PermissionError("read-only")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second)
    # Leaving the scope retries the whole re-staged batch, which fails again on the second,
    # and its error would replace a failed assert, so observe inside and assert outside.
    with pytest.raises(LockfileCommitError), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)
        with pytest.raises(LockfileCommitError):
            flush_lockfile_writes()
        after_restore = first.read_bytes(), writes.count(first)
        forgotten = replaced_lockfile(first), put_back_replaced_lockfile(first)

    assert after_restore == (DOC_A.encode("utf-8"), 2), writes  # its publish, one restore
    assert forgotten == ((False, None), False)
    assert writes.count(first) == 4, writes  # the retry's publish, then its one restore
    assert writes.count(second) == 2, writes  # the flush, then exactly one retry
    assert first.read_bytes() == DOC_A.encode("utf-8")  # its prior bytes
    assert not second.exists()  # it had none: never published, nothing left behind


def test_a_sigterm_between_two_lockfiles_restores_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A SIGTERM after the first lockfile publishes, before the second: the command rolls
    back to its pre-command lockfiles and exits as interrupted (#6457)."""
    first, second = _two_locks(tmp_path)
    replace, published = os.replace, []

    def signal_before_second(source: str, destination: str) -> None:
        published.append(destination)
        if len(published) == 2:
            request_termination()
        replace(source, destination)

    monkeypatch.setattr(os, "replace", signal_before_second)
    with pytest.raises(KeyboardInterrupt), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)

    assert first.read_bytes() == DOC_A.encode("utf-8")
    assert not second.exists()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX directory modes")
def test_an_unwritable_second_lockfile_puts_the_first_back_with_one_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only keys actually written are put back, so the first is restored once (#6457)."""
    first, second = _two_locks(tmp_path)
    second.write_bytes(DOC_A.encode("utf-8"))
    replace, written = os.replace, []

    def count(source: str, destination: str) -> None:
        written.append(Path(destination).parent.name)
        replace(source, destination)

    monkeypatch.setattr(os, "replace", count)
    second.parent.chmod(0o500)
    try:
        with pytest.raises(OSError) as raised, lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(first, DOC_B)
            stage_lockfile(second, DOC_B)
    finally:
        second.parent.chmod(0o700)

    assert not getattr(raised.value, "__notes__", None)
    assert first.read_bytes() == DOC_A.encode("utf-8")
    assert second.read_bytes() == DOC_A.encode("utf-8")
    assert written == ["a", "a"]  # the first write, then its one restore


def test_a_failed_restore_never_replaces_the_commit_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command reports why the commit failed; a failed put-back is a note on it."""
    first, second = _two_locks(tmp_path)
    replace, calls = os.replace, []

    def fail_after_first(source: str, destination: str) -> None:
        calls.append(destination)
        if len(calls) > 1:
            raise PermissionError(13, "Permission denied")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_after_first)
    with pytest.raises(LockfileCommitError) as raised, lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)

    assert str(raised.value).startswith("Could not generate apm.lock.yaml")
    assert raised.value.__notes__ == ["Could not restore apm.lock.yaml: Permission denied"]


@pytest.mark.parametrize("dropped_at", [1, 2], ids=["while-publishing", "between-lockfiles"])
def test_a_sigterm_dropped_while_publishing_puts_every_lockfile_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dropped_at: int
) -> None:
    """Dropped by a finalizer during the publication, a SIGTERM still rolls back (#6457)."""
    first, second = _two_locks(tmp_path)
    replace, calls = os.replace, []

    def drop(source: str, destination: str) -> None:
        calls.append(destination)
        if len(calls) == dropped_at:
            with contextlib.suppress(KeyboardInterrupt):  # what Python does inside a finalizer
                request_termination()
        replace(source, destination)

    monkeypatch.setattr(os, "replace", drop)
    with pytest.raises(KeyboardInterrupt), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)

    assert first.read_bytes() == DOC_A.encode("utf-8")
    assert not second.exists()


def test_a_sigterm_delivered_right_after_a_lockfile_replace_restores_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replaced lockfile is always recorded, so a SIGTERM right after it rolls back."""
    first, second = _two_locks(tmp_path)
    replace, calls = os.replace, []

    def signal_after_first(source: str, destination: str) -> None:
        replace(source, destination)
        calls.append(destination)
        if len(calls) == 1:
            request_termination()

    monkeypatch.setattr(os, "replace", signal_after_first)
    with pytest.raises(KeyboardInterrupt), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)

    assert first.read_bytes() == DOC_A.encode("utf-8")
    assert not second.exists()


def test_a_flush_failing_on_its_second_lockfile_republishes_both_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient failure on the second lockfile puts the first back and keeps both staged,
    so the retried flush publishes the whole batch (#6457)."""
    first, second = _two_locks(tmp_path)
    replace, calls = os.replace, []

    def fail_second_once(source: str, destination: str) -> None:
        calls.append(destination)
        if len(calls) == 2:
            raise PermissionError(13, "Permission denied")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second_once)
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(first, DOC_B)
        stage_lockfile(second, DOC_B)
        with pytest.raises(LockfileCommitError):
            flush_lockfile_writes()
        assert first.read_bytes() == DOC_A.encode("utf-8")
        flush_lockfile_writes()

    assert first.read_text(encoding="utf-8") == DOC_B
    assert second.read_text(encoding="utf-8") == DOC_B


def test_a_sigterm_delivered_while_a_failed_commit_puts_lockfiles_back_finishes_the_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publication failed first; a SIGTERM landing mid-restore must not leave the new
    lockfile beside the abandoned deploys: the restore completes, the failure is reported
    (#6457)."""
    first, second = _two_locks(tmp_path)
    replace, calls = os.replace, []

    def fail_second_then_signal_mid_restore(source: str, destination: str) -> None:
        calls.append(destination)
        if len(calls) == 2:
            raise PermissionError(13, "Permission denied")
        if len(calls) == 3:  # the first lockfile's restore
            request_termination()
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second_then_signal_mid_restore)
    abandoned: list[str] = []
    raised: BaseException | None = None
    try:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(first, DOC_B)
            stage_lockfile(second, DOC_B)
            unless_lockfile_commits(lambda: abandoned.append("abandoned"))
    except BaseException as exc:  # a KeyboardInterrupt here is the bug
        raised = exc

    assert type(raised) is LockfileCommitError
    assert len(calls) == 3
    assert first.read_bytes() == DOC_A.encode("utf-8")
    assert not second.exists()
    assert abandoned == ["abandoned"]


def _commit_in_a_thread(lock: Path, swap_point: Callable[[], None] | None) -> list[BaseException]:
    """Commit DOC_B to *lock* in a thread; fail if it blocks, return what it raised."""
    import threading

    raised: list[BaseException] = []

    def commit() -> None:
        try:
            with lockfile_write_scope(LockfileWriter.INSTALL):
                stage_lockfile(lock, DOC_B)
                if swap_point is not None:
                    before_lockfile_commit(swap_point)
        except BaseException as exc:
            raised.append(exc)

    worker = threading.Thread(target=commit, daemon=True)
    worker.start()
    worker.join(timeout=10)
    if worker.is_alive():  # unblock the reader before failing
        os.close(os.open(lock, os.O_WRONLY | os.O_NONBLOCK))
    assert not worker.is_alive(), "the commit blocked on the FIFO"
    return raised


def _swap_in_a_fifo(path: Path) -> None:
    path.unlink()
    os.mkfifo(path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_fifo_swapped_in_before_the_commit_reads_it_is_refused_without_blocking(
    lock: Path,
) -> None:
    """The prior-bytes snapshot reads through the lockfile opener: a FIFO never blocks it."""
    from apm_cli.deps.lockfile_regular import LockfileNotRegularError

    lock.write_text(DOC_A, encoding="utf-8")
    # After staging, before the commit's one read of the prior bytes.
    raised = _commit_in_a_thread(lock, lambda: _swap_in_a_fifo(lock))

    assert len(raised) == 1
    assert isinstance(raised[0], LockfileNotRegularError)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_fifo_swapped_in_after_the_writability_check_is_replaced_unread(
    lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the one read, nothing reads the lockfile again: the atomic write replaces
    a FIFO swapped in there without blocking, and leaves a regular lockfile."""
    lock.write_text(DOC_A, encoding="utf-8")
    monkeypatch.setattr("apm_cli.deps.lockfile.ensure_lockfile_writable", _swap_in_a_fifo)

    raised = _commit_in_a_thread(lock, None)

    assert raised == []
    assert stat.S_ISREG(os.lstat(lock).st_mode)
    assert lock.read_text(encoding="utf-8") == DOC_B


def test_a_commit_refuses_a_symlinked_lockfile(lock: Path, tmp_path: Path) -> None:
    target = tmp_path / "real.yaml"
    target.write_text(DOC_B, encoding="utf-8")
    lock.symlink_to(target)
    with pytest.raises(OSError), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
    assert target.read_text(encoding="utf-8") == DOC_B


def test_a_failed_commit_names_the_lockfile(lock: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr("apm_cli.utils.atomic_io.atomic_write_text", fail)
    ran: list[str] = []
    with pytest.raises(LockfileCommitError) as raised:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            stage_lockfile(lock, DOC_A)
            after_lockfile_commit(lambda: ran.append("never"))
    assert str(raised.value) == "Could not generate apm.lock.yaml: read-only"
    assert ran == []


# -- commit or discard on failure ---------------------------------------------------


class _Refusal(RuntimeError):
    refuses_commit = True


def _wrapped(error: BaseException, *, cause: bool) -> BaseException:
    try:
        try:
            raise error
        except BaseException as inner:
            if cause:
                raise RuntimeError("rendered") from inner
            raise RuntimeError("rendered")  # noqa: B904 - exercise __context__
    except RuntimeError as outer:
        return outer


@pytest.mark.parametrize(
    ("error", "commits"),
    [
        (RuntimeError("deploy failed"), True),
        (SystemExit(1), True),
        (click.exceptions.Exit(1), True),
        (KeyboardInterrupt(), False),
        (_Refusal("blocked"), False),
        (PolicyViolationError("blocked"), False),
        (_wrapped(_Refusal("blocked"), cause=True), False),
        (_wrapped(_Refusal("blocked"), cause=False), False),
        (_wrapped(ValueError("other"), cause=True), True),
    ],
)
def test_a_failed_command_commits_only_unrefused_state_changes(
    lock: Path, error: BaseException, commits: bool
) -> None:
    with pytest.raises(type(error)), lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_A)
        raise error
    assert lock.exists() is commits


def _commits_within(error: BaseException, seconds: float = 0.2) -> bool:
    """Whether a staged write commits after *error*; fails instead of hanging on a cycle."""
    import threading

    from apm_cli.deps.lockfile_write_authority import _commits

    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(_commits(error)), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "walking the cause chain did not terminate"
    return result[0]


def test_a_cause_cycle_terminates_and_still_commits() -> None:
    error = RuntimeError("a")
    other = RuntimeError("b")
    error.__cause__ = other
    other.__context__ = error
    assert _commits_within(error) is True


def test_a_refusal_behind_a_self_cycle_is_still_found() -> None:
    error = RuntimeError("wrapper")
    error.__cause__ = _Refusal("blocked")
    error.__context__ = error
    assert _commits_within(error) is False


def test_a_failure_before_any_write_commits_nothing(lock: Path) -> None:
    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        raise RuntimeError("refused early")
    assert not lock.exists()


def test_provisional_corrections_alone_do_not_commit_on_failure(lock: Path) -> None:
    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        with provisional_lockfile_writes():
            stage_lockfile(lock, DOC_A)
        raise RuntimeError("failed before changing state")
    assert not lock.exists()


def test_provisional_corrections_commit_with_a_later_state_change(
    lock: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other.yaml"
    with pytest.raises(RuntimeError), lockfile_write_scope(LockfileWriter.INSTALL):
        with provisional_lockfile_writes():
            stage_lockfile(lock, DOC_A)
        stage_lockfile(other, DOC_B)
        raise RuntimeError("failed after changing state")
    assert lock.read_text(encoding="utf-8") == DOC_A
    assert other.read_text(encoding="utf-8") == DOC_B


def test_provisional_corrections_commit_on_success(lock: Path) -> None:
    with lockfile_write_scope(LockfileWriter.INSTALL):
        with provisional_lockfile_writes():
            stage_lockfile(lock, DOC_A)
    assert lock.read_text(encoding="utf-8") == DOC_A


# -- writers --------------------------------------------------------------------------


def test_only_registered_writers_open_a_scope() -> None:
    with pytest.raises(TypeError, match="is not a registered lockfile writer"):
        with lockfile_write_scope("install"):  # type: ignore[arg-type]
            pass


def test_a_nested_writer_joins_the_outer_scope(lock: Path) -> None:
    with observe_lockfile_writers() as seen:
        with lockfile_write_scope(LockfileWriter.UPDATE):
            with lockfile_write_scope(LockfileWriter.INSTALL):
                stage_lockfile(lock, DOC_A)
            assert not lock.exists()
            stage_lockfile(lock, DOC_B)
    assert lock.read_text(encoding="utf-8") == DOC_B
    assert seen.declared == [LockfileWriter.UPDATE]
    assert seen.opened == [LockfileWriter.UPDATE]


def test_a_scope_opens_once_at_its_first_write(lock: Path) -> None:
    with observe_lockfile_writers() as seen:
        with lockfile_write_scope(LockfileWriter.INSTALL):
            staged_lockfile_text(lock)
            lockfile_exists(lock)
            has_staged_lockfile(lock)
            after_lockfile_commit(lambda: None)
            flush_lockfile_writes()
            restore_lockfile_bytes(lock, DOC_A.encode())
            assert seen.opened == []
            stage_lockfile(lock, DOC_A)
            stage_lockfile(lock, DOC_B)
            remove_lockfile(lock)
    assert seen.opened == [LockfileWriter.INSTALL]


# -- what a commit names and leaves (#6383, #6330) ---------------------------------


def test_the_journal_names_exactly_the_bytes_the_commit_writes(lock: Path) -> None:
    """The deploy journal records the bytes about to be written (#6383). A CR before a
    CRLF is normalized once, at render time, so the disk holds what the journal named."""
    noted: list[tuple[Path, bytes]] = []
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, "lockfile_version: '4'\r\r\ndependencies: []\n")
        before_lockfile_write(lambda path, data: noted.append((path, data)))

    assert lock.read_bytes() == b"lockfile_version: '4'\r\ndependencies: []\n"
    assert [data for _, data in noted] == [lock.read_bytes()]
    assert os.path.samefile(noted[0][0], lock)


def test_a_commit_records_the_bytes_it_replaced(lock: Path) -> None:
    lock.write_bytes(DOC_A.encode())
    replaced: list[tuple[bool, bytes | None]] = []
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_B)
        after_lockfile_commit(lambda: replaced.append(replaced_lockfile(lock)))

    assert replaced == [(True, DOC_A.encode())]


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, bytes | None]]:
    noted: list[tuple[Path, bytes | None]] = []
    monkeypatch.setattr(
        "apm_cli.deps.previous_user_state.note_published",
        lambda path, data: noted.append((Path(path).resolve(), data)),
    )
    return noted


def test_a_commit_tells_the_previous_state_owner_only_what_it_wrote(
    lock: Path, tmp_path: Path, published: list
) -> None:
    """The ``-g`` rollback keeps the previous pair from what the commit left (#6330);
    an unchanged lockfile is not rewritten, so it is not reported."""
    unchanged = tmp_path / "other" / "apm.lock.yaml"
    unchanged.parent.mkdir()
    unchanged.write_text(DOC_A, encoding="utf-8")
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(lock, DOC_B)
        stage_lockfile(unchanged, DOC_A)

    assert published == [(lock.resolve(), DOC_B.encode())]
    assert lock.read_bytes() == DOC_B.encode()


def test_a_restore_tells_the_previous_state_owner_the_bytes_it_put_back(
    lock: Path, published: list
) -> None:
    restore_lockfile_bytes(lock, b"a: 1\r\nb: 2\r\n")

    assert published == [(lock.resolve(), b"a: 1\r\nb: 2\r\n")]
    assert lock.read_bytes() == b"a: 1\r\nb: 2\r\n"
