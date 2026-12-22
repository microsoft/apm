"""Git's listing and compile's paths agree whatever the file system (#7446 review).

PROMISE: a file git tracks or would add is never treated as ignored and untracked,
and no entry git lists under its own spelling is hidden by another entry's ignore
rule. A spelling form (Unicode NFC, case) is normalised only where the checkout's file
system aliases it, proved by the same (st_dev, st_ino); a key under which git lists two
spellings stays exact, so real twins stay apart.
OWNER: apm_cli.compilation.git_ignored.GitIgnored
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from apm_cli.compilation.git_ignored import (
    GitIgnored,
    Spelling,
    _aliases,
    _other_case,
    _other_form,
    _parts,
    _same_entry,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_NFC = unicodedata.normalize("NFC", "caf\u00e9")
_NFD = unicodedata.normalize("NFD", "caf\u00e9")


def _listing(
    tracked=(), other_dirs=(), ignored_files=(), ignored_dirs=(), *, nfc=False, fold=False
) -> GitIgnored:
    listed = frozenset((*tracked, *other_dirs, *ignored_files, *ignored_dirs))
    spelling = Spelling(nfc, fold).with_ambiguous(listed)
    kept = frozenset(spelling.key(_parts(path)) for path in tracked)
    others = frozenset(spelling.key(_parts(path)) for path in other_dirs)
    dirs = {parts[:depth] for parts in kept for depth in range(1, len(parts))}
    dirs |= {parts[:depth] for parts in others for depth in range(1, len(parts) + 1)}
    return GitIgnored(
        kept,
        frozenset(dirs),
        others,
        listed=True,
        spelling=spelling,
        ignored_files=frozenset(spelling.key(_parts(path)) for path in ignored_files),
        ignored_dirs=frozenset(spelling.key(_parts(path)) for path in ignored_dirs),
    )


def test_a_tracked_file_listed_under_another_case_is_not_ignored() -> None:
    listing = _listing((".apm/instructions/Guide.instructions.md", "Src/a.py"), nfc=True, fold=True)

    assert not listing.covers_file((".apm", "instructions", "guide.instructions.md"))
    assert not listing.covers_directory(("src",))


def test_a_file_git_does_not_list_is_still_ignored() -> None:
    listing = _listing((".apm/instructions/Guide.instructions.md",), nfc=True, fold=True)

    assert listing.covers_file(("public", "index.html"))
    assert listing.covers_directory(("public",))


def test_a_tracked_file_wins_over_an_ignored_file_folded_to_the_same_path() -> None:
    listing = _listing(
        ("public/x.html",), ("Public",), ("Public/x.html",), ("Public",), nfc=True, fold=True
    )

    assert not listing.covers_file(("public", "x.html"))
    assert not listing.covers_directory(("public",))


def test_case_twins_stay_apart_on_a_case_sensitive_checkout() -> None:
    """lib/ and Lib/ both untracked, Lib/public/ ignored: lib/public/app.py counts, and
    the ignored Lib/ content does not; a tracked lib/page.html counts, its ignored twin
    Lib/page.html does not."""
    listing = _listing(("lib/page.html",), ("lib", "Lib"), ("Lib/page.html",), ("Lib/public",))

    assert not listing.covers_file(("lib", "public", "app.py"))
    assert not listing.covers_directory(("lib", "public"))
    assert not listing.covers_file(("lib", "page.html"))
    assert listing.covers_file(("Lib", "page.html"))
    assert listing.covers_directory(("Lib", "public"))


def test_case_twins_git_lists_stay_apart_even_when_the_root_folds() -> None:
    """A case-sensitive folder inside a folding root: git lists lib/ and Lib/, so the
    fold never merges them and the ignored Lib/gen/ never hides lib/gen/b.go."""
    listing = _listing((), ("lib", "Lib"), (), ("Lib/gen",), nfc=True, fold=True)

    assert not listing.covers_file(("lib", "gen", "b.go"))
    assert listing.covers_file(("Lib", "gen", "gen.go"))


def test_unicode_twins_stay_apart_on_a_normalisation_sensitive_checkout() -> None:
    """NFC and NFD cafe/ are two folders (Linux): only the NFD one's generated/ is
    ignored, so the NFC generated/app.py counts."""
    listing = _listing((), (_NFC, _NFD), (), (f"{_NFD}/generated",))

    assert not listing.covers_file((_NFC, "generated", "app.py"))
    assert listing.covers_file((_NFD, "generated", "gen.py"))


def test_unicode_twins_git_lists_stay_apart_even_when_the_root_aliases_forms() -> None:
    listing = _listing((), (_NFC, _NFD), (), (f"{_NFD}/generated",), nfc=True)

    assert not listing.covers_file((_NFC, "generated", "app.py"))
    assert listing.covers_file((_NFD, "generated", "gen.py"))


def test_a_tracked_name_stored_decomposed_matches_when_the_root_aliases_forms() -> None:
    """macOS: git lists the precomposed name, the disk walk yields the decomposed one."""
    listing = _listing((f"{_NFC}.instructions.md",), nfc=True)

    assert not listing.covers_file((f"{_NFD}.instructions.md",))


_ROOTS = ("tmp", "windows", "posix")


def _root(kind: str, tmp_path: Path) -> PurePath:
    """The probe only joins and ``lstat``s, so pure roots show each OS's path rules
    on any host: Windows ``Path`` equality ignores case, POSIX does not."""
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


_CASE = ("lib/page.html", "LIB/PAGE.HTML")
_FORM = (f"{_NFC}/x.md", f"{_NFD}/x.md")
_BRANCHES = {
    "alias": ({0: (1, 7), 1: (1, 7)}, True, 2),
    "missing-variant": ({0: (1, 7)}, False, 2),
    "real-twin": ({0: (1, 7), 1: (1, 8)}, False, 2),
    "fat-st_ino-0": ({0: (1, 0), 1: (1, 0)}, False, 2),
    "missing-path": ({}, False, 1),
}


@pytest.mark.parametrize("kind", _ROOTS)
@pytest.mark.parametrize("branch", sorted(_BRANCHES))
@pytest.mark.parametrize(
    ("form", "names", "variant"),
    [("case", _CASE, _other_case), ("unicode", _FORM, _other_form)],
)
def test_the_probe_normalises_a_form_only_for_the_very_same_entry(
    monkeypatch, tmp_path: Path, kind: str, branch: str, form: str, names, variant
) -> None:
    root = _root(kind, tmp_path)
    present, aliased, calls = _BRANCHES[branch]
    asked = _disk(monkeypatch, root, {names[index]: ids for index, ids in present.items()})

    assert _same_entry(root, frozenset({names[0], "1/2"}), variant) is aliased
    assert asked == [str(root / name) for name in names][:calls], form


@pytest.mark.parametrize("kind", _ROOTS)
def test_the_probe_keeps_exact_spelling_with_no_candidate(
    monkeypatch, tmp_path: Path, kind
) -> None:
    root = _root(kind, tmp_path)
    asked = _disk(monkeypatch, root, {"1/2": (1, 7)})

    assert _aliases(root, frozenset({"1/2", "-/_"})) == Spelling()
    assert asked == []


@pytest.mark.parametrize("kind", _ROOTS)
def test_the_probe_costs_at_most_four_lstat_per_compile(monkeypatch, tmp_path: Path, kind) -> None:
    root = _root(kind, tmp_path)
    entries = {
        _CASE[0]: (1, 7),
        _CASE[1]: (1, 7),
        _FORM[0]: (1, 9),
        _FORM[1]: (1, 9),
        f"{_NFC}/{_NFC}.md": (1, 3),
    }
    asked = _disk(monkeypatch, root, entries)

    assert _aliases(root, frozenset(entries)) == Spelling(nfc=True, fold=True)
    assert len(asked) == 4
