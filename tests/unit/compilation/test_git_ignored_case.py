"""Compile leaves a path out only when git names it as ignored (#7446 review).

PROMISE: a path is excluded from placement only on positive evidence, git's own
ignored listing naming it (or a folder holding it); a tracked file is never
excluded, and a path git does not name counts whatever its spelling. A decomposed
(NFD) name on disk matches git's precomposed (NFC) listing only when both are the
very same entry (same st_dev, st_ino), so a real twin is never taken for it.
OWNER: apm_cli.compilation.git_ignored.GitIgnored
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from apm_cli.compilation.git_ignored import GitIgnored, _parts

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_NFC = unicodedata.normalize("NFC", "caf\u00e9")
_NFD = unicodedata.normalize("NFD", "caf\u00e9")


def _listing(files=(), dirs=(), tracked=(), root: PurePath | None = None) -> GitIgnored:
    def keys(paths):
        return frozenset(_parts(path) for path in paths)

    return GitIgnored(keys(files), keys(dirs), keys(tracked), root)


def test_a_path_git_does_not_name_counts_whatever_its_spelling() -> None:
    """A case-only rename of a tracked file or folder (git lists Lib/page.html, the
    disk holds lib/page.html) is not named as ignored, so it counts (9843781a read
    "unlisted" as ignored and dropped it)."""
    listing = _listing(dirs=("public",))

    assert not listing.covers_file(("lib", "page.html"))
    assert not listing.covers_directory(("lib",))
    assert not listing.covers_file(("guide.instructions.md",))


def test_a_path_git_names_as_ignored_is_covered() -> None:
    listing = _listing(files=("notes.log",), dirs=("public", "src/gen"))

    assert listing.covers_file(("public", "index.html"))
    assert listing.covers_directory(("public", "deep"))
    assert listing.covers_file(("src", "gen", "a.py"))
    assert listing.covers_file(("notes.log",))
    assert not listing.covers_directory(("src",))


def test_a_tracked_file_an_ignore_rule_matches_is_never_covered() -> None:
    """git lists it with a tracked tag (``-c -i``): tracked wins."""
    listing = _listing(files=("build.log",), tracked=("build.log",))

    assert not listing.covers_file(("build.log",))


def test_a_case_twin_git_does_not_name_counts_beside_an_ignored_one() -> None:
    """Case-sensitive checkout: git names Lib/gen/ as ignored; lib/gen/b.go counts."""
    listing = _listing(dirs=("Lib/gen",))

    assert not listing.covers_file(("lib", "gen", "b.go"))
    assert listing.covers_file(("Lib", "gen", "gen.go"))


_ROOTS = ("tmp", "windows", "posix")


def _root(kind: str, tmp_path: Path) -> PurePath:
    """The identity check only joins and ``lstat``s, so pure roots show each OS's
    path rules on any host: Windows ``Path`` equality ignores case, POSIX does not."""
    return {
        "tmp": tmp_path,
        "windows": PureWindowsPath(r"C:\proj"),
        "posix": PurePosixPath("/proj"),
    }[kind]


def _disk(monkeypatch, root: PurePath, entries: dict[str, tuple[int, int]]) -> list[str]:
    """``lstat`` answers ``(st_dev, st_ino)`` for the relative names in *entries* under
    *root* and raises for any other name there; returns the paths asked, as strings.
    Never a set of, or ``==`` on, paths: Windows would fold ``lib/x`` and ``LIB/X``."""
    asked: list[str] = []
    spelled = {str(root / name): ids for name, ids in entries.items()}
    real = os.lstat
    prefix = str(root)

    def lstat(path, *args, **kwargs):
        if not str(path).startswith(prefix):
            return real(path, *args, **kwargs)
        asked.append(str(path))
        if str(path) not in spelled:
            raise FileNotFoundError(str(path))
        dev, ino = spelled[str(path)]
        return SimpleNamespace(st_dev=dev, st_ino=ino)

    monkeypatch.setattr(os, "lstat", lstat)
    return asked


_ON_DISK = f"{_NFD}/generated/a.go"
_AS_LISTED = f"{_NFC}/generated/a.go"
_FORMS = {
    "same-entry": ({_ON_DISK: (1, 7), _AS_LISTED: (1, 7)}, True),
    "real-twin": ({_ON_DISK: (1, 7), _AS_LISTED: (1, 8)}, False),
    "missing": ({_ON_DISK: (1, 7)}, False),
    "inode-0": ({_ON_DISK: (1, 0), _AS_LISTED: (1, 0)}, False),
}


@pytest.mark.parametrize("kind", _ROOTS)
@pytest.mark.parametrize("branch", sorted(_FORMS))
def test_a_decomposed_name_matches_git_precomposed_only_for_the_same_entry(
    monkeypatch, tmp_path: Path, kind: str, branch: str
) -> None:
    """git (macOS) names the precomposed cafe/generated/ as ignored while the disk
    walk yields the decomposed name: covered only when both are one entry."""
    root = _root(kind, tmp_path)
    entries, same = _FORMS[branch]
    asked = _disk(monkeypatch, root, entries)
    listing = _listing(dirs=(f"{_NFC}/generated",), root=root)

    assert listing.covers_file((_NFD, "generated", "a.go")) is same
    assert asked[:1] == [str(root / _ON_DISK)]


@pytest.mark.parametrize("kind", _ROOTS)
def test_the_identity_check_costs_nothing_for_names_already_listed_or_not_hit(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    root = _root(kind, tmp_path)
    asked = _disk(monkeypatch, root, {})
    listing = _listing(dirs=(f"{_NFC}/generated", "public"), root=root)

    assert listing.covers_file((_NFC, "generated", "a.go"))
    assert listing.covers_file(("public", "x.html"))
    assert not listing.covers_file((_NFD, "src", "a.go"))
    assert not listing.covers_file(("src", "a.go"))
    assert asked == []


@pytest.mark.parametrize("kind", _ROOTS)
@pytest.mark.parametrize(
    ("ids", "covered"), [((1, 7), False), ((1, 8), True)], ids=["same", "twin"]
)
def test_an_ignored_folder_never_covers_a_file_tracked_in_another_case(
    monkeypatch, tmp_path: Path, kind: str, ids, covered: bool
) -> None:
    """Case-insensitive disk, core.ignorecase off: git calls lib/ ignored while the index
    holds Lib/p.md. When both spellings are one entry the file and its folder count;
    a real twin (another inode) stays covered."""
    root = _root(kind, tmp_path)
    _disk(
        monkeypatch,
        root,
        {"lib/p.md": (1, 7), "Lib/p.md": ids, "lib": (1, 3), "Lib": (1, ids[1] - 4)},
    )
    listing = GitIgnored(
        frozenset(), frozenset({("lib",)}), frozenset(), root, {("lib", "p.md"): ("Lib", "p.md")}
    )

    assert listing.covers_file(("lib", "p.md")) is covered
    assert listing.covers_directory(("lib",)) is covered
    assert listing.covers_file(("lib", "gen.md"))
