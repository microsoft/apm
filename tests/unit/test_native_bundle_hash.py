"""Opt-in native fingerprints preserve the historical package hash contract."""

import hashlib
import os
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_native_bundle_hash, compute_package_hash
from apm_cli.utils.path_security import PathTraversalError

pytestmark = pytest.mark.component


def test_native_hash_includes_publisher_cache_assets_without_changing_legacy(
    tmp_path: Path,
) -> None:
    """Publisher cache-named files belong to native payload, not legacy hashes."""
    (tmp_path / "file.txt").write_bytes(b"raw\r\npublisher bytes")
    legacy = "sha256:" + hashlib.sha256(b"file.txtraw\r\npublisher bytes").hexdigest()
    before = compute_native_bundle_hash(tmp_path)
    asset = tmp_path / "resources/__pycache__/asset.bin"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"\x00first")
    added = compute_native_bundle_hash(tmp_path)
    assert added != before
    asset.write_bytes(b"\x00second")
    assert compute_native_bundle_hash(tmp_path) != added
    assert compute_package_hash(tmp_path, framed=False) == legacy


@pytest.mark.skipif(os.name == "nt", reason="Git owner executable-bit observation requires POSIX")
def test_native_hash_observes_only_git_executable_mode(tmp_path: Path) -> None:
    """Only the Git executable bit, not unrelated permission bits, is identity."""
    payload = tmp_path / "inert.bin"
    payload.write_bytes(b"not executable code")
    payload.chmod(0o644)
    before = compute_native_bundle_hash(tmp_path)
    legacy = compute_package_hash(tmp_path, framed=False)
    payload.chmod(0o755)
    executable = compute_native_bundle_hash(tmp_path)
    assert executable != before
    payload.chmod(0o744)
    assert compute_native_bundle_hash(tmp_path) == executable
    assert compute_package_hash(tmp_path, framed=False) == legacy


def test_native_hash_excludes_transport_but_not_nested_pin(tmp_path: Path) -> None:
    """Only Git transport and the root APM marker are excluded."""
    (tmp_path / "payload").write_bytes(b"publisher")
    before = compute_native_bundle_hash(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text("transport metadata\n")
    (tmp_path / ".apm-pin").write_text("APM transport marker\n")
    assert compute_native_bundle_hash(tmp_path) == before
    nested = tmp_path / "resources/.apm-pin"
    nested.parent.mkdir()
    nested.write_bytes(b"publisher-owned nested file")
    assert compute_native_bundle_hash(tmp_path) != before


@pytest.mark.skipif(
    os.name == "nt", reason="Native Windows symlink capability is separately qualified"
)
@pytest.mark.parametrize("position", ["root", "payload", "dangling"])
def test_native_hash_refuses_publisher_symlinks(tmp_path: Path, position: str) -> None:
    """A native fingerprint cannot attest a publisher link as regular payload."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "payload").write_bytes(b"publisher")
    if position == "root":
        link = tmp_path / "linked-root"
        link.symlink_to(source, target_is_directory=True)
        hashed = link
    else:
        (source / "linked-payload").symlink_to(
            source / ("payload" if position == "payload" else "missing")
        )
        hashed = source
    with pytest.raises(PathTraversalError, match="refuses symlink"):
        compute_native_bundle_hash(hashed)


@pytest.mark.skipif(os.name == "nt", reason="Git owner executable-bit observation requires POSIX")
def test_native_pins_keep_their_values_through_the_shared_framing(tmp_path: Path) -> None:
    """Hash framing hardening must not move existing native plugin pins (#4000)."""
    from apm_cli.utils.content_hash import compute_native_plugin_hash, compute_native_plugin_pin

    (tmp_path / "run.sh").write_bytes(b"#!/bin/sh\necho ok\n")
    (tmp_path / "run.sh").chmod(0o755)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"alpha\r\n")
    (tmp_path / "docs" / "a.md").chmod(0o644)
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin" / "plugin.json").write_bytes(b'{"name":"p"}\n')

    with_mode = "sha256:500baca30a4b08c81d71b912c325ed68a54c51855b157bdca0be271da7de7892"
    assert compute_native_bundle_hash(tmp_path) == with_mode
    assert compute_native_plugin_hash(tmp_path) == with_mode
    assert compute_native_plugin_pin(tmp_path) == (
        "sha256:84e6044326b475f5c05cc423b9dc0a907ee287ce45cda28be9bcb24ea145a192"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links; Windows refuses by lstat")
def test_a_member_directory_swapped_for_a_link_after_listing_is_never_read(
    tmp_path: Path,
) -> None:
    """The digest reads members only under the root: a linked ancestor raises (#6342)."""
    from apm_cli.utils.content_hash import _hash_native_files, _root_identity, native_plugin_files

    root, outside = tmp_path / "plugin", tmp_path / "outside"
    (root / "skills" / "review").mkdir(parents=True)
    (root / "skills" / "review" / "SKILL.md").write_bytes(b"inside")
    (outside / "review").mkdir(parents=True)
    (outside / "review" / "SKILL.md").write_bytes(b"outside")
    identity = _root_identity(root)
    files = native_plugin_files(root)
    assert files == [Path("skills/review/SKILL.md")]
    (root / "skills" / "review" / "SKILL.md").unlink()
    (root / "skills" / "review").rmdir()
    (root / "skills").rmdir()
    (root / "skills").symlink_to(outside, target_is_directory=True)

    with pytest.raises(OSError):
        _hash_native_files(root, files, identity=identity)


def _plugin_tree(root: Path, body: bytes) -> None:
    (root / "skills" / "review").mkdir(parents=True)
    (root / "skills" / "review" / "SKILL.md").write_bytes(body)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links; Windows refuses by lstat")
def test_a_kept_digest_never_answers_for_a_directory_linked_back_after_listing(
    tmp_path: Path,
) -> None:
    """One walk serves a root's hash and pin (#6342 perf); a member directory moved out and
    linked back after listing still reruns the anchored walk, which refuses it."""
    from apm_cli.utils.content_hash import (
        _listed_native_hash,
        compute_native_plugin_hash,
        compute_native_plugin_pin,
        native_plugin_files,
    )

    root = tmp_path / "plugin"
    _plugin_tree(root, b"inside")
    assert compute_native_plugin_hash(root) != compute_native_plugin_pin(root)

    def list_then_link_back(path: Path) -> list[Path]:
        files = native_plugin_files(path)
        (path / "skills").rename(tmp_path / "moved")
        (path / "skills").symlink_to(tmp_path / "moved", target_is_directory=True)
        return files

    with pytest.raises(OSError):
        _listed_native_hash(root, list_then_link_back, include_mode=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links; Windows refuses by lstat")
def test_a_linked_plugin_root_is_refused_and_never_read(tmp_path: Path) -> None:
    """The root itself must not be a link: its target is outside the listed boundary (#6342)."""
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    _plugin_tree(tmp_path / "outside", b"outside")
    root = tmp_path / "plugin"
    root.symlink_to(tmp_path / "outside", target_is_directory=True)

    with pytest.raises((OSError, PathTraversalError)):
        compute_native_plugin_hash(root)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links; Windows refuses by lstat")
def test_a_root_swapped_for_a_link_after_listing_is_never_read(tmp_path: Path) -> None:
    """The root opens with O_NOFOLLOW and must be the directory that was listed."""
    from apm_cli.utils.content_hash import _hash_native_files, _root_identity, native_plugin_files

    root = tmp_path / "plugin"
    _plugin_tree(root, b"inside")
    _plugin_tree(tmp_path / "outside", b"outside")
    identity = _root_identity(root)
    files = native_plugin_files(root)
    root.rename(tmp_path / "moved")
    root.symlink_to(tmp_path / "outside", target_is_directory=True)

    with pytest.raises(OSError):
        _hash_native_files(root, files, identity=identity)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links; Windows refuses by lstat")
def test_an_ancestor_swapped_for_a_link_after_listing_is_never_read(tmp_path: Path) -> None:
    """A directory above the root swapped after listing opens another root: fail closed."""
    from apm_cli.utils.content_hash import _hash_native_files, _root_identity, native_plugin_files

    root = tmp_path / "parent" / "plugin"
    _plugin_tree(root, b"inside")
    _plugin_tree(tmp_path / "outside" / "plugin", b"outside")
    identity = _root_identity(root)
    files = native_plugin_files(root)
    (tmp_path / "parent").rename(tmp_path / "moved")
    (tmp_path / "parent").symlink_to(tmp_path / "outside", target_is_directory=True)

    with pytest.raises(OSError):
        _hash_native_files(root, files, identity=identity)


def test_a_real_plugin_root_still_hashes(tmp_path: Path) -> None:
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    root = tmp_path / "plugin"
    _plugin_tree(root, b"inside")

    first = compute_native_plugin_hash(root)
    assert first.startswith("sha256:") and compute_native_plugin_hash(root) == first
    assert (root / "skills" / "review" / "SKILL.md").read_bytes() == b"inside"


@pytest.mark.parametrize("over", ["entries", "depth"])
def test_a_bounded_listing_stops_past_its_entry_or_depth_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: str
) -> None:
    """apm list's walk budget bounds the digest's own listing, not only its reads (#6342)."""
    import errno

    from apm_cli.utils.content_hash import bounded_native_reads, compute_native_plugin_hash

    if over == "entries":
        for index in range(5):
            (tmp_path / f"{index}.txt").write_text("x", encoding="utf-8")
    else:
        deep = tmp_path / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "f.txt").write_text("x", encoding="utf-8")
    ample = compute_native_plugin_hash(tmp_path)
    opened: list[str] = []
    real_open = os.open

    def recording_open(path, *args, **kwargs):
        opened.append(os.fsdecode(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    limits = {"max_entries": 3} if over == "entries" else {"max_depth": 3}
    with pytest.raises(OSError) as raised, bounded_native_reads(1 << 20, **limits):
        compute_native_plugin_hash(tmp_path)
    assert raised.value.errno == errno.EFBIG
    assert not [name for name in opened if name.endswith(".txt")]
    assert ample.startswith("sha256:")


def test_the_entry_budget_stops_the_listing_before_a_wide_directory_is_buffered(
    tmp_path: Path, monkeypatch
) -> None:
    """#6342 review (content_hash.py:240): the walk charges each entry as the directory
    is read, so a directory far wider than the budget is never listed whole first."""
    import errno

    from apm_cli.utils.content_hash import bounded_native_reads, compute_native_plugin_hash

    for index in range(200):
        (tmp_path / f"{index:03}.txt").write_text("x", encoding="utf-8")
    pulled: list[str] = []
    real_scandir = os.scandir

    class _Counted:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()

        def __iter__(self):
            return self

        def __next__(self):
            entry = next(self._inner)
            pulled.append(entry.name)
            return entry

        def close(self):
            self._inner.close()

    monkeypatch.setattr(os, "scandir", lambda path=".": _Counted(real_scandir(path)))
    with pytest.raises(OSError) as raised, bounded_native_reads(1 << 20, max_entries=3):
        compute_native_plugin_hash(tmp_path)

    assert raised.value.errno == errno.EFBIG
    assert len(pulled) <= 4, len(pulled)


def _walk_tree(root: Path, *, links: bool) -> None:
    (root / "skills" / "review" / "refs").mkdir(parents=True)
    (root / "skills" / "review" / "SKILL.md").write_text("s", encoding="utf-8")
    (root / "skills" / "review" / "refs" / "a.md").write_text("a", encoding="utf-8")
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
    (root / ".hidden").write_text("h", encoding="utf-8")
    (root / "empty").mkdir()
    if links:
        (root / "linked-dir").symlink_to(root / "skills", target_is_directory=True)
        (root / "linked-file").symlink_to(root / ".hidden")


@pytest.mark.skipif(os.name == "nt", reason="POSIX links; Windows refuses links by lstat")
def test_the_budgeted_walk_lists_exactly_the_entries_rglob_lists(tmp_path: Path) -> None:
    """#6342 review (QL on content_hash.py:240): the budgeted listing and the rglob
    listing behind _package_files see the same entries (links yielded, never
    entered), so the hash and the list never diverge on a tree within budget."""
    from apm_cli.utils.content_hash import (
        _entries_as_read,
        bounded_native_reads,
        native_plugin_files,
    )

    linked, plain = tmp_path / "linked", tmp_path / "plain"
    _walk_tree(linked, links=True)
    _walk_tree(plain, links=False)

    assert sorted(_entries_as_read(linked)) == sorted(linked.rglob("*"))
    with bounded_native_reads(1 << 20, max_entries=1000, max_depth=10):
        budgeted = native_plugin_files(plain)
    assert budgeted == native_plugin_files(plain)
    assert [path.as_posix() for path in budgeted] == [
        ".claude-plugin/plugin.json",
        ".hidden",
        "skills/review/SKILL.md",
        "skills/review/refs/a.md",
    ]
