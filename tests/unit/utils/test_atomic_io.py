"""Unit tests for apm_cli.utils.atomic_io.atomic_write_text.

Covers:
- Basic write: file created with correct content
- Overwrites existing file atomically
- new_file_mode applied via fchmod when file is new
- existing file mode preserved when replacing its contents
- new_file_mode=None never calls fchmod
- Write failure: tmp file is cleaned up and exception propagates
- Write failure + unlink failure: original exception still propagates
- Unicode content round-trips correctly
- Temp file uses correct prefix and parent directory
"""

from __future__ import annotations

import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.utils.atomic_io import atomic_write_text, write_text_lf

# Entire module: this is the canonical owner of platform-independent
# atomic/LF-safe text writes (microsoft/apm#2233 CRLF-drift class).
# Selected by the PR-time Windows Compatibility Gate via
# `pytest -m windows_compat`; also runs on every other OS.
pytestmark = [pytest.mark.component, pytest.mark.windows_compat]


class TestAtomicWriteText:
    """Tests for atomic_write_text()."""

    # ------------------------------------------------------------------
    # Happy-path writes
    # ------------------------------------------------------------------

    def test_creates_file_with_correct_content(self, tmp_path: Path) -> None:
        """A new file is created and contains the expected content."""
        target = tmp_path / "output.txt"
        atomic_write_text(target, "hello world\n")
        assert target.read_text(encoding="utf-8") == "hello world\n"

    def test_overwrites_existing_file(self, tmp_path: Path) -> None:
        """An already-existing file is replaced atomically."""
        target = tmp_path / "existing.txt"
        target.write_text("old content", encoding="utf-8")
        atomic_write_text(target, "new content")
        assert target.read_text(encoding="utf-8") == "new content"

    def test_create_only_publishes_complete_lf_bytes(self, tmp_path: Path) -> None:
        """Exclusive publication retains the canonical encoding and temp cleanup."""
        target = tmp_path / "new.txt"
        atomic_write_text(target, "one\r\ntwo\r\n", create_only=True, new_file_mode=0o600)
        assert target.read_bytes() == b"one\ntwo\n"
        assert list(tmp_path.glob("apm-atomic-*")) == []

    @pytest.mark.parametrize("kind", ["file", "symlink", "directory"])
    def test_create_only_preserves_a_destination_appearing_during_staging(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
    ) -> None:
        """Use a real exclusive publication failure, not a mocked collision result."""
        from apm_cli.utils import atomic_io

        target = tmp_path / "raced.txt"
        unrelated = tmp_path / "apm-atomic-unrelated"
        unrelated.write_bytes(b"not this call's staging file\n")
        referent = tmp_path / "referent.txt"
        referent.write_bytes(b"foreign referent\n")
        link = atomic_io.os.link

        def competing_write(source: str, destination: Path) -> None:
            if kind == "file":
                destination.write_bytes(b"foreign bytes\n")
            elif kind == "symlink":
                destination.symlink_to(referent)
            else:
                destination.mkdir()
                (destination / "member").write_bytes(b"foreign member\n")
            link(source, destination)

        monkeypatch.setattr(atomic_io.os, "link", competing_write)
        with pytest.raises(FileExistsError):
            atomic_write_text(target, "replacement\n", create_only=True)
        if kind == "file":
            assert target.read_bytes() == b"foreign bytes\n"
        elif kind == "symlink":
            assert target.is_symlink()
            assert referent.read_bytes() == b"foreign referent\n"
        else:
            assert (target / "member").read_bytes() == b"foreign member\n"
        assert unrelated.read_bytes() == b"not this call's staging file\n"
        assert list(tmp_path.glob("apm-atomic-*")) == [unrelated]

    @pytest.mark.parametrize("error", [OSError("unsupported links"), PermissionError("denied")])
    def test_create_only_failure_never_falls_back_to_replacement(
        self, tmp_path: Path, error: OSError
    ) -> None:
        """Unsupported hard links and permission failures remain explicit."""
        target = tmp_path / "control.txt"
        with (
            patch("os.link", side_effect=error),
            patch(
                "apm_cli.utils.atomic_io._replace_atomic_file",
                side_effect=AssertionError("create-only must not replace"),
            ),
            pytest.raises(type(error), match=str(error)),
        ):
            atomic_write_text(target, "control\n", create_only=True)
        assert not target.exists()
        assert list(tmp_path.glob("apm-atomic-*")) == []

    def test_unicode_content_round_trips(self, tmp_path: Path) -> None:
        """Non-ASCII / emoji content is preserved through UTF-8 encoding."""
        target = tmp_path / "unicode.txt"
        content = "café ☕ 日本語\n"
        atomic_write_text(target, content)
        assert target.read_text(encoding="utf-8") == content

    # ------------------------------------------------------------------
    # Temp file properties
    # ------------------------------------------------------------------

    def test_tmp_file_is_in_path_parent(self, tmp_path: Path) -> None:
        """mkstemp is called with dir=path.parent."""
        target = tmp_path / "out.txt"
        created_tmp_names: list[str] = []

        original_mkstemp = tempfile.mkstemp

        def capturing_mkstemp(
            prefix: str = "",
            suffix: str = "",
            dir: str | None = None,
        ) -> tuple[int, str]:
            fd, name = original_mkstemp(prefix=prefix, suffix=suffix, dir=dir)
            created_tmp_names.append(name)
            return fd, name

        with patch("tempfile.mkstemp", side_effect=capturing_mkstemp):
            atomic_write_text(target, "data")

        assert len(created_tmp_names) == 1
        assert Path(created_tmp_names[0]).parent == tmp_path
        assert not Path(created_tmp_names[0]).exists()
        assert target.read_text() == "data"

    def test_tmp_file_uses_apm_atomic_prefix(self, tmp_path: Path) -> None:
        """mkstemp is called with prefix='apm-atomic-'."""
        target = tmp_path / "out.txt"
        captured_kwargs: list[dict] = []

        # Save the original before patching to avoid recursion
        import tempfile as _tempfile

        _orig_mkstemp = _tempfile.mkstemp

        def mock_mkstemp(**kwargs):  # type: ignore[override]
            captured_kwargs.append(dict(kwargs))
            return _orig_mkstemp(**kwargs)

        with patch("tempfile.mkstemp", side_effect=mock_mkstemp):
            atomic_write_text(target, "data")

        assert captured_kwargs[0]["prefix"] == "apm-atomic-"
        assert target.read_text() == "data"

    @pytest.mark.parametrize(
        ("parameter", "value"),
        [
            ("temp_prefix", "../escape-"),
            ("temp_prefix", "..\\escape-"),
            ("temp_prefix", "C:escape-"),
            ("temp_prefix", "invalid\x00prefix"),
            ("temp_suffix", "/../../escape"),
            ("temp_suffix", "\\..\\..\\escape"),
            ("temp_suffix", "invalid\x00suffix"),
        ],
    )
    def test_tmp_name_fragments_cannot_escape_parent(
        self,
        tmp_path: Path,
        parameter: str,
        value: str,
    ) -> None:
        """Caller-provided temp naming cannot redirect creation outside the parent."""
        target = tmp_path / "out.txt"

        with (
            patch("tempfile.mkstemp") as mock_mkstemp,
            pytest.raises(ValueError, match="portable filename fragment"),
        ):
            atomic_write_text(target, "data", **{parameter: value})

        mock_mkstemp.assert_not_called()

    # ------------------------------------------------------------------
    # fchmod / new_file_mode
    # ------------------------------------------------------------------

    def test_fchmod_called_for_new_file_with_mode(self, tmp_path: Path) -> None:
        """fchmod is called when new_file_mode is set and file is new."""
        target = tmp_path / "new_file.txt"
        assert not target.exists()

        with patch("os.fchmod", create=True) as mock_fchmod:
            with patch("apm_cli.utils.atomic_io.hasattr", return_value=True):
                atomic_write_text(target, "data", new_file_mode=0o600)

        mock_fchmod.assert_called_once()
        _fd, mode = mock_fchmod.call_args[0]
        assert mode == 0o600

    def test_fchmod_preserves_mode_when_file_exists(self, tmp_path: Path) -> None:
        """The replacement receives the existing file's mode."""
        target = tmp_path / "existing.txt"
        target.write_text("existing", encoding="utf-8")
        target.chmod(0o640)
        expected_mode = stat.S_IMODE(target.stat().st_mode)

        with patch("os.fchmod", create=True) as mock_fchmod:
            atomic_write_text(target, "data", new_file_mode=0o600)

        mock_fchmod.assert_called_once()
        _fd, mode = mock_fchmod.call_args[0]
        assert mode == expected_mode

    def test_fchmod_not_called_when_mode_is_none(self, tmp_path: Path) -> None:
        """A new file without a requested mode does not call fchmod."""
        target = tmp_path / "out.txt"

        with patch("os.fchmod", create=True) as mock_fchmod:
            atomic_write_text(target, "data", new_file_mode=None)

        mock_fchmod.assert_not_called()
        assert target.read_text() == "data"

    # ------------------------------------------------------------------
    # Error paths
    # ------------------------------------------------------------------

    def test_tmp_file_cleaned_up_on_write_failure(self, tmp_path: Path) -> None:
        """When fdopen/write raises, the tmp file is deleted."""
        target = tmp_path / "fail.txt"
        tmp_names: list[str] = []

        original_mkstemp = tempfile.mkstemp

        def capturing_mkstemp(**kwargs):
            fd, name = original_mkstemp(**kwargs)
            tmp_names.append(name)
            return fd, name

        with patch("tempfile.mkstemp", side_effect=capturing_mkstemp):
            with patch(
                "os.fdopen",
                side_effect=OSError("disk full"),
            ):
                with pytest.raises(OSError, match="disk full"):
                    atomic_write_text(target, "data")

        # Tmp file must not remain after failure
        if tmp_names:
            assert not Path(tmp_names[0]).exists()

    def test_exception_propagates_even_when_unlink_fails(self, tmp_path: Path) -> None:
        """If cleanup unlink fails, the original write exception still propagates."""
        target = tmp_path / "fail_unlink.txt"

        with patch("os.fdopen", side_effect=RuntimeError("boom")):
            with patch("os.unlink", side_effect=OSError("locked")):
                with pytest.raises(RuntimeError, match="boom"):
                    atomic_write_text(target, "data")

    def test_target_not_written_when_exception_occurs(self, tmp_path: Path) -> None:
        """If write fails, the target path must not be created."""
        target = tmp_path / "ghost.txt"

        with patch("os.fdopen", side_effect=OSError("nope")):
            with pytest.raises(OSError):
                atomic_write_text(target, "data")

        assert not target.exists()

    def test_lock_replace_fault_is_narrow_and_preserves_original(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The installed-binary seam fails only lock replacement on every OS."""
        lock_path = tmp_path / "apm.lock.yaml"
        lock_path.write_text("original\n", encoding="ascii")
        other_path = tmp_path / "other.yaml"
        monkeypatch.setenv("APM_TEST_FAIL_LOCK_REPLACE", "1")

        with pytest.raises(OSError, match="lockfile replace blocked by test"):
            atomic_write_text(lock_path, "replacement\n")
        atomic_write_text(other_path, "allowed\n")

        assert lock_path.read_text(encoding="ascii") == "original\n"
        assert other_path.read_text(encoding="ascii") == "allowed\n"
        assert list(tmp_path.glob("apm-atomic-*")) == []

    # ------------------------------------------------------------------
    # Deterministic LF line endings (cross-platform hash stability)
    # ------------------------------------------------------------------

    def test_crlf_normalized_to_lf(self, tmp_path: Path) -> None:
        """CRLF input is written as LF so on-disk bytes are OS-independent."""
        target = tmp_path / "crlf.txt"
        atomic_write_text(target, "a\r\nb\r\nc")
        assert target.read_bytes() == b"a\nb\nc"

    def test_lf_input_unchanged(self, tmp_path: Path) -> None:
        """LF input round-trips without gaining a carriage return."""
        target = tmp_path / "lf.txt"
        atomic_write_text(target, "a\nb\n")
        assert target.read_bytes() == b"a\nb\n"

    def test_bare_cr_input_unchanged(self, tmp_path: Path) -> None:
        """Bare CR round-trips; only CRLF pairs are normalized."""
        target = tmp_path / "bare-cr.txt"
        atomic_write_text(target, "a\rb\n")
        assert target.read_bytes() == b"a\rb\n"


class TestWriteTextLf:
    """Tests for write_text_lf() (non-atomic, LF-normalizing writer)."""

    def test_creates_file_with_lf(self, tmp_path: Path) -> None:
        """Content is written and CRLF is normalized to LF."""
        target = tmp_path / "out.md"
        write_text_lf(target, "a\r\nb\r\n")
        assert target.read_bytes() == b"a\nb\n"

    def test_lf_input_unchanged(self, tmp_path: Path) -> None:
        """LF-only input is left byte-for-byte intact."""
        target = tmp_path / "out.md"
        write_text_lf(target, "# H\n\ntext\n")
        assert target.read_bytes() == b"# H\n\ntext\n"

    def test_bare_cr_input_unchanged(self, tmp_path: Path) -> None:
        """Bare CR is not normalized so drift-normalizer semantics match."""
        target = tmp_path / "bare-cr.md"
        write_text_lf(target, "a\rb\n")
        assert target.read_bytes() == b"a\rb\n"

    def test_unicode_round_trips(self, tmp_path: Path) -> None:
        """Non-ASCII content survives the UTF-8 + LF write."""
        target = tmp_path / "u.md"
        write_text_lf(target, "café ☕ 日本語\r\n")
        assert target.read_text(encoding="utf-8") == "café ☕ 日本語\n"


@pytest.mark.parametrize("writer", ["copy2", "copyfile"])
def test_seam_copies_never_expose_a_partial_destination(tmp_path: Path, writer: str) -> None:
    """#4691: a reader sees the old bytes until a rename, then the new ones, mode kept."""
    import os

    from apm_cli.integration import write_seam

    source = tmp_path / "new.sh"
    source.write_bytes(b"#!/bin/sh\necho new\n")
    destination = tmp_path / "deployed.sh"
    destination.write_bytes(b"#!/bin/sh\necho old\n")
    if hasattr(os, "fchmod"):
        os.chmod(source, 0o700)
        os.chmod(destination, 0o700)
    old_inode = destination.stat().st_ino
    seen: list[bytes] = []
    real_replace = os.replace

    def observing_replace(src: str, dst: object) -> None:
        seen.append(destination.read_bytes())
        real_replace(src, dst)

    with patch("os.replace", side_effect=observing_replace):
        getattr(write_seam, writer)(source, destination)

    assert seen == [b"#!/bin/sh\necho old\n"]
    assert destination.read_bytes() == b"#!/bin/sh\necho new\n"
    assert destination.stat().st_ino != old_inode or os.name == "nt"
    if hasattr(os, "fchmod"):
        assert stat.S_IMODE(destination.stat().st_mode) & 0o100
    assert sorted(p.name for p in tmp_path.iterdir()) == ["deployed.sh", "new.sh"]


def test_a_failed_atomic_copy_leaves_the_destination_and_no_temp(tmp_path: Path) -> None:
    from apm_cli.utils.atomic_io import atomic_copy

    destination = tmp_path / "deployed.sh"
    destination.write_bytes(b"old\n")

    with pytest.raises(OSError):
        atomic_copy(tmp_path / "missing", destination)

    assert destination.read_bytes() == b"old\n"
    assert [p.name for p in tmp_path.iterdir()] == ["deployed.sh"]


def test_a_failed_replacement_removes_a_read_only_staging_file(tmp_path: Path) -> None:
    """#4691: staging made read-only by the source mode is still cleaned up."""
    import os

    from apm_cli.utils.atomic_io import atomic_copy

    source = tmp_path / "source.md"
    source.write_bytes(b"new\n")
    os.chmod(source, stat.S_IREAD)
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    destination = deploy / "deployed.md"
    destination.write_bytes(b"old\n")

    with patch("os.replace", side_effect=PermissionError("replace refused")):
        with pytest.raises(PermissionError, match="replace refused"):
            atomic_copy(source, destination)

    assert destination.read_bytes() == b"old\n"
    assert [p.name for p in deploy.iterdir()] == ["deployed.md"]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_an_interrupted_publish_check_leaves_no_staged_file(tmp_path, interrupt) -> None:
    """A cancellation inside before_publish propagates and removes the staged file."""
    path = tmp_path / "config.json"
    path.write_text("old\n", encoding="utf-8")

    def cancel() -> bool:
        raise interrupt

    with pytest.raises(interrupt):
        atomic_write_text(path, "new\n", before_publish=cancel)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json"]
    assert path.read_text(encoding="utf-8") == "old\n"


# -- publish_target: the -g user-link decision (P-LAW-links.scope_policy, #5578) ----------


@pytest.fixture
def linked_world(tmp_path):
    """A harness root with a dotfiles-linked config, and a HOME link outside every root."""
    import os

    root = tmp_path / ".cursor"
    root.mkdir()
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    real = dotfiles / "mcp.json"
    real.write_text("{}\n", encoding="utf-8")
    inside = root / "mcp.json"
    os.symlink(real, inside)
    outside = tmp_path / ".bashrc-like"
    os.symlink(real, outside)
    return root, real, inside, outside


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_publish_target_follows_only_links_under_a_user_root(linked_world) -> None:
    import os

    from apm_cli.utils.atomic_io import publish_target
    from apm_cli.utils.path_security import following_user_links

    root, real, inside, outside = linked_world
    # Outside -g nothing is followed: callers keep their own refusal.
    assert publish_target(inside) == inside
    with following_user_links([root]):
        assert publish_target(inside) == Path(os.path.realpath(real))
        with pytest.raises(OSError, match=r"Refusing to replace the link .*bashrc-like -> "):
            publish_target(outside)
        atomic_write_text(inside, '{"a": 1}\n')
    assert inside.is_symlink() and real.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert outside.is_symlink()


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("kind", ["dangling", "directory", "fifo"])
def test_publish_target_refuses_a_root_link_to_a_non_regular_file(tmp_path, kind) -> None:
    import os

    from apm_cli.utils.path_security import following_user_links

    root = tmp_path / ".claude"
    root.mkdir()
    target = tmp_path / "elsewhere"
    if kind == "directory":
        target.mkdir()
    elif kind == "fifo":
        os.mkfifo(target)
    link = root / "settings.json"
    os.symlink(target, link)
    with following_user_links([root]), pytest.raises(OSError, match="Refusing to replace"):
        atomic_write_text(link, "{}\n")
    assert link.is_symlink() and os.readlink(link) == str(target)


def test_a_save_between_the_rename_and_the_check_is_never_credited_to_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (atomic_io.py:338): a same-size save that lands right after the rename,
    with its mtime set back, keeps device, inode, mtime and size; only the bytes this
    write put there prove the file is still its own, so `written` is never called."""
    import os

    target = tmp_path / "apm.yml"
    target.write_text("name: old\n", encoding="utf-8")
    real_replace = os.replace

    def replace_then_the_user_saves(source, destination, *args, **kwargs):
        real_replace(source, destination, *args, **kwargs)
        before = os.stat(destination)
        with open(destination, "r+b") as handle:  # same inode, same size
            handle.write(b"N")
        os.utime(destination, ns=(before.st_atime_ns, before.st_mtime_ns))

    monkeypatch.setattr(os, "replace", replace_then_the_user_saves)
    credited: list[os.stat_result] = []

    atomic_write_text(target, "name: new\n", written=credited.append)

    assert target.read_bytes() == b"Name: new\n"
    assert credited == []


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX FIFO")
def test_a_fifo_swapped_in_after_the_rename_is_never_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6649 review (atomic_io.py:355; red at 81580c26: it read the FIFO): a FIFO or
    device swapped in for the published file right after the rename is rejected on its
    descriptor's status before any byte is read, so a stream can never fill memory while
    the lifecycle lock is held, and the write is not credited."""
    import os
    import stat as stat_mod

    target = tmp_path / "apm.yml"
    real_replace, real_read = os.replace, os.read
    swapped: list[bool] = []
    reads: list[int] = []

    def replace_then_a_fifo(source, destination, *args, **kwargs):
        real_replace(source, destination, *args, **kwargs)
        os.unlink(destination)
        os.mkfifo(destination)
        swapped.append(True)

    def counting_read(fd, n):
        if swapped:
            reads.append(n)
        return real_read(fd, n)

    monkeypatch.setattr(os, "replace", replace_then_a_fifo)
    monkeypatch.setattr(os, "read", counting_read)
    credited: list[os.stat_result] = []

    atomic_write_text(target, "name: new\n", written=credited.append)

    assert stat_mod.S_ISFIFO(os.lstat(target).st_mode)
    assert reads == [], "the swapped-in FIFO was read"
    assert credited == []


def test_a_write_left_alone_is_credited_to_the_write(tmp_path: Path) -> None:
    """#6649 review (atomic_io.py:338) control: the file this write published, untouched,
    is reported with its identity."""
    import os

    target = tmp_path / "apm.yml"
    credited: list[os.stat_result] = []

    atomic_write_text(target, "name: new\n", written=credited.append)

    assert len(credited) == 1
    assert credited[0].st_ino == os.stat(target).st_ino


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows leg")
def test_windows_follows_no_user_link_and_writes_as_before(tmp_path: Path) -> None:
    """#5578 platform gate: Windows enters no link roots, so no write binds a link site."""
    from apm_cli.utils.path_security import (
        following_user_links,
        publish_sites_supported,
        user_link_policy_active,
    )

    target = tmp_path / "settings.json"
    with following_user_links([tmp_path]):
        assert not user_link_policy_active()
        assert not publish_sites_supported()
        atomic_write_text(target, '{"a": 1}\n')
    assert target.read_text(encoding="utf-8") == '{"a": 1}\n'


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink")
def test_a_rewrite_through_a_symlinked_apm_yml_drops_its_cached_parse(tmp_path: Path) -> None:
    """#6826 FZzzz: dump_yaml_roundtrip writes a linked apm.yml through its referent,
    whose name is not apm.yml; the next read reparses, never the stale cached parse."""
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.utils.yaml_io import dump_yaml_roundtrip

    referent = tmp_path / "team-manifest.yml"
    referent.write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    manifest = tmp_path / "apm.yml"
    manifest.symlink_to(referent)
    assert APMPackage.from_apm_yml(manifest).version == "1.0.0"

    dump_yaml_roundtrip({"name": "demo", "version": "2.0.0"}, manifest)

    assert manifest.is_symlink()
    assert APMPackage.from_apm_yml(manifest).version == "2.0.0"


def _cached_v1(manifest: Path):
    from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache

    clear_apm_yml_cache()
    manifest.write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    assert APMPackage.from_apm_yml(manifest).version == "1.0.0"
    return APMPackage


# The rewrite APM makes; the next read in the same process must see it.
_V2 = "name: demo\nversion: 2.0.10\n"


def test_an_apm_yml_write_through_a_symlinked_folder_drops_the_cached_parse(
    tmp_path: Path,
) -> None:
    """#6826 FcJIG, FdpRT: APM writes a manifest under the name apm.yml; written through
    a linked folder, the write is matched by the file's identity, never left stale."""
    real = tmp_path / "real"
    real.mkdir()
    manifest = real / "apm.yml"
    package = _cached_v1(manifest)
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")

    write_text_lf(linked / "apm.yml", _V2)

    assert manifest.read_text(encoding="utf-8") == _V2
    assert package.from_apm_yml(manifest).version == "2.0.10"


def test_only_a_manifest_named_write_pays_the_identity_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 Smoke 4: with a parse cached, a write that is not a manifest name takes no
    identity stat; a write of apm.yml takes one on every Python (QL ruling C), and its
    lstats are only the realpath walk its invalidation key already paid."""
    import os

    manifest = tmp_path / "apm.yml"
    _cached_v1(manifest)
    real_stat, real_lstat = os.stat, os.lstat
    stats: list[str] = []
    lstats: list[str] = []

    def counting(path, *args, **kwargs):
        stats.append(os.fspath(path))
        return real_stat(path, *args, **kwargs)

    def counting_lstat(path, *args, **kwargs):
        lstats.append(os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", counting_lstat)
    os.path.realpath(manifest)
    walk, lstats[:] = list(lstats), []
    monkeypatch.setattr(os, "stat", counting)
    write_text_lf(tmp_path / "SKILL.md", "skill\n")
    assert (tmp_path / "SKILL.md").read_text(encoding="utf-8") == "skill\n"
    assert stats == []
    write_text_lf(manifest, _V2)
    assert [Path(p).name for p in stats] == ["apm.yml"]
    assert lstats == walk
    assert manifest.read_text(encoding="utf-8") == _V2


@pytest.mark.parametrize(
    "shape", ["plain", "symlinked-file", "symlinked-parent", "missing-leaf", "dot-dot"]
)
def test_the_invalidation_key_is_the_cache_key(tmp_path: Path, shape: str) -> None:
    """#6826: invalidation canonicalizes with os.path.realpath (no loop-check stat), the
    cache stores and looks up through resolve_path; one manifest path, one key."""
    import os

    from apm_cli.models.apm_package import _manifest_key
    from apm_cli.utils.realpath import resolve_path

    real = tmp_path / "real"
    real.mkdir()
    (real / "apm.yml").write_text(_V2, encoding="utf-8")
    path = {
        "plain": real / "apm.yml",
        "symlinked-file": tmp_path / "link.yml",
        "symlinked-parent": tmp_path / "linked" / "apm.yml",
        "missing-leaf": real / "gone" / "apm.yml",
        "dot-dot": real / "gone" / ".." / "apm.yml",
    }[shape]
    try:
        if shape == "symlinked-file":
            os.symlink(real / "apm.yml", path)
        elif shape == "symlinked-parent":
            os.symlink(real, tmp_path / "linked", target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available here")

    assert _manifest_key(path) == resolve_path(path)
    assert (real / "apm.yml").read_text(encoding="utf-8") == _V2


def test_a_manifest_read_under_another_name_is_still_matched_by_identity(
    tmp_path: Path,
) -> None:
    """#6826 guard for ruling C: a manifest read through a name other than apm.yml makes
    that name a manifest name, so a write of the same file under it is still matched."""
    import os

    shared = tmp_path / "shared"
    shared.mkdir()
    manifest = shared / "team.yml"
    package = _cached_v1(manifest)
    other = tmp_path / "other"
    other.mkdir()
    os.link(manifest, other / "team.yml")

    write_text_lf(other / "team.yml", _V2)

    assert manifest.read_text(encoding="utf-8") == _V2
    assert package.from_apm_yml(manifest).version == "2.0.10"


@pytest.mark.parametrize(
    "spelling",
    [
        "hard-link-same-basename",
        pytest.param(
            "casing",
            marks=pytest.mark.skipif(
                sys.platform != "win32", reason="a case-insensitive name is a Windows case"
            ),
        ),
    ],
)
def test_a_write_under_another_name_for_the_same_file_drops_the_cached_parse(
    tmp_path: Path, spelling: str
) -> None:
    """#6826 FcJIG, FdpRT: another name for the same file (a hard link, even one named
    apm.yml in another folder; on Windows, another casing) is matched by the written
    file's identity, not by the name the write used."""
    import os

    manifest = tmp_path / "apm.yml"
    package = _cached_v1(manifest)
    if spelling == "casing":
        other = tmp_path / "APM.YML"
    else:
        folder = tmp_path / "elsewhere"
        folder.mkdir()
        other = folder / "apm.yml"
        os.link(manifest, other)

    write_text_lf(other, _V2)

    assert manifest.read_text(encoding="utf-8") == _V2
    assert package.from_apm_yml(manifest).version == "2.0.10"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink; Windows follows no user link")
def test_a_g_write_through_a_differently_named_link_drops_the_cached_parse(tmp_path: Path) -> None:
    """#6826 Copilot (atomic_io:763, round 2): a -g write through a user link publishes at
    its bound site. The parse cache was then told the link's name and the new inode, so
    a link whose referent has another name kept the old parse. It is told the referent."""
    from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache
    from apm_cli.utils.path_security import following_user_links

    clear_apm_yml_cache()
    referent = tmp_path / "team-manifest.yml"
    referent.write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    link = tmp_path / "shared.yml"
    link.symlink_to(referent)
    assert APMPackage.from_apm_yml(referent).version == "1.0.0"

    with following_user_links([tmp_path]):
        atomic_write_text(link, "name: demo\nversion: 2.0.0\n")

    assert link.is_symlink()
    assert APMPackage.from_apm_yml(referent).version == "2.0.0"
