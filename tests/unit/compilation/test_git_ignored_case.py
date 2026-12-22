"""Git's listing and compile's paths agree whatever the case (#7446 review).

PROMISE: a file git tracks is never treated as ignored and untracked. On a
case-insensitive checkout a case-only rename leaves git listing the tracked file
under its old case while discovery sees the new one; the lookup folds case, so the
file still counts (main compiled it; 0f148bfa dropped it silently).
OWNER: apm_cli.compilation.git_ignored.GitIgnored
"""

from __future__ import annotations

import pytest

from apm_cli.compilation.git_ignored import GitIgnored, _parts

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


def _listed(*tracked: str) -> GitIgnored:
    kept = frozenset(_parts(path) for path in tracked)
    dirs = frozenset(parts[:depth] for parts in kept for depth in range(1, len(parts)))
    return GitIgnored(kept, dirs, frozenset(), listed=True)


def test_a_tracked_file_listed_under_another_case_is_not_ignored() -> None:
    listing = _listed(".apm/instructions/Guide.instructions.md", "Src/a.py")

    assert not listing.covers_file((".apm", "instructions", "guide.instructions.md"))
    assert not listing.covers_directory(("src",))


def test_a_file_git_does_not_list_is_still_ignored() -> None:
    listing = _listed(".apm/instructions/Guide.instructions.md")

    assert listing.covers_file(("public", "index.html"))
    assert listing.covers_directory(("public",))


def test_a_tracked_file_wins_over_an_ignored_file_folded_to_the_same_path() -> None:
    """Case-sensitive checkout: tracked public/x.html beside an untracked Public/ that
    holds an ignored x.html; both fold to public/x.html, and the tracked file counts."""
    kept = frozenset({_parts("public/x.html")})
    listing = GitIgnored(
        kept,
        frozenset({_parts("public")}),
        frozenset({_parts("Public")}),
        listed=True,
        ignored_files=frozenset({_parts("Public/x.html")}),
        ignored_dirs=frozenset({_parts("Public")}),
    )

    assert not listing.covers_file(("public", "x.html"))
    assert not listing.covers_directory(("public",))


def test_an_ignored_path_colliding_with_another_spelling_is_kept() -> None:
    """Case-sensitive checkout, lib/ and Lib/ both untracked, Lib/public/ ignored: the
    folded Lib/public/ would cover lib/public/, so the ambiguous entry is dropped."""
    from apm_cli.compilation.git_ignored import _unambiguous

    ignored = frozenset({"Lib/public/", "other/gen/"})

    kept = _unambiguous(ignored, frozenset({"lib", "Lib", "other"}))

    assert kept == frozenset({"other/gen/"})
    assert _unambiguous(ignored, frozenset({"Lib", "other"})) == ignored
