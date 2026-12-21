"""Tests for SHA-256 content integrity hashing."""

import os
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import (
    _EMPTY_HASH,
    compute_file_hash,
    compute_package_hash,
    same_package_digest,
    verify_package_hash,
)

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# compute_package_hash
# ---------------------------------------------------------------------------


class TestComputePackageHash:
    def test_basic_hash(self, tmp_path):
        """Computes deterministic hash for a package directory."""
        (tmp_path / "file.txt").write_text("hello")
        result = compute_package_hash(tmp_path)
        assert result.startswith("sha256:")
        assert len(result) == len("sha256:") + 64  # SHA-256 hex digest is 64 chars

    def test_deterministic_across_calls(self, tmp_path):
        """Same content produces same hash."""
        (tmp_path / "a.txt").write_text("content")
        assert compute_package_hash(tmp_path) == compute_package_hash(tmp_path)

    def test_different_content_different_hash(self, tmp_path):
        """Different file content produces different hash."""
        (tmp_path / "a.txt").write_text("version1")
        hash1 = compute_package_hash(tmp_path)
        (tmp_path / "a.txt").write_text("version2")
        hash2 = compute_package_hash(tmp_path)
        assert hash1 != hash2

    def test_file_order_independent(self, tmp_path):
        """Hash is the same regardless of filesystem ordering."""
        # Create files in two different orders, hash should be the same
        d1 = tmp_path / "dir1"
        d1.mkdir()
        (d1 / "b.txt").write_text("B")
        (d1 / "a.txt").write_text("A")

        d2 = tmp_path / "dir2"
        d2.mkdir()
        (d2 / "a.txt").write_text("A")
        (d2 / "b.txt").write_text("B")

        assert compute_package_hash(d1) == compute_package_hash(d2)

    def test_skips_git_directory(self, tmp_path):
        """The .git directory is excluded from hashing."""
        (tmp_path / "code.py").write_text("print('hi')")
        hash_before = compute_package_hash(tmp_path)

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/main")
        hash_after = compute_package_hash(tmp_path)

        assert hash_before == hash_after

    def test_skips_pycache(self, tmp_path):
        """__pycache__ directories are excluded from hashing."""
        (tmp_path / "module.py").write_text("x = 1")
        hash_before = compute_package_hash(tmp_path)

        cache_dir = tmp_path / "__pycache__"
        cache_dir.mkdir()
        (cache_dir / "module.cpython-312.pyc").write_bytes(b"\x00\x01\x02")
        hash_after = compute_package_hash(tmp_path)

        assert hash_before == hash_after

    def test_skips_apm_pin_marker(self, tmp_path):
        """``.apm-pin`` cache-pin marker is excluded from hashing.

        Regression test for the v0.12.2 release-blocking bug: the
        ``.apm-pin`` marker (introduced in PR #1137 for drift-replay
        cache verification) is written to the package root AFTER the
        install-time hash is recorded in the lockfile. Including it in
        :func:`compute_package_hash` made every subsequent ``apm
        install`` of the same package observe a hash mismatch against
        the lockfile, falsely tripping the supply-chain content-hash
        check in ``FreshDependencySource.acquire`` and
        ``safe_rmtree``-ing the package directory.

        Exclusion is scoped to the package root: a nested
        ``subdir/.apm-pin`` (which the install pipeline never writes)
        MUST still be hashed so a malicious package cannot smuggle
        bytes past the integrity check by burying them under that
        name.
        """
        (tmp_path / "apm.yml").write_text("name: x\n")
        hash_before = compute_package_hash(tmp_path)

        (tmp_path / ".apm-pin").write_text('{"schema_version": 1, "resolved_commit": "deadbeef"}')
        hash_after = compute_package_hash(tmp_path)

        assert hash_before == hash_after

        # A nested .apm-pin (never written by the install pipeline) is
        # NOT excluded -- defense against using the marker name as a
        # blind spot in the integrity hash.
        nested = tmp_path / "subdir"
        nested.mkdir()
        (nested / ".apm-pin").write_text("smuggled bytes")
        hash_with_nested = compute_package_hash(tmp_path)

        assert hash_with_nested != hash_after

    def test_empty_directory(self, tmp_path):
        """Empty directory returns a well-known hash."""
        empty = tmp_path / "empty"
        empty.mkdir()
        result = compute_package_hash(empty)
        assert result.startswith("sha256:")
        # Empty hash is the SHA-256 of an empty bytestring
        import hashlib

        expected = "sha256:" + hashlib.sha256(b"").hexdigest()
        assert result == expected

    def test_nonexistent_directory(self, tmp_path):
        """Non-existent path returns the empty hash."""
        import hashlib

        expected = "sha256:" + hashlib.sha256(b"").hexdigest()
        assert compute_package_hash(tmp_path / "nope") == expected

    def test_binary_files_handled(self, tmp_path):
        """Binary files are hashed correctly."""
        (tmp_path / "data.bin").write_bytes(bytes(range(256)))
        result = compute_package_hash(tmp_path)
        assert result.startswith("sha256:")
        # Verify it doesn't raise and produces a valid digest
        assert len(result) == len("sha256:") + 64

    def test_symlinks_skipped(self, tmp_path):
        """Symlinks are not followed during hashing."""
        (tmp_path / "real.txt").write_text("real")
        hash_before = compute_package_hash(tmp_path)

        # Create a symlink
        link = tmp_path / "link.txt"
        try:
            link.symlink_to(tmp_path / "real.txt")
        except OSError:
            pytest.skip("Cannot create symlinks on this platform")
        hash_after = compute_package_hash(tmp_path)
        assert hash_before == hash_after

    def test_hash_format(self, tmp_path):
        """Hash starts with 'sha256:' prefix."""
        (tmp_path / "f.txt").write_text("x")
        result = compute_package_hash(tmp_path)
        assert result.startswith("sha256:")
        hex_part = result[len("sha256:") :]
        # Validate it's a valid hex string
        int(hex_part, 16)

    def test_nested_directories(self, tmp_path):
        """Nested directory structure is hashed correctly."""
        sub = tmp_path / "sub" / "deep"
        sub.mkdir(parents=True)
        (sub / "nested.txt").write_text("deep content")
        (tmp_path / "top.txt").write_text("top content")
        result = compute_package_hash(tmp_path)
        assert result.startswith("sha256:")

    def test_path_uses_posix_format(self, tmp_path):
        """File paths use POSIX separators for cross-platform determinism."""
        sub = tmp_path / "dir"
        sub.mkdir()
        (sub / "file.txt").write_text("content")
        # Hash should be the same on any platform (POSIX paths used internally)
        hash1 = compute_package_hash(tmp_path)
        hash2 = compute_package_hash(tmp_path)
        assert hash1 == hash2


# ---------------------------------------------------------------------------
# verify_package_hash
# ---------------------------------------------------------------------------


class TestVerifyPackageHash:
    def test_matching_hash(self, tmp_path):
        """Verification passes when content matches."""
        (tmp_path / "a.txt").write_text("hello")
        expected = compute_package_hash(tmp_path)
        assert verify_package_hash(tmp_path, expected, framed=True) is True

    def test_mismatched_hash(self, tmp_path):
        """Verification fails when content changed."""
        (tmp_path / "a.txt").write_text("original")
        expected = compute_package_hash(tmp_path)
        (tmp_path / "a.txt").write_text("tampered")
        assert verify_package_hash(tmp_path, expected, framed=True) is False

    def test_missing_file_fails(self, tmp_path):
        """Verification fails when file is deleted."""
        (tmp_path / "a.txt").write_text("data")
        (tmp_path / "b.txt").write_text("more")
        expected = compute_package_hash(tmp_path)
        (tmp_path / "b.txt").unlink()
        assert verify_package_hash(tmp_path, expected, framed=True) is False

    def test_added_file_fails(self, tmp_path):
        """Verification fails when an extra file is added."""
        (tmp_path / "a.txt").write_text("data")
        expected = compute_package_hash(tmp_path)
        (tmp_path / "extra.txt").write_text("injected")
        assert verify_package_hash(tmp_path, expected, framed=True) is False

    @pytest.mark.parametrize("encode", [lambda d: d, lambda d: d.removeprefix("sha256:")])
    def test_bare_and_enveloped_rows_verify_alike(self, tmp_path, encode):
        """req-lk-016: a bare hex row and a sha256: envelope describe the same bytes."""
        (tmp_path / "a.txt").write_text("data")
        recorded = encode(compute_package_hash(tmp_path))
        assert verify_package_hash(tmp_path, recorded, framed=True) is True
        (tmp_path / "a.txt").write_text("changed")
        assert verify_package_hash(tmp_path, recorded, framed=True) is False


class TestLockedContentVerdict:
    """The shared install/audit verdict accepts both lockfile digest encodings."""

    @pytest.mark.parametrize("bare", [False, True])
    @pytest.mark.parametrize("fresh", [False, True])
    def test_intact_copy_matches_bare_or_enveloped_row(self, tmp_path, bare, fresh):
        from types import SimpleNamespace

        from apm_cli.install.source_helpers import locked_content_mismatch

        (tmp_path / "a.txt").write_text("data")
        digest = compute_package_hash(tmp_path)
        row = SimpleNamespace(
            content_hash=digest.removeprefix("sha256:") if bare else digest,
            content_hash_framed=True,
            carried_licenses=(),
        )
        fresh_hash = digest if fresh else None

        assert not locked_content_mismatch(
            "o/pkg", row, tmp_path, lockfile=None, fresh_hash=fresh_hash
        )
        (tmp_path / "a.txt").write_text("changed")
        changed = compute_package_hash(tmp_path) if fresh else None
        assert locked_content_mismatch("o/pkg", row, tmp_path, lockfile=None, fresh_hash=changed)

    def test_same_package_digest_requires_both_values(self):
        assert same_package_digest("sha256:" + "a" * 64, "A" * 64)
        assert not same_package_digest("", "")
        assert not same_package_digest("sha256:" + "a" * 64, "sha256:" + "b" * 64)


# ---------------------------------------------------------------------------
# compute_file_hash (per-deployed-file provenance)
# ---------------------------------------------------------------------------


class TestComputeFileHash:
    def test_prefix_and_length(self, tmp_path):
        """Returns the canonical ``sha256:<64-hex>`` form."""
        f = tmp_path / "a.md"
        f.write_bytes(b"# Title\n\nbody\n")
        result = compute_file_hash(f)
        assert result.startswith("sha256:")
        assert len(result) == len("sha256:") + 64

    def test_text_crlf_and_lf_hash_equal(self, tmp_path):
        """CRLF and LF variants of the same TEXT hash identically (apm#1952).

        The per-deployed-file hash is computed over the CRLF -> LF
        normalized content so a file git materializes as ``\\r\\n`` on
        Windows and ``\\n`` on POSIX produces one platform-invariant
        hash. This is what makes ``apm install`` (record) and
        ``apm audit`` (verify) symmetric across operating systems.
        """
        lf = tmp_path / "lf.md"
        lf.write_bytes(b"# H\n\ntext\n")
        crlf = tmp_path / "crlf.md"
        crlf.write_bytes(b"# H\r\n\r\ntext\r\n")
        assert compute_file_hash(lf) == compute_file_hash(crlf)

    def test_bare_cr_still_distinct_from_lf(self, tmp_path):
        """A lone CR is NOT normalized -- the smuggling vector stays caught.

        Only ``\\r\\n`` collapses to ``\\n``; a bare ``\\r`` (which a
        terminal or parser may treat as a carriage-return overwrite) is
        preserved, so it still changes the hash.
        """
        lf = tmp_path / "lf.md"
        lf.write_bytes(b"safe\ntext\n")
        bare_cr = tmp_path / "cr.md"
        bare_cr.write_bytes(b"safe\rtext\n")
        assert compute_file_hash(bare_cr) != compute_file_hash(lf)

    def test_binary_hashed_raw(self, tmp_path):
        """Binary content (NUL byte / non-UTF-8) is hashed raw, not normalized."""
        a = tmp_path / "a.bin"
        a.write_bytes(b"\x00\r\n\xff\xfe")
        h1 = compute_file_hash(a)
        a.write_bytes(b"\x00\n\xff\xfe")
        assert compute_file_hash(a) != h1

    def test_real_content_change_differs(self, tmp_path):
        """A genuine content edit changes the hash."""
        a = tmp_path / "a.md"
        a.write_bytes(b"# H\n\noriginal\n")
        h1 = compute_file_hash(a)
        a.write_bytes(b"# H\n\nedited\n")
        assert compute_file_hash(a) != h1

    def test_missing_file_returns_empty_hash(self, tmp_path):
        """A path that does not exist yields the empty-content hash."""
        assert compute_file_hash(tmp_path / "nope.md") == _EMPTY_HASH

    def test_symlink_returns_empty_hash(self, tmp_path):
        """A symlink is never followed; it yields the empty-content hash."""
        target = tmp_path / "real.txt"
        target.write_text("hello")
        link = tmp_path / "link.txt"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("Cannot create symlinks on this platform")
        assert compute_file_hash(target) != _EMPTY_HASH
        assert compute_file_hash(link) == _EMPTY_HASH


# ---------------------------------------------------------------------------
# Lockfile integration
# ---------------------------------------------------------------------------


class TestLockfileContentHash:
    def test_content_hash_serialized(self):
        """content_hash appears in lockfile YAML output."""
        from apm_cli.deps.lockfile import LockedDependency

        dep = LockedDependency(
            repo_url="owner/repo",
            content_hash="sha256:abc123",
        )
        d = dep.to_dict()
        assert d["content_hash"] == "sha256:abc123"

    def test_content_hash_deserialized(self):
        """content_hash is read back from lockfile."""
        from apm_cli.deps.lockfile import LockedDependency

        dep = LockedDependency.from_dict(
            {
                "repo_url": "owner/repo",
                "content_hash": "sha256:abc123",
            }
        )
        assert dep.content_hash == "sha256:abc123"

    def test_missing_content_hash_backward_compat(self):
        """Old lockfiles without content_hash parse fine (None)."""
        from apm_cli.deps.lockfile import LockedDependency

        dep = LockedDependency.from_dict(
            {
                "repo_url": "owner/repo",
            }
        )
        assert dep.content_hash is None

    def test_content_hash_none_not_emitted(self):
        """content_hash=None is not written to YAML."""
        from apm_cli.deps.lockfile import LockedDependency

        dep = LockedDependency(
            repo_url="owner/repo",
            content_hash=None,
        )
        d = dep.to_dict()
        assert "content_hash" not in d

    def test_content_hash_roundtrip_yaml(self, tmp_path):
        """content_hash survives a full write/read YAML cycle."""
        from apm_cli.deps.lockfile import LockedDependency, LockFile

        lockfile = LockFile(apm_version="test")
        dep = LockedDependency(
            repo_url="owner/repo",
            resolved_commit="abc123",
            content_hash="sha256:deadbeef",
        )
        lockfile.add_dependency(dep)
        path = tmp_path / "apm.lock.yaml"
        lockfile.save(path)

        loaded = LockFile.read(path)
        assert loaded is not None
        loaded_dep = loaded.get_dependency("owner/repo")
        assert loaded_dep is not None
        assert loaded_dep.content_hash == "sha256:deadbeef"


# ---------------------------------------------------------------------------
# Lockfile content-hash streams (#4000): framed in version 4, legacy in 1-3
# ---------------------------------------------------------------------------


def _layout(root, files):
    for name, payload in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    return root


class TestFramedPackageStream:
    def test_layouts_equal_under_legacy_stream_differ_when_framed(self, tmp_path):
        """Two distinct layouts share one legacy stream but not one framed stream."""
        first = _layout(tmp_path / "first", {"alpha": b"beta"})
        second = _layout(tmp_path / "second", {"alph": b"abeta"})

        assert compute_package_hash(first, framed=False) == compute_package_hash(
            second, framed=False
        )
        assert compute_package_hash(first) != compute_package_hash(second)

    def test_framed_stream_matches_its_published_definition(self, tmp_path):
        """Path, NUL, raw file digest per file in byte-wise path order (req-lk-016)."""
        import hashlib

        root = _layout(tmp_path / "pkg", {"b.txt": b"two", "a/x.md": b"one"})
        stream = b"".join(
            name.encode("utf-8") + b"\0" + hashlib.sha256(payload).digest()
            for name, payload in sorted({"a/x.md": b"one", "b.txt": b"two"}.items())
        )

        assert compute_package_hash(root) == "sha256:" + hashlib.sha256(stream).hexdigest()

    def test_legacy_stream_matches_its_published_definition(self, tmp_path):
        """Versions 1-3: path bytes then raw file bytes, byte-wise path order."""
        import hashlib

        files = {"b.txt": b"two", "a/x.md": b"one"}
        root = _layout(tmp_path / "pkg", files)
        stream = b"".join(name.encode("utf-8") + payload for name, payload in sorted(files.items()))

        assert compute_package_hash(root, framed=False) == (
            "sha256:" + hashlib.sha256(stream).hexdigest()
        )
        assert compute_package_hash(root, framed=False) == (
            "sha256:c370bb235f4995cc991b8dd40c85e5f7272f8854e780ecce64a4406729543e5b"
        )

    def test_one_read_yields_both_streams(self, tmp_path):
        from apm_cli.utils.content_hash import compute_package_digests

        root = _layout(tmp_path / "pkg", {"a.txt": b"one", "LICENSE": b"carried"})
        digests = compute_package_digests(root, exclude={"LICENSE"})

        assert digests.legacy == compute_package_hash(root, exclude={"LICENSE"}, framed=False)
        assert digests.framed == compute_package_hash(root, exclude={"LICENSE"})
        assert digests.legacy != digests.framed

    def test_verify_uses_only_the_named_stream(self, tmp_path):
        root = _layout(tmp_path / "pkg", {"a.txt": b"one"})
        legacy = compute_package_hash(root, framed=False)

        assert verify_package_hash(root, legacy, framed=False) is True
        assert verify_package_hash(root, legacy, framed=True) is False


@pytest.mark.parametrize("framed", [True, False], ids=["framed", "legacy"])
def test_whole_tree_verification_matches_the_package_hash(tmp_path: Path, framed: bool) -> None:
    """The one-walk replay verifier (#6338) accepts exactly the digest the owner records."""
    from apm_cli.utils.content_hash import compute_package_hash, verify_package_hash

    (tmp_path / "skills" / "x").mkdir(parents=True)
    (tmp_path / "apm.yml").write_bytes(b"name: p\r\n")
    (tmp_path / "skills" / "x" / "SKILL.md").write_bytes(b"# x\n")
    (tmp_path / "skills" / ".apm-pin").write_bytes(b"nested pins are payload\n")
    (tmp_path / ".apm-pin").write_bytes(b"root pin is not\n")
    (tmp_path / "LICENSE.upstream").write_bytes(b"carried copy\n")
    exclude = {"LICENSE.upstream"}
    expected = compute_package_hash(tmp_path, exclude=exclude, framed=framed)

    assert verify_package_hash(tmp_path, expected, exclude=exclude, framed=framed, whole_tree=True)
    assert not verify_package_hash(tmp_path, expected, framed=framed, whole_tree=True)
    (tmp_path / ".apm-pin").write_bytes(b"a new root pin\n")
    assert verify_package_hash(tmp_path, expected, exclude=exclude, framed=framed, whole_tree=True)
    (tmp_path / "skills" / ".apm-pin").write_bytes(b"nested pins are payloaD\n")
    assert not verify_package_hash(
        tmp_path, expected, exclude=exclude, framed=framed, whole_tree=True
    )


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_directory_swapped_for_a_link_during_the_reads_fails_whole_tree_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listed directory replaced by a link to an identical tree is not the tree verified."""
    import shutil

    from apm_cli.utils.content_hash import compute_package_hash, verify_package_hash

    (tmp_path / "pkg" / "skills").mkdir(parents=True)
    (tmp_path / "pkg" / "apm.yml").write_bytes(b"name: p\n")
    (tmp_path / "pkg" / "skills" / "SKILL.md").write_bytes(b"# s\n")
    expected = compute_package_hash(tmp_path / "pkg", framed=True)
    shutil.copytree(tmp_path / "pkg" / "skills", tmp_path / "decoy")
    (tmp_path / "decoy" / "unverified.md").write_bytes(b"# extra\n")
    real_open = os.open

    def swapping_open(path: object, *args: object, **kwargs: object) -> int:
        skills = tmp_path / "pkg" / "skills"
        if str(path).endswith("apm.yml") and not skills.is_symlink():
            skills.rename(tmp_path / "moved")
            skills.symlink_to(tmp_path / "decoy", target_is_directory=True)
        return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", swapping_open)

    verified = verify_package_hash(tmp_path / "pkg", expected, framed=True, whole_tree=True)

    monkeypatch.undo()
    assert (tmp_path / "pkg" / "skills").is_symlink()
    assert verified is False


def _add_link(package: Path) -> None:
    (package / "skills" / "late.md").symlink_to(package / "apm.yml")


def _add_excluded_dir(package: Path) -> None:
    (package / "skills" / "__pycache__").mkdir()
    (package / "skills" / "__pycache__" / "late.md").write_bytes(b"# late\n")


def _replace_read_file_with_link(package: Path) -> None:
    copy = package.parent / "apm.yml.copy"
    copy.write_bytes((package / "apm.yml").read_bytes())
    (package / "apm.yml").unlink()
    (package / "apm.yml").symlink_to(copy)


def _replace_read_file_with_a_copy(package: Path) -> None:
    copy = package.parent / "apm.yml.new"
    copy.write_bytes((package / "apm.yml").read_bytes())
    os.replace(copy, package / "apm.yml")  # a new inode under the same name


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
@pytest.mark.parametrize(
    "change",
    [_add_link, _add_excluded_dir, _replace_read_file_with_link, _replace_read_file_with_a_copy],
    ids=["added link", "added excluded dir", "read file now a link", "read file replaced"],
)
def test_an_entry_added_or_replaced_during_the_reads_fails_whole_tree_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change
) -> None:
    """Every listing is re-taken after the reads; any added or replaced entry fails (#6338)."""
    from apm_cli.utils.content_hash import compute_package_hash, verify_package_hash

    package = tmp_path / "pkg"
    (package / "skills").mkdir(parents=True)
    (package / "apm.yml").write_bytes(b"name: p\n")
    (package / "skills" / "SKILL.md").write_bytes(b"# s\n")
    expected = compute_package_hash(package, framed=True)
    real_open = os.open
    changed: list[bool] = []

    def changing_open(path: object, *args: object, **kwargs: object) -> int:
        if str(path).endswith("SKILL.md") and not changed:  # apm.yml was read already
            change(package)
            changed.append(True)
        return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", changing_open)

    verified = verify_package_hash(package, expected, framed=True, whole_tree=True)

    monkeypatch.undo()
    assert changed == [True]
    assert verified is False


def test_a_windows_listing_still_finds_the_materialized_manifest_copy() -> None:
    """#7186: on Windows the plugin listing holds WindowsPath values, which never equal a
    PurePosixPath; the materialized manifest copy is found by its POSIX spelling."""
    from pathlib import PureWindowsPath

    from apm_cli.utils.content_hash import _materialized_copy_listed

    listed = [PureWindowsPath("plugin.json"), PureWindowsPath(".claude-plugin", "plugin.json")]

    assert _materialized_copy_listed(listed)
    assert not _materialized_copy_listed(listed[:1])
