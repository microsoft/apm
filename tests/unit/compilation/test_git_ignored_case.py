"""Compile leaves a path out only when git names it as ignored (#7446 review).

PROMISE: a path is excluded from placement only when git's own ignored listing names
its exact spelling, or an exact parent folder, and no tracked file could be that path
or lie inside it under any case, accent or compatibility folding. In any doubt the
path counts, as in 1.0.0; a tracked file is never excluded.
OWNER: apm_cli.compilation.git_ignored.GitIgnored
"""

from __future__ import annotations

import unicodedata

import pytest

from apm_cli.compilation.git_ignored import GitIgnored, _from_listings, _loose

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_NFC = unicodedata.normalize("NFC", "caf\u00e9")
_NFD = unicodedata.normalize("NFD", "caf\u00e9")


def _listing(files=(), dirs=(), tracked=()) -> GitIgnored:
    return _from_listings(frozenset(files), frozenset(dirs), frozenset(tracked))


def test_a_path_git_does_not_name_counts_whatever_its_spelling() -> None:
    """A case-only rename of a tracked file or folder (git lists Lib/page.html, the
    disk holds lib/page.html) is not named as ignored, so it counts (9843781a read
    "unlisted" as ignored and dropped it)."""
    listing = _listing(dirs=("public",), tracked=("Lib/page.html",))

    assert not listing.covers_file(("lib", "page.html"))
    assert not listing.covers_directory(("lib",))


def test_a_path_git_names_as_ignored_in_its_exact_spelling_is_covered() -> None:
    listing = _listing(files=("notes.log",), dirs=("public", "src/gen"), tracked=("src/a.py",))

    assert listing.covers_file(("public", "index.html"))
    assert listing.covers_directory(("public", "deep"))
    assert listing.covers_file(("src", "gen", "a.py"))
    assert listing.covers_file(("notes.log",))
    assert not listing.covers_directory(("src",))


def test_only_the_exact_spelling_git_names_is_covered() -> None:
    """No case or Unicode retry: an NFD spelling of an ignored NFC folder counts, as
    in 1.0.0 (the accepted limit)."""
    listing = _listing(dirs=(f"{_NFC}/generated", "Lib/gen"))

    assert listing.covers_file((_NFC, "generated", "a.go"))
    assert not listing.covers_file((_NFD, "generated", "a.go"))
    assert not listing.covers_file(("lib", "gen", "b.go"))


@pytest.mark.parametrize(
    ("tracked", "ignored", "path"),
    [
        ("Lib/p.md", "lib", ("lib", "p.md")),
        ("docs/Gen.md", "docs/gen.md", ("docs", "gen.md")),
        ("Caf\u00e9/p.md", "caf\u00e9", ("caf\u00e9", "p.md")),
        (f"{_NFD}/Lib/p.md", f"{_NFC}/lib", (_NFC, "lib", "p.md")),
        ("DIR/p.md", "d\u0131r", ("d\u0131r", "p.md")),
        ("\ufb01le.md", "file.md", ("file.md",)),
    ],
    ids=["case", "file-case", "accented-case", "nfd-parent-case", "dotless-i", "ligature"],
)
def test_an_ignored_name_a_tracked_file_could_be_never_covers_it(tracked, ignored, path) -> None:
    """A tracked file git may list under another case, accent or compatibility form:
    the ignored name is a doubt, so the file and its folder count."""
    listing = _listing(files=(ignored,), dirs=(ignored,), tracked=(tracked,))

    assert not listing.covers_file(path)
    assert not listing.covers_directory(path[:-1]) or len(path) == 1


def test_an_untracked_file_beside_a_tracked_one_in_an_ignored_folder_stays_out() -> None:
    """The doubt covers the tracked file's own path and its folders, not its siblings."""
    listing = _listing(dirs=("lib",), tracked=("Lib/p.md",))

    assert not listing.covers_file(("lib", "p.md"))
    assert listing.covers_file(("lib", "gen.md"))
    assert not listing.covers_directory(("lib",))


def test_the_loose_fold_takes_every_spelling_a_file_system_may_alias() -> None:
    assert _loose(("Caf\u00e9",)) == _loose((_NFD.upper(),)) == _loose(("cafe",))
    assert _loose(("\u0130stanbul",)) == _loose(("istanbul",)) == _loose(("\u0131stanbul",))
    assert _loose(("Stra\u00dfe",)) == _loose(("STRASSE",))
    assert _loose(("\ufb01le",)) == _loose(("file",))
