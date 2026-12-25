"""Unit tests for apm_cli.utils.file_ops -- retry-aware file operations."""

import errno
import os
import shutil
import stat
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.utils.file_ops import (
    _is_transient_lock_error,
    _on_readonly_retry,
    _retry_on_lock,
    retry_on_sharing_violation,
    robust_copy2,
    robust_copytree,
    robust_replace,
    robust_rmtree,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-rmtree-link-safety")]

# ---------------------------------------------------------------------------
# _is_transient_lock_error
# ---------------------------------------------------------------------------


class TestIsTransientLockError:
    """Test the error classification predicate."""

    def test_ebusy_is_transient(self):
        exc = OSError(errno.EBUSY, "Device busy")
        assert _is_transient_lock_error(exc) is True

    def test_enoent_is_not_transient(self):
        exc = OSError(errno.ENOENT, "No such file or directory")
        assert _is_transient_lock_error(exc) is False

    def test_eacces_is_not_transient_on_unix(self):
        """EACCES on Unix is a real permission problem, not transient."""
        exc = OSError(errno.EACCES, "Permission denied")
        with patch("sys.platform", "linux"):
            assert _is_transient_lock_error(exc) is False

    @patch("sys.platform", "win32")
    def test_winerror_32_is_transient(self):
        """WinError 32 (ERROR_SHARING_VIOLATION) is the canonical AV lock."""
        exc = OSError("sharing violation")
        exc.winerror = 32
        assert _is_transient_lock_error(exc) is True

    @patch("sys.platform", "win32")
    def test_winerror_5_is_transient(self):
        """WinError 5 (ERROR_ACCESS_DENIED) from endpoint protection."""
        exc = OSError("access denied")
        exc.winerror = 5
        assert _is_transient_lock_error(exc) is True

    @patch("sys.platform", "win32")
    def test_winerror_2_is_not_transient(self):
        """WinError 2 (ERROR_FILE_NOT_FOUND) is not transient."""
        exc = OSError("file not found")
        exc.winerror = 2
        assert _is_transient_lock_error(exc) is False

    def test_generic_oserror_not_transient(self):
        """OSError with errno 0 (generic/unknown) is not classified as transient."""
        exc = OSError(0, "generic")
        assert _is_transient_lock_error(exc) is False


# ---------------------------------------------------------------------------
# _retry_on_lock
# ---------------------------------------------------------------------------


class TestRetryOnLock:
    """Test the generic retry loop."""

    def test_success_on_first_try(self):
        result = _retry_on_lock(lambda: 42, "test op")
        assert result == 42

    def test_retries_on_transient_error(self):
        call_count = 0
        exc = OSError(errno.EBUSY, "busy")

        def flaky():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise exc
            return "ok"

        with patch("apm_cli.utils.file_ops._retry_sleep"):
            result = _retry_on_lock(flaky, "test op", max_retries=5)

        assert result == "ok"
        assert call_count == 3

    def test_raises_after_max_retries(self):
        exc = OSError(errno.EBUSY, "busy")

        def always_fail():
            raise exc

        with patch("apm_cli.utils.file_ops._retry_sleep"), pytest.raises(OSError, match="busy"):
            _retry_on_lock(always_fail, "test op", max_retries=2)

    def test_non_transient_error_raises_immediately(self):
        call_count = 0
        exc = OSError(errno.ENOENT, "not found")

        def fail():
            nonlocal call_count
            call_count += 1
            raise exc

        with pytest.raises(OSError, match="not found"):
            _retry_on_lock(fail, "test op", max_retries=5)

        assert call_count == 1

    def test_exponential_backoff(self):
        sleep_calls = []
        exc = OSError(errno.EBUSY, "busy")
        attempt = 0

        def fail_three_times():
            nonlocal attempt
            attempt += 1
            if attempt <= 3:
                raise exc
            return "ok"

        with patch(
            "apm_cli.utils.file_ops._retry_sleep", side_effect=lambda d: sleep_calls.append(d)
        ):
            _retry_on_lock(
                fail_three_times,
                "test",
                initial_delay=0.1,
                backoff_factor=2.0,
                max_delay=10.0,
                max_retries=5,
            )

        assert len(sleep_calls) == 3
        assert sleep_calls[0] == pytest.approx(0.1)
        assert sleep_calls[1] == pytest.approx(0.2)
        assert sleep_calls[2] == pytest.approx(0.4)

    def test_delay_capped_at_max_delay(self):
        sleep_calls = []
        exc = OSError(errno.EBUSY, "busy")
        attempt = 0

        def fail_many():
            nonlocal attempt
            attempt += 1
            if attempt <= 4:
                raise exc
            return "ok"

        with patch(
            "apm_cli.utils.file_ops._retry_sleep", side_effect=lambda d: sleep_calls.append(d)
        ):
            _retry_on_lock(
                fail_many,
                "test",
                initial_delay=1.0,
                backoff_factor=2.0,
                max_delay=2.0,
                max_retries=5,
            )

        # 1.0, 2.0, 2.0, 2.0 -- capped at 2.0
        assert sleep_calls[-1] == pytest.approx(2.0)
        assert all(d <= 2.0 for d in sleep_calls)

    def test_before_retry_called(self):
        cleanup_calls = 0
        exc = OSError(errno.EBUSY, "busy")
        attempt = 0

        def fail_once():
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                raise exc
            return "ok"

        def cleanup():
            nonlocal cleanup_calls
            cleanup_calls += 1

        with patch("apm_cli.utils.file_ops._retry_sleep"):
            _retry_on_lock(fail_once, "test", before_retry=cleanup, max_retries=3)

        assert cleanup_calls == 1

    def test_before_retry_exception_suppressed(self):
        exc = OSError(errno.EBUSY, "busy")
        attempt = 0

        def fail_once():
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                raise exc
            return "ok"

        def bad_cleanup():
            raise OSError("cleanup failed")

        with patch("apm_cli.utils.file_ops._retry_sleep"):
            result = _retry_on_lock(
                fail_once,
                "test",
                before_retry=bad_cleanup,
                max_retries=3,
            )
        assert result == "ok"

    def test_debug_output_omits_sensitive_details(self, capsys):
        exc = OSError(errno.EBUSY, "SENSITIVE_ERROR_SENTINEL")
        attempt = 0

        def fail_once():
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                raise exc
            return "ok"

        with (
            patch("apm_cli.utils.file_ops._retry_sleep"),
            patch.dict(os.environ, {"APM_DEBUG": "1"}),
        ):
            _retry_on_lock(
                fail_once,
                "SENSITIVE_PATH_SENTINEL",
                max_retries=3,
                initial_delay=0.1,
            )

        captured = capsys.readouterr()
        assert "[DEBUG] Transient file lock (attempt 1/3); retrying in 0.10s" in captured.err
        assert "SENSITIVE_PATH_SENTINEL" not in captured.err
        assert "SENSITIVE_ERROR_SENTINEL" not in captured.err


# ---------------------------------------------------------------------------
# robust_rmtree
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows does not honor POSIX execute bits; st_mode & 0o111 is not preserved",
)
def test_robust_copy2_preserves_executable_bits_on_reflink_fast_path(tmp_path):
    src = tmp_path / "source.sh"
    dst = tmp_path / "dest.sh"
    src.write_text("#!/bin/sh\n")
    src.chmod(0o755)

    def fake_clone(src_path: str, dst_path: str) -> bool:
        Path(dst_path).write_bytes(Path(src_path).read_bytes())
        return True

    with patch("apm_cli.utils.reflink.clone_file", side_effect=fake_clone):
        robust_copy2(src, dst)

    assert dst.read_text() == "#!/bin/sh\n"
    assert os.stat(dst).st_mode & 0o111 == 0o111


class TestRobustRmtree:
    """Test the retry-aware rmtree wrapper."""

    def test_removes_normal_directory(self, tmp_path):
        d = tmp_path / "to_remove"
        d.mkdir()
        (d / "file.txt").write_text("hello")
        robust_rmtree(d)
        assert not d.exists()

    def test_handles_readonly_files(self, tmp_path):
        d = tmp_path / "readonly_dir"
        d.mkdir()
        f = d / "readonly.txt"
        f.write_text("locked")
        os.chmod(str(f), stat.S_IREAD)
        robust_rmtree(d)
        assert not d.exists()

    def test_ignore_errors_suppresses_final_failure(self, tmp_path):
        """When ignore_errors=True, don't raise even after all retries."""
        # EBUSY is transient on every platform, so the retry really runs.
        with patch("shutil.rmtree", side_effect=OSError(errno.EBUSY, "busy")) as rmtree:
            robust_rmtree(tmp_path / "nonexistent", ignore_errors=True, max_retries=1)
        assert rmtree.call_count == 2  # the first attempt and its one retry

    def test_raises_without_ignore_errors(self, tmp_path):
        exc = OSError(errno.ENOENT, "not found")
        with patch("shutil.rmtree", side_effect=exc), pytest.raises(OSError):
            robust_rmtree(tmp_path / "nonexistent-dir-for-test")

    def test_retries_on_transient_error(self, tmp_path):
        d = tmp_path / "locked_dir"
        d.mkdir()
        (d / "file.txt").write_text("content")

        rmtree_calls = 0
        original_rmtree = shutil.rmtree

        def flaky_rmtree(*args, **kwargs):
            nonlocal rmtree_calls
            rmtree_calls += 1
            if rmtree_calls == 1:
                exc = OSError(errno.EBUSY, "busy")
                raise exc
            return original_rmtree(*args, **kwargs)

        with (
            patch("shutil.rmtree", side_effect=flaky_rmtree),
            patch("apm_cli.utils.file_ops._retry_sleep"),
        ):
            robust_rmtree(d)

        assert rmtree_calls == 2

    def test_nonexistent_directory_onerror_handles_silently(self, tmp_path):
        """rmtree with onerror callback handles missing dir silently."""
        # shutil.rmtree with an onerror callback suppresses ENOENT,
        # so robust_rmtree also does not raise for non-existent paths.
        robust_rmtree(tmp_path / "definitely-does-not-exist-apm-test")


# ---------------------------------------------------------------------------
# robust_copytree
# ---------------------------------------------------------------------------


class TestRobustCopytree:
    """Test the retry-aware copytree wrapper."""

    def test_copies_normal_directory(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "file.txt").write_text("hello")
        (src / "sub").mkdir()
        (src / "sub" / "nested.txt").write_text("nested")

        dst = tmp_path / "dst"
        result = robust_copytree(src, dst)

        assert result == dst
        assert (dst / "file.txt").read_text() == "hello"
        assert (dst / "sub" / "nested.txt").read_text() == "nested"

    def test_retries_with_partial_cleanup(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "file.txt").write_text("hello")
        dst = tmp_path / "dst"

        copytree_calls = 0
        original_copytree = shutil.copytree

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                # Simulate partial copy then failure
                dst.mkdir(exist_ok=True)
                exc = OSError(errno.EBUSY, "busy")
                raise exc
            return original_copytree(*args, **kwargs)

        with (
            patch("shutil.copytree", side_effect=flaky_copytree),
            patch("apm_cli.utils.file_ops._retry_sleep"),
        ):
            result = robust_copytree(src, dst)

        assert copytree_calls == 2
        assert (result / "file.txt").read_text() == "hello"

    def test_dirs_exist_ok_skips_cleanup(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "file.txt").write_text("hello")
        dst = tmp_path / "dst"
        dst.mkdir()

        cleanup_called = False
        original_copytree = shutil.copytree
        copytree_calls = 0

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                exc = OSError(errno.EBUSY, "busy")
                raise exc
            return original_copytree(*args, **kwargs)

        original_rmtree = shutil.rmtree

        def spy_rmtree(*args, **kwargs):
            nonlocal cleanup_called
            cleanup_called = True
            return original_rmtree(*args, **kwargs)

        with (
            patch("shutil.copytree", side_effect=flaky_copytree),
            patch("shutil.rmtree", side_effect=spy_rmtree),
            patch("apm_cli.utils.file_ops._retry_sleep"),
        ):
            robust_copytree(src, dst, dirs_exist_ok=True)

        # Cleanup should NOT have been called because dirs_exist_ok=True
        assert not cleanup_called


# ---------------------------------------------------------------------------
# robust_copy2
# ---------------------------------------------------------------------------


class TestRobustCopy2:
    """Test the retry-aware copy2 wrapper."""

    def test_copies_normal_file(self, tmp_path):
        src = tmp_path / "source.txt"
        src.write_text("content")
        dst = tmp_path / "dest.txt"

        result = robust_copy2(src, dst)
        assert result == dst
        assert dst.read_text() == "content"

    def test_retries_on_transient_error(self, tmp_path):
        src = tmp_path / "source.txt"
        src.write_text("content")
        dst = tmp_path / "dest.txt"

        copy_calls = 0
        original_copy2 = shutil.copy2

        def flaky_copy2(*args, **kwargs):
            nonlocal copy_calls
            copy_calls += 1
            if copy_calls == 1:
                exc = OSError(errno.EBUSY, "busy")
                raise exc
            return original_copy2(*args, **kwargs)

        # Patch the reflink-aware wrapper so the test exercises the
        # retry loop regardless of whether the host filesystem
        # supports clones.
        def flaky_reflink_copy(*args, **kwargs):
            return flaky_copy2(*args, **kwargs)

        with (
            patch("apm_cli.utils.file_ops._reflink_copy_file", side_effect=flaky_reflink_copy),
            patch("apm_cli.utils.file_ops._retry_sleep"),
        ):
            result = robust_copy2(src, dst)  # noqa: F841

        assert copy_calls == 2
        assert dst.read_text() == "content"

    def test_non_transient_error_raises_immediately(self, tmp_path):
        src = tmp_path / "nonexistent.txt"
        dst = tmp_path / "dest.txt"

        with pytest.raises(FileNotFoundError):
            robust_copy2(src, dst)


# ---------------------------------------------------------------------------
# robust_replace
# ---------------------------------------------------------------------------


class TestRobustReplace:
    """Test the retry-aware atomic rename wrapper (#3386)."""

    def test_renames_directory(self, tmp_path):
        src = tmp_path / "staged"
        src.mkdir()
        (src / "f.txt").write_text("content")
        dst = tmp_path / "live"

        assert robust_replace(src, dst) == dst
        assert (dst / "f.txt").read_text() == "content"
        assert not src.exists()

    @patch("sys.platform", "win32")
    @pytest.mark.parametrize("winerror", [5, 32])
    def test_retries_windows_lock_then_renames(self, tmp_path, winerror):
        src = tmp_path / "staged"
        src.mkdir()
        dst = tmp_path / "live"
        original_replace = Path.replace
        calls = 0

        def flaky_replace(self, target):
            nonlocal calls
            calls += 1
            if calls == 1:
                exc = OSError("held by scanner")
                exc.winerror = winerror
                raise exc
            return original_replace(self, target)

        with (
            patch.object(Path, "replace", flaky_replace),
            patch("apm_cli.utils.file_ops._retry_sleep") as sleep,
        ):
            robust_replace(src, dst)

        assert calls == 2
        sleep.assert_called_once()
        assert dst.is_dir()

    def test_non_transient_error_raises_immediately(self, tmp_path):
        with (
            patch("apm_cli.utils.file_ops._retry_sleep") as sleep,
            pytest.raises(FileNotFoundError),
        ):
            robust_replace(tmp_path / "missing", tmp_path / "dest")
        sleep.assert_not_called()


# ---------------------------------------------------------------------------
# _on_readonly_retry callback
# ---------------------------------------------------------------------------


class TestOnReadonlyRetry:
    """Test the onerror callback for read-only file removal."""

    def test_makes_writable_and_retries(self, tmp_path):
        f = tmp_path / "readonly.txt"
        f.write_text("locked")
        os.chmod(str(f), stat.S_IREAD)

        # Simulate what shutil.rmtree does: call unlink via callback
        _on_readonly_retry(os.unlink, str(f), None)
        assert not f.exists()

    def test_suppresses_errors(self, tmp_path):
        """If chmod+retry fails, the callback should not raise."""
        # Pass a path that doesn't exist -- should silently fail
        _on_readonly_retry(os.unlink, str(tmp_path / "nonexistent"), None)

    def test_a_windows_lock_on_a_lookup_keeps_its_winerror(self, tmp_path):
        """The retry classifier needs ``winerror``: a held directory error is re-raised as is."""

        class SharingViolation(PermissionError):
            winerror = 32

        held = SharingViolation(errno.EACCES, "being used by another process", "held")
        with pytest.raises(SharingViolation) as raised:
            _on_readonly_retry(os.scandir, str(tmp_path), (type(held), held, None))

        assert raised.value is held


_SYMLINKS = pytest.mark.skipif(
    sys.platform == "win32", reason="symlink creation needs a privilege on Windows"
)


_POSIX_PERMISSIONS = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="POSIX directory permissions do not bind root or Windows",
)


def _modes_below(root: Path) -> dict[str, int]:
    return {
        path.relative_to(root).as_posix(): stat.S_IMODE(path.lstat().st_mode)
        for path in [root, *root.rglob("*")]
    }


def _restore_writable(root: Path) -> None:
    """Make *root* removable again, entering directories an earlier run left unreadable."""
    if not root.exists() or root.is_symlink():
        return
    if root.is_dir():
        root.chmod(stat.S_IRWXU)
        for child in root.iterdir():
            _restore_writable(child)
    else:
        root.chmod(stat.S_IRUSR | stat.S_IWUSR)


@_POSIX_PERMISSIONS
class TestReadOnlyTreeRemoval:
    """#5544: a tree copied from a read-only source is removed, or the error says why."""

    def _read_only_tree(self, root: Path) -> Path:
        skill = root / ".apm" / "skills" / "hello"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("hello\n", encoding="ascii")
        for path in sorted([root, *root.rglob("*")], reverse=True):
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o222)
        return skill

    def test_a_tree_with_read_only_directories_is_removed(self, tmp_path):
        tree = tmp_path / "pkg"
        self._read_only_tree(tree)
        try:
            robust_rmtree(tree)

            assert not tree.exists()
        finally:
            _restore_writable(tree)

    @pytest.mark.parametrize("func", [os.open, os.scandir, os.lstat], ids=lambda f: f.__name__)
    def test_an_unreadable_directory_is_removed_without_a_type_error(self, tmp_path, func):
        """The leftover an earlier run made (``d-w-------``) is entered and removed.

        The walk reports these calls with the path alone; retrying ``os.open``
        that way raised ``TypeError: open() missing required argument 'flags'``.
        """
        tree = tmp_path / "pkg"
        skill = self._read_only_tree(tree)
        for path in (skill, tree / ".apm", tree):
            path.chmod(stat.S_IWUSR)
        try:
            _on_readonly_retry(func, str(tree), None)

            assert not tree.exists()
        finally:
            _restore_writable(tree)

    def test_a_wrapped_unlink_is_still_retried_as_a_removal(self, tmp_path):
        """An audit hook or probe that wraps ``os.unlink`` keeps the removal retry."""
        tree = tmp_path / "pkg"
        skill_file = self._read_only_tree(tree) / "SKILL.md"

        def wrapped_unlink(path, *args, **kwargs):
            return os.unlink(path, *args, **kwargs)

        try:
            _on_readonly_retry(wrapped_unlink, str(skill_file), None, root=str(tree))

            assert not skill_file.exists()
        finally:
            _restore_writable(tree)

    @_SYMLINKS
    @pytest.mark.parametrize(
        ("func", "entry_name"),
        [(os.unlink, "inner/kept.txt"), (os.open, "inner"), (os.unlink, "leaf")],
        ids=["unlink", "open", "link-leaf"],
    )
    def test_the_retry_never_follows_a_link_below_the_removal_root(
        self, tmp_path, func, entry_name
    ):
        """A directory swapped for a link mid-walk: nothing outside the root changes."""
        tree = tmp_path / "pkg"
        tree.mkdir()
        outside = tmp_path / "outside"
        inner = outside / "inner"
        inner.mkdir(parents=True)
        kept = inner / "kept.txt"
        kept.write_text("kept", encoding="ascii")
        kept.chmod(stat.S_IRUSR)
        leaf = outside / "leaf"
        leaf.symlink_to(kept)
        inner.chmod(stat.S_IWUSR)  # unreadable: a descent would make it searchable
        # A writable outside directory: only the refusal keeps its link leaf.
        outside.chmod(stat.S_IRWXU if entry_name == "leaf" else stat.S_IRUSR | stat.S_IXUSR)
        (tree / "sub").symlink_to(outside, target_is_directory=True)
        entry = tree / "sub" / entry_name
        before = {path: stat.S_IMODE(path.lstat().st_mode) for path in (outside, inner)}
        try:
            with pytest.raises(OSError, match="link below the removal root"):
                _on_readonly_retry(func, str(entry), None, root=str(tree))

            assert leaf.is_symlink()
            assert {path: stat.S_IMODE(path.lstat().st_mode) for path in before} == before
            outside.chmod(stat.S_IRWXU)
            inner.chmod(stat.S_IRWXU)
            assert stat.S_IMODE(kept.lstat().st_mode) == stat.S_IRUSR
            assert kept.read_text(encoding="ascii") == "kept"
        finally:
            _restore_writable(outside)

    def test_an_entry_it_cannot_remove_raises_an_oserror_naming_it(self, tmp_path):
        outside = tmp_path / "outside"
        tree = outside / "pkg"
        self._read_only_tree(tree)
        outside.chmod(stat.S_IRUSR | stat.S_IXUSR)  # the tree's own parent is not ours to open
        try:
            with pytest.raises(PermissionError) as raised:
                robust_rmtree(tree)

            assert raised.value.filename == str(tree)
            assert "Permission denied" in str(raised.value)
            assert str(tree) in str(raised.value)
            assert not isinstance(raised.value, TypeError)
            assert tree.is_dir()
            modes = _modes_below(outside)
            assert 0o200 not in modes.values(), modes
        finally:
            _restore_writable(outside)


def _read_only_dir(path: Path) -> int:
    path.mkdir()
    (path / "keep.txt").write_text("kept", encoding="utf-8")
    path.chmod(stat.S_IREAD | stat.S_IEXEC)
    return stat.S_IMODE(path.stat().st_mode)


_FTYPES = ("file", "dir", "symlink-to-file", "symlink-to-dir", "dangling-link", "loop-link")
_PARENT_MODES = {
    "writable": None,
    "read-only": stat.S_IRUSR | stat.S_IXUSR,
    "unsearchable": stat.S_IWUSR,  # d-w------- as an earlier APM left it
}


def _outside_state(outside: Path) -> dict[str, tuple[int, bytes | None]]:
    """Mode and bytes of every entry outside the tree, never following a link."""
    state = {}
    for path in [outside, *outside.rglob("*")]:
        info = path.lstat()
        data = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
        state[path.relative_to(outside).as_posix()] = (stat.S_IMODE(info.st_mode), data)
    return state


@_POSIX_PERMISSIONS
@_SYMLINKS
class TestEveryEntryIsRemovedAsItself:
    """#5568: FTYPE x parent mode. Each entry goes as itself, a link is never followed,
    and nothing outside the tree changes."""

    @pytest.mark.parametrize("parent_mode", sorted(_PARENT_MODES))
    @pytest.mark.parametrize("ftype", _FTYPES)
    def test_entry_in_a_directory_is_removed(self, tmp_path, ftype, parent_mode):
        outside = tmp_path / "outside"
        target_dir = outside / "target-dir"
        target_dir.mkdir(parents=True)
        (target_dir / "kept.txt").write_text("kept dir\n", encoding="ascii")
        target_file = outside / "target.txt"
        target_file.write_text("kept file\n", encoding="ascii")
        target_file.chmod(stat.S_IRUSR)
        target_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)
        tree = tmp_path / "pkg"
        parent = tree / "d"
        parent.mkdir(parents=True)
        entry = parent / "entry"
        if ftype == "file":
            entry.write_text("entry\n", encoding="ascii")
        elif ftype == "dir":
            entry.mkdir()
            (entry / "inner.txt").write_text("inner\n", encoding="ascii")
        elif ftype == "symlink-to-file":
            entry.symlink_to(target_file)
        elif ftype == "symlink-to-dir":
            entry.symlink_to(target_dir, target_is_directory=True)
        elif ftype == "dangling-link":
            entry.symlink_to(outside / "missing")
        else:
            entry.symlink_to(entry)  # a link to itself: resolving it loops
        mode = _PARENT_MODES[parent_mode]
        if mode is not None:
            for path in sorted(parent.rglob("*"), reverse=True):
                if not path.is_symlink():
                    path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o222)
            parent.chmod(mode)
        before = _outside_state(outside)
        followed = (os.stat(target_file), os.stat(target_dir))
        try:
            robust_rmtree(tree)

            assert not os.path.lexists(tree)
            assert _outside_state(outside) == before
            for path, info in zip((target_file, target_dir), followed, strict=True):
                after = os.stat(path)  # follow_symlinks=True: the targets themselves
                assert (stat.S_IMODE(after.st_mode), after.st_mtime_ns) == (
                    stat.S_IMODE(info.st_mode),
                    info.st_mtime_ns,
                )
        finally:
            _restore_writable(tree)
            _restore_writable(outside)


@_POSIX_PERMISSIONS
@_SYMLINKS
@pytest.mark.parametrize("func", [os.unlink, os.path.islink], ids=lambda f: f.__name__)
def test_the_retry_removes_a_link_entry_inside_a_read_only_parent(tmp_path, func):
    """#5568 owner cell: the parent inside the root is made writable, the link goes as itself."""
    target = tmp_path / "target.txt"
    target.write_text("kept\n", encoding="ascii")
    target.chmod(stat.S_IRUSR)
    tree = tmp_path / "pkg"
    parent = tree / "d"
    parent.mkdir(parents=True)
    link = parent / "link"
    link.symlink_to(target)
    parent.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        _on_readonly_retry(func, str(link), None, root=str(tree))

        assert not os.path.lexists(link)
        assert stat.S_IMODE(target.stat().st_mode) == stat.S_IRUSR
        assert target.read_text(encoding="ascii") == "kept\n"
    finally:
        _restore_writable(tree)
        target.chmod(stat.S_IRUSR | stat.S_IWUSR)


@_POSIX_PERMISSIONS
@_SYMLINKS
def test_recovery_never_reaches_through_a_root_replaced_mid_walk(tmp_path, monkeypatch):
    """#5568: the root swapped for a link on the first denial: nothing outside changes."""
    tree = tmp_path / "pkg"
    outside = tmp_path / "outside"
    for base in (tree, outside):
        (base / "d").mkdir(parents=True)
        (base / "d" / "file.txt").write_text(base.name, encoding="ascii")
        (base / "d").chmod(stat.S_IRUSR | stat.S_IXUSR)
    moved = tmp_path / "pkg-original"
    real_unlink = os.unlink
    swapped = []

    def unlink_then_swap_root(path, *args, **kwargs):
        try:
            return real_unlink(path, *args, **kwargs)
        except PermissionError:
            if not swapped:
                swapped.append(path)
                os.rename(tree, moved)
                tree.symlink_to(outside, target_is_directory=True)
            raise

    before = _outside_state(outside)
    monkeypatch.setattr(os, "unlink", unlink_then_swap_root)
    try:
        with pytest.raises(OSError, match="replaced removal root"):
            robust_rmtree(tree)
        monkeypatch.undo()

        assert swapped, "the walk never hit the read-only directory"
        assert _outside_state(outside) == before
    finally:
        monkeypatch.undo()
        _restore_writable(moved)
        _restore_writable(outside)


class TestRmtreeNeverFollowsALink:
    """Clearing read-only bits never reaches through a link to its target."""

    @_SYMLINKS
    def test_a_link_root_is_removed_and_its_target_keeps_mode_and_contents(self, tmp_path):
        target = tmp_path / "target"
        mode = _read_only_dir(target)
        link = tmp_path / "link"
        link.symlink_to(target, target_is_directory=True)
        try:
            robust_rmtree(link)

            assert not link.is_symlink() and not link.exists()
            assert stat.S_IMODE(target.stat().st_mode) == mode
            assert (target / "keep.txt").read_text(encoding="utf-8") == "kept"
        finally:
            target.chmod(stat.S_IRWXU)

    @_SYMLINKS
    @pytest.mark.parametrize("suffix", [os.sep, f"{os.sep}.{os.sep}", f"{os.sep}.{os.sep}."])
    def test_a_link_root_named_with_a_trailing_separator_is_removed_itself(self, tmp_path, suffix):
        target = tmp_path / "target"
        mode = _read_only_dir(target)
        link = tmp_path / "link"
        link.symlink_to(target, target_is_directory=True)
        try:
            robust_rmtree(str(link) + suffix)

            assert not link.is_symlink() and not link.exists()
            assert stat.S_IMODE(target.stat().st_mode) == mode
            assert (target / "keep.txt").read_text(encoding="utf-8") == "kept"
        finally:
            target.chmod(stat.S_IRWXU)

    @_SYMLINKS
    def test_a_link_whose_removal_failed_is_removed_not_made_writable(self, tmp_path):
        target = tmp_path / "target.txt"
        target.write_text("kept", encoding="utf-8")
        target.chmod(stat.S_IREAD)
        read_only = stat.S_IMODE(target.stat().st_mode)
        link = tmp_path / "link.txt"
        link.symlink_to(target)
        try:
            _on_readonly_retry(os.unlink, str(link), None)

            assert not link.is_symlink()
            assert stat.S_IMODE(target.stat().st_mode) == read_only
            assert target.read_text(encoding="utf-8") == "kept"
        finally:
            target.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_a_nested_read_only_file_is_still_removed(self, tmp_path):
        tree = tmp_path / "tree"
        (tree / "objects" / "pack").mkdir(parents=True)
        pack = tree / "objects" / "pack" / "pack-1.pack"
        pack.write_bytes(b"pack")
        pack.chmod(stat.S_IREAD)

        robust_rmtree(tree)

        assert not tree.exists()

    def test_windows_without_no_follow_chmod_still_removes_a_read_only_pack(
        self, tmp_path, monkeypatch
    ):
        pack = tmp_path / "pack-1.pack"
        pack.write_bytes(b"pack")
        pack.chmod(stat.S_IREAD)
        chmod = os.chmod

        def no_follow_unavailable(path, mode, *, follow_symlinks=True):
            if not follow_symlinks:
                raise NotImplementedError("chmod: follow_symlinks unavailable on this platform")
            chmod(path, mode)

        monkeypatch.setattr(os, "chmod", no_follow_unavailable)
        monkeypatch.setattr(os, "name", "nt")
        _on_readonly_retry(os.unlink, str(pack), None)
        monkeypatch.undo()

        assert not pack.exists()

    def test_without_no_follow_chmod_elsewhere_the_mode_is_left_alone(self, tmp_path, monkeypatch):
        pack = tmp_path / "pack-1.pack"
        pack.write_bytes(b"pack")
        pack.chmod(stat.S_IREAD)
        read_only = stat.S_IMODE(pack.stat().st_mode)

        def no_follow_unavailable(path, mode, *, follow_symlinks=True):
            raise NotImplementedError("chmod: follow_symlinks unavailable on this platform")

        monkeypatch.setattr(os, "chmod", no_follow_unavailable)
        monkeypatch.setattr(os, "name", "posix")
        with pytest.raises(OSError, match="link"):
            _on_readonly_retry(os.unlink, str(pack), None)
        monkeypatch.undo()

        assert pack.exists()
        assert stat.S_IMODE(pack.stat().st_mode) == read_only
        pack.chmod(stat.S_IRUSR | stat.S_IWUSR)

    @pytest.mark.skipif(sys.platform != "win32", reason="directory junctions are Windows-only")
    def test_a_junction_inside_a_read_only_tree_leaves_its_target_alone(self, tmp_path):
        """#5085: removing a tree never reaches through a junction to clear read-only bits."""
        import _winapi

        outside = tmp_path / "outside"
        outside.mkdir()
        kept = outside / "kept.txt"
        kept.write_text("kept", encoding="utf-8")
        kept.chmod(stat.S_IREAD)
        tree = tmp_path / "tree"
        (tree / "objects" / "pack").mkdir(parents=True)
        pack = tree / "objects" / "pack" / "pack-1.pack"
        pack.write_bytes(b"pack")
        pack.chmod(stat.S_IREAD)
        _winapi.CreateJunction(str(outside), str(tree / "objects" / "linked"))
        modes = {path.name: stat.S_IMODE(path.stat().st_mode) for path in (outside, kept)}
        try:
            robust_rmtree(tree)

            assert not tree.exists()
            assert kept.read_text(encoding="utf-8") == "kept"
            assert {path.name: stat.S_IMODE(path.stat().st_mode) for path in (outside, kept)} == (
                modes
            )
        finally:
            kept.chmod(stat.S_IREAD | stat.S_IWRITE)


# ---------------------------------------------------------------------------
# Integration: _rmtree in github_downloader uses robust_rmtree
# ---------------------------------------------------------------------------


class TestRmtreeIntegration:
    """Verify that github_downloader._rmtree delegates to robust_rmtree."""

    def test_rmtree_delegates_to_robust_rmtree(self, tmp_path):
        from apm_cli.deps.github_downloader import _rmtree

        d = tmp_path / "test_dir"
        d.mkdir()
        (d / "file.txt").write_text("hello")

        _rmtree(d)
        assert not d.exists()

    def test_rmtree_handles_readonly(self, tmp_path):
        from apm_cli.deps.github_downloader import _rmtree

        d = tmp_path / "ro_dir"
        d.mkdir()
        f = d / "readonly.txt"
        f.write_text("locked")
        os.chmod(str(f), stat.S_IREAD)

        _rmtree(d)
        assert not d.exists()

    def test_rmtree_silent_on_failure(self, tmp_path):
        """_rmtree should not raise (ignore_errors=True)."""
        from apm_cli.deps.github_downloader import _rmtree

        with patch("shutil.rmtree", side_effect=PermissionError("denied")):
            # Should not raise
            _rmtree(str(tmp_path / "nonexistent-apm-test-dir"))


# ---------------------------------------------------------------------------
# Reflink integration in robust_copy2 / robust_copytree
# ---------------------------------------------------------------------------


class TestReflinkIntegration:
    """robust_copy2 / robust_copytree must transparently use reflinks.

    The contract: when the underlying filesystem supports clones,
    callers see no behavioural change beyond reduced wall time.
    When clones are unsupported the copy still completes via
    shutil.copy2.
    """

    def test_robust_copy2_attempts_clone_first(self, tmp_path):
        """robust_copy2 routes through the reflink fast-path."""
        from apm_cli.utils.file_ops import _reflink_copy_file, robust_copy2

        src = tmp_path / "src.bin"
        dst = tmp_path / "dst.bin"
        src.write_bytes(b"hello")
        with patch(
            "apm_cli.utils.file_ops._reflink_copy_file",
            wraps=_reflink_copy_file,
        ) as wrapped:
            robust_copy2(src, dst)
            wrapped.assert_called_once()
        assert dst.read_bytes() == b"hello"

    def test_robust_copy2_falls_back_when_clone_fails(self, tmp_path):
        """When clone_file returns False, shutil.copy2 still completes the copy."""
        from apm_cli.utils.file_ops import robust_copy2

        src = tmp_path / "src.bin"
        dst = tmp_path / "dst.bin"
        src.write_bytes(b"payload")
        with patch("apm_cli.utils.reflink.clone_file", return_value=False):
            robust_copy2(src, dst)
        assert dst.read_bytes() == b"payload"

    def test_robust_copytree_uses_reflink_per_file(self, tmp_path):
        """robust_copytree's copy_function is the reflink-aware wrapper."""
        from apm_cli.utils.file_ops import robust_copytree

        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_bytes(b"alpha")
        (src / "b.txt").write_bytes(b"beta")
        dst = tmp_path / "dst"
        with patch(
            "apm_cli.utils.file_ops._reflink_copy_file",
            wraps=__import__(
                "apm_cli.utils.file_ops", fromlist=["_reflink_copy_file"]
            )._reflink_copy_file,
        ) as wrapped:
            robust_copytree(src, dst)
            assert wrapped.call_count == 2
        assert (dst / "a.txt").read_bytes() == b"alpha"
        assert (dst / "b.txt").read_bytes() == b"beta"

    def test_robust_copytree_completes_even_when_clones_unsupported(self, tmp_path):
        """Clone failures must not break the copy."""
        from apm_cli.utils.file_ops import robust_copytree

        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_bytes(b"x")
        (src / "sub").mkdir()
        (src / "sub" / "b.txt").write_bytes(b"y")
        dst = tmp_path / "dst"
        with patch("apm_cli.utils.reflink.clone_file", return_value=False):
            robust_copytree(src, dst)
        assert (dst / "a.txt").read_bytes() == b"x"
        assert (dst / "sub" / "b.txt").read_bytes() == b"y"

    def test_apm_no_reflink_env_skips_clones(self, tmp_path, monkeypatch):
        """APM_NO_REFLINK forces the fallback path end-to-end."""
        from apm_cli.utils import reflink as reflink_mod
        from apm_cli.utils.file_ops import robust_copytree

        reflink_mod._reset_capability_cache()
        monkeypatch.setenv("APM_NO_REFLINK", "1")
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_bytes(b"x")
        with (
            patch.object(reflink_mod, "_clone_macos") as mac,
            patch.object(reflink_mod, "_clone_linux") as lin,
        ):
            robust_copytree(src, tmp_path / "dst")
            mac.assert_not_called()
            lin.assert_not_called()
        assert (tmp_path / "dst" / "a.txt").read_bytes() == b"x"


class TestRetryOnSharingViolation:
    """Bounded retry for a removal blocked by another process's handle (#5441)."""

    @staticmethod
    def _remover(error: OSError, failures: int):
        calls = {"n": 0}

        def remove() -> str:
            calls["n"] += 1
            if calls["n"] <= failures:
                raise error
            return "removed"

        return remove, calls

    @staticmethod
    def _sharing_violation() -> OSError:
        exc = OSError(13, "in use", "f")
        exc.winerror = 32
        return exc

    @staticmethod
    def _access_denied() -> OSError:
        exc = OSError(13, "denied", "f")
        exc.winerror = 5
        return exc

    def test_retries_on_windows_until_released(self):
        remove, calls = self._remover(self._sharing_violation(), failures=2)
        with (
            patch("sys.platform", "win32"),
            patch("time.sleep"),
        ):
            assert retry_on_sharing_violation(remove, "unlink") == "removed"
        assert calls["n"] == 3

    def test_still_held_after_the_budget_raises_the_original_error(self):
        remove, calls = self._remover(self._sharing_violation(), failures=99)
        with (
            patch("sys.platform", "win32"),
            patch("time.sleep"),
            pytest.raises(OSError, match="in use"),
        ):
            retry_on_sharing_violation(remove, "unlink")
        assert calls["n"] == 1 + 5

    def test_other_errors_raise_immediately(self):
        remove, calls = self._remover(self._access_denied(), failures=1)
        with (
            patch("sys.platform", "win32"),
            patch("time.sleep"),
            pytest.raises(OSError, match="denied"),
        ):
            retry_on_sharing_violation(remove, "unlink")
        assert calls["n"] == 1

    def test_non_windows_does_not_retry(self):
        remove, calls = self._remover(self._sharing_violation(), failures=1)
        with (
            patch("sys.platform", "linux"),
            patch("time.sleep"),
            pytest.raises(OSError, match="in use"),
        ):
            retry_on_sharing_violation(remove, "unlink")
        assert calls["n"] == 1
