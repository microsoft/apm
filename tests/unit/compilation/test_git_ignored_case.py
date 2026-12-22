"""Git's listing and compile's paths agree whatever the file system (#7446 review).

PROMISE: a file git tracks or would add is never treated as ignored and untracked,
and an ignored path never counts. On a case-insensitive checkout git may list a file
under another case or Unicode form than the disk's, so both sides fold (NFC +
casefold); on a case-sensitive checkout git's spelling is the disk's, so they match
exactly and case-twins stay apart.
OWNER: apm_cli.compilation.git_ignored.GitIgnored
"""

from __future__ import annotations

import os
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

import pytest

from apm_cli.compilation.git_ignored import GitIgnored, _folding, _parts

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


def _listing(
    tracked=(), other_dirs=(), ignored_files=(), ignored_dirs=(), *, fold: bool
) -> GitIgnored:
    kept = frozenset(_parts(path, fold) for path in tracked)
    others = frozenset(_parts(path, fold) for path in other_dirs)
    dirs = {parts[:depth] for parts in kept for depth in range(1, len(parts))}
    dirs |= {parts[:depth] for parts in others for depth in range(1, len(parts) + 1)}
    return GitIgnored(
        kept,
        frozenset(dirs),
        others,
        listed=True,
        fold=fold,
        ignored_files=frozenset(_parts(path, fold) for path in ignored_files),
        ignored_dirs=frozenset(_parts(path, fold) for path in ignored_dirs),
    )


def test_a_tracked_file_listed_under_another_case_is_not_ignored() -> None:
    listing = _listing((".apm/instructions/Guide.instructions.md", "Src/a.py"), fold=True)

    assert not listing.covers_file((".apm", "instructions", "guide.instructions.md"))
    assert not listing.covers_directory(("src",))


def test_a_file_git_does_not_list_is_still_ignored() -> None:
    listing = _listing((".apm/instructions/Guide.instructions.md",), fold=True)

    assert listing.covers_file(("public", "index.html"))
    assert listing.covers_directory(("public",))


def test_a_tracked_file_wins_over_an_ignored_file_folded_to_the_same_path() -> None:
    listing = _listing(("public/x.html",), ("Public",), ("Public/x.html",), ("Public",), fold=True)

    assert not listing.covers_file(("public", "x.html"))
    assert not listing.covers_directory(("public",))


def test_case_twins_stay_apart_on_a_case_sensitive_checkout() -> None:
    """lib/ and Lib/ both untracked, Lib/public/ ignored: lib/public/app.py counts, and
    the ignored Lib/ content does not; a tracked lib/page.html counts, its ignored twin
    Lib/page.html does not."""
    listing = _listing(
        ("lib/page.html",), ("lib", "Lib"), ("Lib/page.html",), ("Lib/public",), fold=False
    )

    assert not listing.covers_file(("lib", "public", "app.py"))
    assert not listing.covers_directory(("lib", "public"))
    assert not listing.covers_file(("lib", "page.html"))
    assert listing.covers_file(("Lib", "page.html"))
    assert listing.covers_directory(("Lib", "public"))


_ROOTS = ("tmp", "windows", "posix")


def _root(kind: str, tmp_path: Path) -> PurePath:
    """The probe only joins and ``lstat``s, so pure roots show each OS's path rules
    on any host: Windows ``Path`` equality ignores case, POSIX does not."""
    return {
        "tmp": tmp_path,
        "windows": PureWindowsPath(r"C:\proj"),
        "posix": PurePosixPath("/proj"),
    }[kind]


def _disk(monkeypatch, root: PurePath, *present: str) -> list[str]:
    """The checkout answers ``lstat`` only for the relative names *present* under
    *root*; returns the paths asked, as strings. Never a set of, or ``==`` on, paths:
    Windows would fold ``lib/x`` and ``LIB/X`` into one."""
    asked: list[str] = []
    spelled = {str(root / name) for name in present}

    def lexists(path) -> bool:
        asked.append(str(path))
        return str(path) in spelled

    monkeypatch.setattr(os.path, "lexists", lexists)
    return asked


@pytest.mark.parametrize("kind", _ROOTS)
def test_the_probe_folds_when_the_project_root_finds_a_path_under_another_case(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    root = _root(kind, tmp_path)
    asked = _disk(monkeypatch, root, "lib/page.html", "LIB/PAGE.HTML")

    assert _folding(root, frozenset({"lib/page.html", "src/a.py"})) is True
    assert asked == [str(root / "lib/page.html"), str(root / "LIB/PAGE.HTML")]


@pytest.mark.parametrize("kind", _ROOTS)
def test_the_probe_keeps_exact_spelling_when_the_project_root_is_case_sensitive(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    root = _root(kind, tmp_path)
    asked = _disk(monkeypatch, root, "lib/page.html")

    assert _folding(root, frozenset({"lib/page.html", "src/a.py"})) is False
    assert asked == [str(root / "lib/page.html"), str(root / "LIB/PAGE.HTML")]


@pytest.mark.parametrize("kind", _ROOTS)
def test_the_probe_defaults_to_exact_spelling_when_no_listed_path_is_on_disk(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    root = _root(kind, tmp_path)
    asked = _disk(monkeypatch, root)

    assert _folding(root, frozenset({"gone.txt", "1/2"})) is False
    assert asked == [str(root / "gone.txt")]
