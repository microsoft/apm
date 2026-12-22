"""Safety tests for archive extraction helpers."""

from __future__ import annotations

import io
import os
import sys
import tarfile
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.utils import archive as archive_mod
from apm_cli.utils.archive import (
    ArchiveError,
    _detect_archive_format,
    _extract_tar_gz,
    _extract_zip,
    download_and_extract_archive,
    write_zip_archive,
)

pytestmark = pytest.mark.component


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _tar_gz_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_detect_archive_format_rejects_uncompressed_tar() -> None:
    with pytest.raises(ArchiveError, match=r"gzip-compressed tarballs"):
        _detect_archive_format("application/x-tar", "https://example.test/archive.tar")


def test_download_and_extract_archive_rejects_non_https_before_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = False

    def fake_get(_url: str, **_kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("network should not be called for non-HTTPS archives")

    monkeypatch.setattr(archive_mod, "_archive_get", fake_get)

    with pytest.raises(ArchiveError, match="Only HTTPS URLs"):
        download_and_extract_archive("http://example.test/plugin.zip", str(tmp_path / "out"))

    assert called is False


def test_download_and_extract_archive_rejects_redirect_to_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"plugin/SKILL.md": b"content"})

    class Response:
        def __init__(self) -> None:
            self.headers = {"Content-Type": ""}
            self.url = "http://cdn.example.test/plugin.zip"

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, chunk_size: int):
            yield archive

        def close(self) -> None:
            return None

    def fake_get(_url: str, **_kwargs: object) -> Response:
        return Response()

    monkeypatch.setattr(archive_mod, "_archive_get", fake_get)

    with pytest.raises(ArchiveError, match="Redirect to non-HTTPS URL rejected"):
        download_and_extract_archive("https://example.test/download", str(tmp_path / "out"))


def test_download_and_extract_archive_stages_raw_file_outside_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"plugin/SKILL.md": b"content"})
    out = tmp_path / "out"

    class Response:
        def __init__(self) -> None:
            self.headers = {"Content-Type": "application/zip"}
            self.url = "https://cdn.example.test/plugin.zip"

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, chunk_size: int):
            assert not list(out.glob(".apm-archive-download-*"))
            yield archive

        def close(self) -> None:
            return None

    def fake_get(_url: str, **_kwargs: object) -> Response:
        return Response()

    monkeypatch.setattr(archive_mod, "_archive_get", fake_get)

    extracted = download_and_extract_archive("https://example.test/download", str(out))

    assert extracted == ["plugin/SKILL.md"]
    assert not list(out.glob(".apm-archive-*"))


def test_download_and_extract_archive_uses_redirect_url_for_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _zip_bytes({"plugin/SKILL.md": b"content"})
    seen_kwargs: list[dict[str, object]] = []

    class Response:
        def __init__(self) -> None:
            self.headers = {"Content-Type": ""}
            self.url = "https://cdn.example.test/plugin.zip"

        @property
        def content(self) -> bytes:
            raise AssertionError(
                "download_and_extract_archive must stream, not read response.content"
            )

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, chunk_size: int):
            for idx in range(0, len(archive), chunk_size):
                yield archive[idx : idx + chunk_size]

        def close(self) -> None:
            return None

    def fake_get(_url: str, **kwargs: object) -> Response:
        seen_kwargs.append(kwargs)
        return Response()

    monkeypatch.setattr(archive_mod, "_archive_get", fake_get)

    out = tmp_path / "out"
    extracted = download_and_extract_archive("https://example.test/download", str(out))

    assert seen_kwargs == [{"headers": {"User-Agent": "apm-cli"}, "timeout": 60, "stream": True}]
    assert extracted == ["plugin/SKILL.md"]
    assert (out / "plugin" / "SKILL.md").read_text() == "content"


def test_extract_zip_rejects_path_traversal(tmp_path: Path) -> None:
    archive = _zip_bytes({"../escape.txt": b"nope"})

    with pytest.raises(ArchiveError, match=r"traversal|outside"):
        _extract_zip(archive, str(tmp_path / "out"))


def test_extract_tar_gz_rejects_symlink(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "target"
        tf.addfile(info)

    with pytest.raises(ArchiveError, match="links are not supported"):
        _extract_tar_gz(buf.getvalue(), str(tmp_path / "out"))


def test_extract_zip_rejects_decompression_bomb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive_mod, "_MAX_UNCOMPRESSED_BYTES", 1024)
    archive = _zip_bytes({"plugin/big.bin": b"x" * 4096})

    with pytest.raises(ArchiveError, match=r"exceeds size limit"):
        _extract_zip(archive, str(tmp_path / "out"))


def test_extract_tar_gz_rejects_decompression_bomb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive_mod, "_MAX_UNCOMPRESSED_BYTES", 1024)
    archive = _tar_gz_bytes({"plugin/big.bin": b"x" * 4096})

    with pytest.raises(ArchiveError, match=r"exceeds size limit"):
        _extract_tar_gz(archive, str(tmp_path / "out"))


# -- Tar decompression is bounded, headers included (#4973) ----------------------
# tarfile reads a pax or GNU long-name header into memory at the size the header
# declares, before APM sees a member. The decompressed stream is bounded by the
# uncompressed cap plus a small header allowance; past it, the existing size
# error is raised before the read.

_DECLARED_HEADER_BYTES = 4 * 1024 * 1024 * 1024
_HEADER_TYPES = {
    "pax": tarfile.XHDTYPE,
    "pax-global": tarfile.XGLTYPE,
    "gnu-longname": tarfile.GNUTYPE_LONGNAME,
    "gnu-longlink": tarfile.GNUTYPE_LONGLINK,
}


def _gzip(raw: bytes) -> bytes:
    import gzip

    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(raw)
    return buf.getvalue()


def _oversized_header_tar_gz(kind: str) -> bytes:
    info = tarfile.TarInfo("././@Header")
    info.type = _HEADER_TYPES[kind]
    info.size = _DECLARED_HEADER_BYTES
    return _gzip(info.tobuf(format=tarfile.USTAR_FORMAT) + b"x" * 512)


def _with_checksum(block: bytearray) -> bytes:
    block[148:156] = b" " * 8
    block[148:156] = b"%06o\0 " % sum(block)
    return bytes(block)


def _endless_sparse_tar_gz(extension_blocks: int) -> bytes:
    """An old-GNU sparse member followed by *extension_blocks* empty extension headers."""
    info = tarfile.TarInfo("sparse.bin")
    info.type = tarfile.GNUTYPE_SPARSE
    header = bytearray(info.tobuf(format=tarfile.GNU_FORMAT))
    header[482] = 1
    extension = bytearray(512)
    extension[504] = 1
    blocks = [_with_checksum(header)] + [bytes(extension)] * (extension_blocks - 1)
    blocks.append(bytes(512))
    return _gzip(b"".join(blocks) + bytes(1024))


def _peak_while(action) -> tuple[BaseException | None, int]:
    import tracemalloc

    tracemalloc.start()
    try:
        action()
        error = None
    except BaseException as exc:
        error = exc
    finally:
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return error, peak


@pytest.mark.parametrize("kind", sorted(_HEADER_TYPES))
def test_oversized_tar_header_is_refused_before_it_is_read(tmp_path: Path, kind: str) -> None:
    data = _oversized_header_tar_gz(kind)

    error, peak = _peak_while(lambda: _extract_tar_gz(data, str(tmp_path / "out")))

    assert isinstance(error, ArchiveError), error
    assert "exceeds size limit" in str(error)
    assert peak < 32 * 1024 * 1024
    assert not (tmp_path / "out").exists()


def test_oversized_tar_header_is_refused_for_a_tar_gz_file(tmp_path: Path) -> None:
    archive = tmp_path / "bundle.tar.gz"
    archive.write_bytes(_oversized_header_tar_gz("pax"))

    error, peak = _peak_while(
        lambda: archive_mod._extract_tar_gz_file(archive, str(tmp_path / "out"))
    )

    assert isinstance(error, ArchiveError), error
    assert "exceeds size limit" in str(error)
    assert peak < 32 * 1024 * 1024
    assert not (tmp_path / "out").exists()


def test_oversized_tar_header_is_refused_for_a_registry_tarball(tmp_path: Path) -> None:
    import hashlib

    from apm_cli.deps.registry.extractor import UnsafeTarballError, extract_tarball

    data = _oversized_header_tar_gz("gnu-longname")
    digest = hashlib.sha256(data).hexdigest()

    error, peak = _peak_while(lambda: extract_tarball(data, digest, tmp_path / "out"))

    assert isinstance(error, UnsafeTarballError), error
    assert "exceeds size limit" in str(error)
    assert peak < 32 * 1024 * 1024
    assert not (tmp_path / "out").exists()


def _extract_capped(data: bytes, dest: Path, cap: int) -> list[str]:
    with archive_mod.open_tar_gz(fileobj=io.BytesIO(data), max_uncompressed=cap) as tar:
        return archive_mod.safe_extract_tar(
            tar, dest, max_uncompressed=cap, error_type=ArchiveError
        )


def test_endless_sparse_headers_are_refused_within_the_bound(tmp_path: Path) -> None:
    data = _endless_sparse_tar_gz(40 * 1024)

    with pytest.raises(ArchiveError, match="exceeds size limit"):
        _extract_capped(data, tmp_path / "out", 1024)
    assert not (tmp_path / "out").exists()


def test_many_small_global_headers_are_refused_within_the_bound(tmp_path: Path) -> None:
    header = tarfile.TarInfo._create_pax_generic_header(
        {"comment": "c" * (1024 * 1024)}, tarfile.XGLTYPE, "utf-8"
    )
    member = tarfile.TarInfo("ok.md")
    raw = header * 40 + member.tobuf(format=tarfile.USTAR_FORMAT) + bytes(1024)

    with pytest.raises(ArchiveError, match="exceeds size limit"):
        _extract_capped(_gzip(raw), tmp_path / "out", 1024)
    assert not (tmp_path / "out").exists()


class _MembersOnly:
    """A tar stand-in that yields given members; a member reads as empty."""

    def __init__(self, members: list[tarfile.TarInfo]) -> None:
        self._members = members

    def __iter__(self):
        return iter(self._members)

    def extractfile(self, _member: tarfile.TarInfo) -> io.BytesIO:
        return io.BytesIO(b"")


def test_negative_member_size_is_refused_before_the_next_advance(tmp_path: Path) -> None:
    import threading

    member = tarfile.TarInfo("a.md")
    member.size = -1
    outcome: dict = {}

    def run() -> None:
        try:
            archive_mod.safe_extract_tar(
                _MembersOnly([member]), tmp_path / "out", error_type=ArchiveError
            )
            outcome["error"] = None
        except BaseException as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=20)

    assert "error" in outcome, "extraction did not finish"
    assert isinstance(outcome["error"], ArchiveError), outcome["error"]
    assert "negative size" in str(outcome["error"])
    assert not (tmp_path / "out").exists()


def test_large_pax_header_within_the_caps_extracts(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tf:
        info = tarfile.TarInfo("plugin/SKILL.md")
        info.size = 7
        info.pax_headers = {"comment": "c" * (2 * 1024 * 1024)}
        tf.addfile(info, io.BytesIO(b"content"))

    extracted = _extract_tar_gz(buf.getvalue(), str(tmp_path / "out"))

    assert extracted == ["plugin/SKILL.md"]
    assert (tmp_path / "out" / "plugin" / "SKILL.md").read_bytes() == b"content"


def test_archive_near_the_cap_extracts(tmp_path: Path) -> None:
    cap = 64 * 1024
    entries = {f"plugin/f{i}.md": b"x" for i in range(30)}
    entries["plugin/big.bin"] = b"x" * (cap - 30)

    extracted = _extract_capped(_tar_gz_bytes(entries), tmp_path / "out", cap)

    assert len(extracted) == 31
    assert (tmp_path / "out" / "plugin" / "big.bin").stat().st_size == cap - 30


def test_extract_zip_writes_safe_members(tmp_path: Path) -> None:
    archive = _zip_bytes({"plugin/SKILL.md": b"content"})
    out = tmp_path / "out"

    extracted = _extract_zip(archive, str(out))

    assert extracted == ["plugin/SKILL.md"]
    assert (out / "plugin" / "SKILL.md").read_text() == "content"


def test_write_zip_archive_excludes_symlinks(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    (bundle_dir / "plugin.json").write_text("{}", encoding="utf-8")
    (bundle_dir / "link").symlink_to("plugin.json")
    archive_path = tmp_path / "bundle.zip"

    write_zip_archive(bundle_dir, archive_path)

    assert archive_path.is_file()
    with zipfile.ZipFile(archive_path, "r") as zf:
        assert zf.namelist() == ["bundle/plugin.json"]


def test_extract_tar_gz_writes_safe_members(tmp_path: Path) -> None:
    archive = _tar_gz_bytes({"plugin/SKILL.md": b"content"})
    out = tmp_path / "out"

    extracted = _extract_tar_gz(archive, str(out))

    assert extracted == ["plugin/SKILL.md"]
    assert (out / "plugin" / "SKILL.md").read_text() == "content"


# -- Entry names a filesystem would rewrite or reinterpret ----------------------
# Refused on every OS: Windows drops a trailing dot or space, treats ':' as an
# alternate data stream and maps reserved device names, so such a name would
# not land where it says.

_UNPORTABLE_NAMES = [
    ".. /x.md",
    "a/.. /x.md",
    ".../x.md",
    "a/.../x.md",
    "a./x.md",
    "a /x.md",
    "x.md.",
    "x.md ",
    "a.md:x",
    "a.md::$DATA",
    "CON",
    "con.md",
    "aux.md",
    "NUL",
    "nul.txt",
    "COM1.txt",
    "Com1.md",
    "LPT9",
    "a/PRN.md",
    "COM0.md",
    "lpt0",
    "COM\u00b9.md",
    "LPT\u00b3",
    "CONIN$",
    "conout$.txt",
    "a\x01b.md",
    "a/\x1f.md",
]
_PORTABLE_NAMES = ["a.b.md", "v1.2/notes.md", "console.md", "COM10.md", "con_notes/x.md"]
_FORMATS = ["tar.gz", "zip"]


def _archive_entries(fmt: str, entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    if fmt == "zip":
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in entries:
                zf.writestr(zipfile.ZipInfo(name), data)
    else:
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, data in entries:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _extract_watched(fmt: str, entries: list[tuple[str, bytes]], dest: Path) -> dict:
    """Extract in a daemon thread; ``"error"`` is missing if it did not finish in 20 s."""
    data = _archive_entries(fmt, entries)
    extract = _extract_zip if fmt == "zip" else _extract_tar_gz
    outcome: dict = {}

    def run() -> None:
        try:
            extract(data, str(dest))
            outcome["error"] = None
        except BaseException as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=20)
    return outcome


@pytest.mark.parametrize("name", _UNPORTABLE_NAMES)
@pytest.mark.parametrize("fmt", _FORMATS)
def test_extract_refuses_an_unportable_entry_name(tmp_path: Path, fmt: str, name: str) -> None:
    dest = tmp_path / "dest"

    outcome = _extract_watched(fmt, [("ok.md", b"ok"), (name, b"x")], dest)

    assert "error" in outcome, "extraction did not finish"
    assert isinstance(outcome["error"], ArchiveError), outcome["error"]
    assert not dest.exists() or not any(dest.rglob("*"))
    assert set(dest.parent.iterdir()) <= {dest}


@pytest.mark.parametrize("name", _PORTABLE_NAMES)
@pytest.mark.parametrize("fmt", _FORMATS)
def test_extract_keeps_an_ordinary_dotted_name(tmp_path: Path, fmt: str, name: str) -> None:
    dest = tmp_path / "dest"

    outcome = _extract_watched(fmt, [(name, b"x")], dest)

    assert outcome == {"error": None}
    assert (dest / name).read_bytes() == b"x"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows name trimming")
@pytest.mark.parametrize("name", [".. /x.md", "a/.. /.. /x.md", "a/.../x.md", "a. /x.md"])
@pytest.mark.parametrize("fmt", _FORMATS)
def test_trimmed_names_never_land_outside_dest_on_windows(
    tmp_path: Path, fmt: str, name: str
) -> None:
    dest = tmp_path / "outer" / "dest"

    outcome = _extract_watched(fmt, [("ok.md", b"ok"), (name, b"x")], dest)

    outside = [p for p in tmp_path.rglob("x.md") if dest not in p.parents]
    assert outside == []
    assert "error" in outcome, "extraction did not finish"
    assert isinstance(outcome["error"], ArchiveError), outcome["error"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows devices and streams")
@pytest.mark.parametrize("name", ["aux.md", "a.md:x"])
def test_device_and_stream_names_are_refused_on_windows(tmp_path: Path, name: str) -> None:
    dest = tmp_path / "dest"

    outcome = _extract_watched("zip", [("ok.md", b"ok"), (name, b"x")], dest)

    assert "error" in outcome, "extraction did not finish"
    assert isinstance(outcome["error"], ArchiveError), outcome["error"]
    assert not (dest / "a.md").exists()
    assert not os.path.exists(f"{dest / 'a.md'}:x")


def test_staged_directory_replaces_the_target_only_on_success(tmp_path: Path) -> None:
    from apm_cli.utils.archive import staged_directory

    target = tmp_path / "pkg"
    target.mkdir()
    (target / "old.md").write_bytes(b"old\n")

    with pytest.raises(ArchiveError), staged_directory(target) as payload:
        (payload / "new.md").write_bytes(b"new\n")
        raise ArchiveError("refused")
    assert [p.name for p in target.iterdir()] == ["old.md"]

    with staged_directory(target) as payload:
        (payload / "new.md").write_bytes(b"new\n")
    assert [p.name for p in target.iterdir()] == ["new.md"]
    assert [p.name for p in tmp_path.iterdir()] == ["pkg"]


def test_staged_directory_restores_the_target_when_promotion_fails(tmp_path: Path) -> None:
    from apm_cli.utils.archive import staged_directory

    target = tmp_path / "pkg"
    target.mkdir()
    (target / "old.md").write_bytes(b"old\n")
    real_replace = os.replace

    def refuse_payload(src: object, dst: object) -> None:
        if Path(str(src)).name == ".payload":
            raise PermissionError("directory in use")
        real_replace(src, dst)

    with (
        patch("os.replace", side_effect=refuse_payload),
        pytest.raises(PermissionError) as refused,
    ):
        with staged_directory(target) as payload:
            (payload / "new.md").write_bytes(b"new\n")

    # The original error reaches the caller with no staging or cleanup advice.
    assert str(refused.value) == "directory in use"
    assert [p.name for p in target.iterdir()] == ["old.md"]
    assert (target / "old.md").read_bytes() == b"old\n"
    assert [p.name for p in tmp_path.iterdir()] == ["pkg"]


def test_a_staging_container_left_by_a_hard_kill_is_not_an_installed_package(
    tmp_path: Path,
) -> None:
    """A proxy download killed mid-promote leaves no phantom package (#3110)."""
    from apm_cli.commands.deps._utils import _scan_installed_packages

    modules = tmp_path / "apm_modules"
    package = modules / "acme" / "skills"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: skills\n")
    container = modules / "acme" / ".apm-stage-x1"
    for leftover in (".payload", ".previous"):
        (container / leftover / "skills" / "one").mkdir(parents=True)
        (container / leftover / "skills" / "one" / "SKILL.md").write_text("# one\n")
    (container / ".payload" / "apm.yml").write_text("name: skills\n")

    installed = _scan_installed_packages(modules)

    # The .previous copy has no root manifest: its skill must not surface either.
    assert installed == ["acme/skills"]
    assert (container / ".previous" / "skills" / "one" / "SKILL.md").exists()


def test_a_failed_restore_says_when_its_staging_folder_may_be_deleted(tmp_path: Path) -> None:
    """The recovery steps name this attempt's paths in order, deletion last (#3110)."""
    import errno
    import shutil

    from apm_cli.utils.archive import staged_directory

    target = tmp_path / "pkg"
    target.mkdir()
    (target / "apm.yml").write_bytes(b"name: installed\n")
    neighbor = tmp_path / "other"
    neighbor.mkdir()
    (neighbor / "apm.yml").write_bytes(b"name: other\n")
    real_replace = os.replace

    def refuse_into_target(src: object, dst: object) -> None:
        if Path(str(dst)) == target:
            raise OSError(errno.EXDEV, "cross-device link", str(dst))
        real_replace(src, dst)

    with (
        patch("os.replace", side_effect=refuse_into_target),
        pytest.raises(RuntimeError) as failed,
    ):
        with staged_directory(target) as payload:
            (payload / "apm.yml").write_bytes(b"name: new\n")

    (container,) = [p for p in tmp_path.iterdir() if p.name not in ("pkg", "other")]
    previous = container / ".previous"
    assert not os.path.lexists(target)
    assert (previous / "apm.yml").read_bytes() == b"name: installed\n"
    assert (container / ".payload" / "apm.yml").read_bytes() == b"name: new\n"
    assert str(failed.value) == (
        f"Could not restore {target}: the previous copy is kept at {previous}; "
        f"move it back to {target}. Confirm the previous copy is back at {target}. "
        f"Only then delete the staging folder {container} and its contents. "
        "If you cannot confirm the restore, keep the folder."
    )

    # Follow the printed steps in order: move back, confirm, then delete the named folder.
    os.replace(previous, target)
    assert (target / "apm.yml").read_bytes() == b"name: installed\n"
    shutil.rmtree(container)

    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == [
        "other",
        "other/apm.yml",
        "pkg",
        "pkg/apm.yml",
    ]
    assert (neighbor / "apm.yml").read_bytes() == b"name: other\n"


def test_a_failed_restore_keeps_the_only_copy_and_names_it(tmp_path: Path) -> None:
    """Promotion and restore both fail: the old install survives where the error says (#3110)."""
    import errno

    from apm_cli.utils.archive import staged_directory

    target = tmp_path / "pkg"
    target.mkdir()
    (target / "apm.yml").write_bytes(b"name: installed\n")
    real_replace = os.replace

    def refuse_into_target(src: object, dst: object) -> None:
        if Path(str(dst)) == target:
            raise OSError(errno.EXDEV, "cross-device link", str(dst))
        real_replace(src, dst)

    with (
        patch("os.replace", side_effect=refuse_into_target),
        pytest.raises(RuntimeError) as failed,
    ):
        with staged_directory(target) as payload:
            (payload / "apm.yml").write_bytes(b"name: new\n")

    kept = [p for p in tmp_path.rglob("apm.yml") if p.read_bytes() == b"name: installed\n"]
    assert len(kept) == 1, sorted(str(p) for p in tmp_path.rglob("*"))
    assert str(kept[0].parent) in str(failed.value)
    assert f"move it back to {target}" in str(failed.value)

    # The printed remedy, executed, restores the install.
    os.replace(kept[0].parent, target)
    assert (target / "apm.yml").read_bytes() == b"name: installed\n"
    # What stays behind holds only the refused download and is never a package.
    from apm_cli.commands.deps._utils import _scan_installed_packages

    leftover = [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()]
    assert sorted(leftover) == sorted(
        ["pkg/apm.yml", f"{kept[0].parent.parent.name}/.payload/apm.yml"]
    )
    assert _scan_installed_packages(tmp_path) == ["pkg"]


def _zip_with_link(link: str) -> zipfile.ZipFile:
    import stat

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pkg/sub/apm.yml", b"name: sub\n")
        member = zipfile.ZipInfo(link)
        member.create_system = 3
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(member, "apm.yml")
    return zipfile.ZipFile(io.BytesIO(buf.getvalue()))


@pytest.mark.parametrize(
    "link", ["pkg/sub/alias.md", "pkg/sub", "pkg", "PKG/Sub/Alias.md", "./pkg/sub/x"]
)
def test_link_in_or_on_the_selected_subtree_still_refuses(tmp_path: Path, link: str) -> None:
    """#3110: only links outside the selected subtree are left out."""
    with pytest.raises(ArchiveError, match="Refusing to extract symlink"):
        archive_mod.safe_extract_zip(
            _zip_with_link(link),
            tmp_path / "out",
            error_type=ArchiveError,
            skip_link=archive_mod.link_outside_subtree("pkg/sub"),
        )
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("link", ["AGENTS.md", "pkg/subs/alias.md", "pkg/other", "other/pkg/sub"])
def test_link_outside_the_selected_subtree_is_not_written(tmp_path: Path, link: str) -> None:
    out = tmp_path / "out"
    written = archive_mod.safe_extract_zip(
        _zip_with_link(link),
        out,
        error_type=ArchiveError,
        skip_link=archive_mod.link_outside_subtree("pkg/sub"),
    )

    assert written == ["pkg/sub/apm.yml"]
    assert not any(p.is_symlink() for p in out.rglob("*"))
    assert not os.path.lexists(out / link)


@pytest.mark.parametrize("link", ["../evil", "/abs/evil", "con/x:y"])
def test_a_left_out_link_still_passes_the_name_checks(tmp_path: Path, link: str) -> None:
    with pytest.raises(ArchiveError, match="Refusing to extract"):
        archive_mod.safe_extract_zip(
            _zip_with_link(link),
            tmp_path / "out",
            error_type=ArchiveError,
            skip_link=archive_mod.link_outside_subtree("pkg/sub"),
        )
    assert not (tmp_path / "out").exists()


def _linked_zip(files: dict[str, bytes], links: dict[str, str]) -> zipfile.ZipFile:
    import stat

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        for name, target in links.items():
            member = zipfile.ZipInfo(name)
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(member, target)
    return zipfile.ZipFile(io.BytesIO(buf.getvalue()))


def test_link_bomb_counts_expanded_bytes_and_fails_closed(tmp_path: Path) -> None:
    """#3110 / req-sc-004: ten links to one 1 MB file are 11 MB of content."""
    zf = _linked_zip({"big.bin": b"x" * (1 << 20)}, {f"l{i}": "big.bin" for i in range(10)})
    with pytest.raises(ArchiveError, match="size limit once its links are expanded"):
        archive_mod.safe_extract_zip(
            zf,
            tmp_path / "out",
            error_type=ArchiveError,
            materialize_links=True,
            max_uncompressed=5 << 20,
        )
    assert not (tmp_path / "out").exists()


def test_directory_link_fan_out_counts_expanded_entries(tmp_path: Path) -> None:
    files = {f"d/f{i}.md": b"x" for i in range(20)}
    zf = _linked_zip(files, {f"l{i}": "d" for i in range(10)})
    with pytest.raises(ArchiveError, match="entries once its links are expanded"):
        archive_mod.safe_extract_zip(
            zf, tmp_path / "out", error_type=ArchiveError, materialize_links=True, max_entries=100
        )
    assert not (tmp_path / "out").exists()


def test_a_link_free_archive_extracts_the_same_with_materialization(tmp_path: Path) -> None:
    """Negative control: materialization changes nothing for an archive without links."""
    from apm_cli.utils.content_hash import compute_package_hash

    data = _zip_bytes({"apm.yml": b"name: x\n", "a/b.md": b"b\n", "a/c/d.md": b"d\n"})
    roots = []
    for flag in (False, True):
        root = tmp_path / str(flag)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            archive_mod.safe_extract_zip(zf, root, error_type=ArchiveError, materialize_links=flag)
        roots.append(root)
    assert compute_package_hash(roots[0]) == compute_package_hash(roots[1])
    assert sorted(p.relative_to(roots[0]) for p in roots[0].rglob("*")) == sorted(
        p.relative_to(roots[1]) for p in roots[1].rglob("*")
    )


def test_bundle_extraction_still_refuses_links(tmp_path: Path) -> None:
    zf = _linked_zip({"CLAUDE.md": b"# a\n"}, {"AGENTS.md": "CLAUDE.md"})
    with pytest.raises(ArchiveError, match="Refusing to extract symlink"):
        archive_mod.safe_extract_zip(zf, tmp_path / "out", error_type=ArchiveError)


@pytest.mark.parametrize(
    ("linkname", "refused"),
    [
        ("CLAUDE.md", None),
        ("../../etc/passwd", "resolves outside the repository"),
        ("/etc/passwd", "resolves outside the repository"),
        ("d/../../x", "is not a tracked file"),
    ],
)
def test_tar_hard_link_resolves_from_the_archive_root_wherever_the_process_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linkname: str, refused: str | None
) -> None:
    monkeypatch.chdir("/")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("CLAUDE.md")
        info.size = 4
        tf.addfile(info, io.BytesIO(b"# a\n"))
        link = tarfile.TarInfo("sub/AGENTS.md")
        link.type, link.linkname = tarfile.LNKTYPE, linkname
        tf.addfile(link)
    out = tmp_path / "out"
    with tarfile.open(fileobj=io.BytesIO(buf.getvalue()), mode="r:gz") as tf:
        if refused:
            with pytest.raises(ArchiveError, match=refused):
                archive_mod.safe_extract_tar(
                    tf, out, error_type=ArchiveError, materialize_links=True
                )
            assert not out.exists()
            return
        archive_mod.safe_extract_tar(tf, out, error_type=ArchiveError, materialize_links=True)
    assert (out / "sub" / "AGENTS.md").read_bytes() == b"# a\n"
    assert not (out / "sub" / "AGENTS.md").is_symlink()


def test_a_duplicate_link_member_is_refused(tmp_path: Path) -> None:
    import stat

    buf = io.BytesIO()
    with pytest.warns(UserWarning, match="Duplicate"), zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.md", b"a\n")
        zf.writestr("b.md", b"b\n")
        for target in ("a.md", "b.md"):
            member = zipfile.ZipInfo("x.md")
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(member, target)
    with (
        zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf,
        pytest.raises(ArchiveError, match="duplicate entry"),
    ):
        archive_mod.safe_extract_zip(
            zf, tmp_path / "out", error_type=ArchiveError, materialize_links=True
        )
    assert not (tmp_path / "out").exists()


def test_tar_link_copies_decompress_the_archive_once(tmp_path: Path) -> None:
    """Fifty links to one member read that member from the archive once."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("big.bin")
        info.size = 1 << 16
        tf.addfile(info, io.BytesIO(b"x" * info.size))
        for i in range(50):
            link = tarfile.TarInfo(f"l{i}")
            link.type, link.linkname = tarfile.SYMTYPE, "big.bin"
            tf.addfile(link)
    reads: list[str] = []
    real = tarfile.TarFile.extractfile

    def counted(self, member):
        reads.append(getattr(member, "name", member))
        return real(self, member)

    with (
        patch.object(tarfile.TarFile, "extractfile", counted),
        tarfile.open(fileobj=io.BytesIO(buf.getvalue()), mode="r:gz") as tf,
    ):
        archive_mod.safe_extract_tar(
            tf, tmp_path / "out", error_type=ArchiveError, materialize_links=True
        )
    assert reads == ["big.bin"]
    assert (tmp_path / "out" / "l49").read_bytes() == b"x" * (1 << 16)


def test_a_duplicate_tar_link_member_is_refused(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for target in ("a", "b"):
            link = tarfile.TarInfo("x")
            link.type, link.linkname = tarfile.SYMTYPE, target
            tf.addfile(link)
    with (
        tarfile.open(fileobj=io.BytesIO(buf.getvalue()), mode="r:gz") as tf,
        pytest.raises(ArchiveError, match="duplicate entry"),
    ):
        archive_mod.safe_extract_tar(
            tf, tmp_path / "out", error_type=ArchiveError, materialize_links=True
        )
    assert not (tmp_path / "out").exists()


def test_a_link_target_cannot_forge_an_output_line(tmp_path: Path) -> None:
    zf = _linked_zip({"a.md": b"a\n"}, {"x.md": "\x1b[2K\n[+] Installed"})
    with pytest.raises(ArchiveError) as refused:
        archive_mod.safe_extract_zip(
            zf, tmp_path / "out", error_type=ArchiveError, materialize_links=True
        )
    message = str(refused.value)
    assert "\x1b" not in message and "\n" not in message
    assert "targets '?[2K?[+] Installed'" in message


def test_a_left_out_link_with_a_nul_in_its_stored_name_is_refused(tmp_path: Path) -> None:
    """zipfile cuts a name at NUL; a link outside the subtree is judged by its stored name."""
    import stat

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pkg/sub/apm.yml", b"name: sub\n")
        member = zipfile.ZipInfo("other/aliasXsuffix")
        member.create_system = 3
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(member, "apm.yml")
    data = buf.getvalue().replace(b"other/aliasXsuffix", b"other/alias\x00suffix")
    with (
        zipfile.ZipFile(io.BytesIO(data)) as zf,
        pytest.raises(ArchiveError, match="null byte"),
    ):
        archive_mod.safe_extract_zip(
            zf,
            tmp_path / "out",
            error_type=ArchiveError,
            skip_link=archive_mod.link_outside_subtree("pkg/sub"),
            materialize_links=True,
        )
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("files", "links", "refusal"),
    [
        pytest.param(
            {"other/X.md": b"x\n"},
            {"other/x.md": "../pkg/sub/apm.yml"},
            "duplicate entry",
            id="left-out-link-and-file-case-fold",
        ),
        pytest.param(
            {},
            {"other/A.md": "../pkg/sub/apm.yml", "other/a.md": "../pkg/sub/apm.yml"},
            "duplicate entry",
            id="two-left-out-links-case-fold",
        ),
        pytest.param(
            {"other/d/x.md": b"x\n"},
            {"other/d": "../pkg/sub"},
            "conflicting entry",
            id="left-out-link-over-a-file-below-it",
        ),
        pytest.param(
            {"other/x.md/y.md": b"y\n"},
            {"other/X.md": "../pkg/sub/apm.yml"},
            "conflicting entry",
            id="file-below-a-left-out-link-case-fold",
        ),
        pytest.param(
            {"pkg/sub/d/x.md": b"x\n", "pkg/real/y.md": b"y\n"},
            {"pkg/sub/d": "../real"},
            "conflicting entry",
            id="selected-link-over-a-file-below-it",
        ),
    ],
)
def test_every_input_member_is_claimed_before_the_first_write(
    tmp_path: Path, files: dict[str, bytes], links: dict[str, str], refusal: str
) -> None:
    """#7078: links left out of a subtree install still take part in the duplicate check."""
    zf = _linked_zip({"pkg/sub/apm.yml": b"name: sub\n", **files}, links)
    with pytest.raises(ArchiveError, match=refusal):
        archive_mod.safe_extract_zip(
            zf,
            tmp_path / "out",
            error_type=ArchiveError,
            skip_link=archive_mod.link_outside_subtree("pkg/sub"),
            materialize_links=True,
        )
    assert not (tmp_path / "out").exists()


def test_a_tar_link_target_longer_than_the_bound_is_refused_with_a_short_line(
    tmp_path: Path,
) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tf:
        link = tarfile.TarInfo("x" * 300)
        link.type, link.linkname = tarfile.SYMTYPE, "a/" * 200_000
        tf.addfile(link)
    with (
        tarfile.open(fileobj=io.BytesIO(buf.getvalue()), mode="r:gz") as tf,
        pytest.raises(ArchiveError, match="longer than 4096 bytes") as refused,
    ):
        archive_mod.safe_extract_tar(
            tf, tmp_path / "out", error_type=ArchiveError, materialize_links=True
        )
    assert len(str(refused.value)) < 300
    assert not (tmp_path / "out").exists()


def test_a_hard_link_refusal_names_the_hard_link_and_its_stored_target(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        link = tarfile.TarInfo("a/h")
        link.type, link.linkname = tarfile.LNKTYPE, "../t"
        tf.addfile(link)
    with (
        tarfile.open(fileobj=io.BytesIO(buf.getvalue()), mode="r:gz") as tf,
        pytest.raises(ArchiveError) as refused,
    ):
        archive_mod.safe_extract_tar(
            tf, tmp_path / "out", error_type=ArchiveError, materialize_links=True
        )
    message = str(refused.value)
    assert "Hard link 'a/h' targets '../t', which resolves outside" in message
    assert "Symlink" not in message and "../../t" not in message


def test_a_traversal_refusal_cannot_forge_an_output_line(tmp_path: Path) -> None:
    zf = _linked_zip({"pkg/sub/a.md": b"a\n"}, {"../x\n\x1b[2K[+] Installed": "a.md"})
    with pytest.raises(ArchiveError, match="path-traversal") as refused:
        archive_mod.safe_extract_zip(
            zf,
            tmp_path / "out",
            error_type=ArchiveError,
            skip_link=archive_mod.link_outside_subtree("pkg/sub"),
            materialize_links=True,
        )
    message = str(refused.value)
    assert "\x1b" not in message and "\n" not in message
    assert "../x??[2K[+] Installed" in message
