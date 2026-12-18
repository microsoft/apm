"""In-memory tar reads apply the shared archive limits (read_tar_members)."""

from __future__ import annotations

import io
import tarfile

import pytest

from apm_cli.utils.archive import open_tar_gz, read_tar_members

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-archive-extraction-limits")]


class Unsafe(Exception):
    pass


class Limit(Exception):
    pass


def _tar_gz(*entries: tuple[str, bytes | None, bytes, str]) -> bytes:
    """Build a tar.gz from (name, data, type, linkname); data None for non-files."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        for name, data, kind, link in entries:
            info = tarfile.TarInfo(name.replace("\x00", "_"))
            if "\x00" in name:
                info.pax_headers = {"path": name}
            info.type, info.linkname = kind, link
            if data is None:
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _file(name: str, data: bytes = b"x") -> tuple[str, bytes, bytes, str]:
    return (name, data, tarfile.REGTYPE, "")


def _dir(name: str) -> tuple[str, None, bytes, str]:
    return (name, None, tarfile.DIRTYPE, "")


def _read(layer: bytes, **kwargs):
    kwargs.setdefault("error_type", Unsafe)
    with open_tar_gz(fileobj=io.BytesIO(layer), error_type=Limit) as tar:
        return read_tar_members(tar, **kwargs)


def test_members_are_read_in_order_with_their_bytes():
    layer = _tar_gz(_dir("./"), _dir("pkg/"), _file("pkg/a.md", b"alpha"), _file("pkg/b", b""))

    members = _read(layer, limit_error_type=Limit)

    assert [(m.name, data) for m, data in members] == [
        ("pkg", None),
        ("pkg/a.md", b"alpha"),
        ("pkg/b", b""),
    ]


def test_version_control_metadata_is_skipped():
    layer = _tar_gz(_file("pkg/.git/config"), _file("pkg/a.md"))

    assert [m.name for m, _ in _read(layer)] == ["pkg/a.md"]


@pytest.mark.parametrize(
    "entries",
    [
        (_file("a"), ("link", None, tarfile.SYMTYPE, "a")),
        (_file("a"), ("hard", None, tarfile.LNKTYPE, "a")),
        (("fifo", None, tarfile.FIFOTYPE, ""),),
        (("dev", None, tarfile.CHRTYPE, ""),),
        (_file("/abs"),),
        (_file("pkg/../../escape"),),
        (_file("pkg/a\x00b"),),
        (_file("pkg/a"), _file("pkg/a")),
        (_file("pkg/A.md"), _file("pkg/a.MD")),
        (_file("pkg/x"), _file("pkg/x/y")),
        (_file("pkg/con.txt"),),
    ],
    ids=[
        "symlink",
        "hardlink",
        "fifo",
        "device",
        "absolute",
        "traversal",
        "nul",
        "duplicate",
        "case-fold",
        "file-dir-conflict",
        "reserved-name",
    ],
)
def test_unsafe_members_raise_error_type(entries):
    with pytest.raises(Unsafe):
        _read(_tar_gz(*entries), limit_error_type=Limit)


@pytest.mark.parametrize(
    ("kwargs", "layer"),
    [
        ({"max_entries": 2}, _tar_gz(_file("a"), _file("b"), _file("c"))),
        ({"max_uncompressed": 10}, _tar_gz(_file("a", b"123456"), _file("b", b"789012"))),
    ],
    ids=["entries", "declared-size"],
)
def test_limits_raise_limit_error_type_when_given(kwargs, layer):
    with pytest.raises(Limit):
        _read(layer, limit_error_type=Limit, **kwargs)
    with pytest.raises(Unsafe):
        _read(layer, **kwargs)
