"""Ref names that differ only in case, and the refspecs built from them (#6015).

The names come from the remote's listing, so a hostile remote must not be able
to steer the refspecs Git reads from stdin, and no error leaks a secret.
"""

from __future__ import annotations

import subprocess

import pytest

from apm_cli.cache.commit_reachability import (
    _exact_name_refspecs,
    _git_error_cause,
    case_colliding_names,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-git-ref-freshness")]

_A = "a" * 40
_B = "b" * 40


@pytest.mark.parametrize(
    ("names", "colliding"),
    [
        (["refs/heads/main", "refs/heads/dev", "refs/tags/v1"], False),
        (["refs/heads/nwparker/UX-2", "refs/heads/nwparker/ux-2"], True),
        (["refs/tags/Release", "refs/tags/release"], True),
        (["refs/heads/Foo/bar", "refs/heads/foo/Bar"], True),
        (["refs/heads/foo", "refs/heads/Foo/bar"], True),
        (["refs/heads/\u00c4", "refs/heads/\u00e4"], True),
        (["refs/heads/caf\u00e9", "refs/heads/cafe\u0301"], True),
        (["refs/heads/release", "refs/tags/release"], False),
    ],
    ids=[
        "distinct",
        "branch-case",
        "tag-case",
        "nested",
        "file-beside-directory",
        "unicode-case",
        "unicode-normalization",
        "branch-and-tag",
    ],
)
def test_case_colliding_names_follows_a_case_insensitive_filesystem(
    names: list[str], colliding: bool
) -> None:
    assert case_colliding_names(names) is colliding


@pytest.mark.parametrize(
    "hostile",
    [
        "refs/heads/a\n+refs/heads/x:refs/heads/x",
        "refs/heads/a\r",
        "refs/heads/-x",
        "refs/heads/a/-b",
        "refs/heads/a:refs/heads/b",
        "refs/heads/a b",
        "refs/heads/a\tb",
        "refs/heads/a..b",
        "refs/heads/a*",
        "refs/heads/x.lock",
        "refs/heads/.hidden",
        "refs/heads/",
    ],
)
def test_a_hostile_ref_name_never_reaches_the_refspecs(hostile: str) -> None:
    named = _exact_name_refspecs([(_A, "refs/heads/nwparker/UX-2"), (_B, hostile)])

    assert [name for name, _commit in named.values()] == ["refs/heads/nwparker/UX-2"]
    feed = "".join(f"+{name}:{local}\n" for local, (name, _c) in named.items())
    assert feed.count("\n") == 1 and ":" in feed and feed.startswith("+refs/heads/")
    for local in named:
        assert local.startswith("refs/apm-reach/") and len(local) == len("refs/apm-reach/") + 64


def test_a_non_commit_listing_entry_never_reaches_the_refspecs() -> None:
    named = _exact_name_refspecs([("--upload-pack=x", "refs/heads/a"), (_A, "refs/heads/b")])

    assert [name for name, _commit in named.values()] == ["refs/heads/b"]


def test_a_tag_is_compared_by_the_commit_it_names() -> None:
    named = _exact_name_refspecs(
        [(_A, "refs/tags/Release"), (_B, "refs/tags/Release^{}"), (_A, "refs/tags/release")]
    )

    assert sorted(named.values()) == [("refs/tags/Release", _B), ("refs/tags/release", _A)]


def test_the_git_error_is_named_without_its_credentials() -> None:
    failure = subprocess.CalledProcessError(
        128,
        ["git", "fetch"],
        stderr=(
            "warning: noise\n"
            "fatal: unable to access 'https://x-access-token:ghp_SENTINEL6015abc@example.com/o/r.git/': "
            "Could not resolve host: example.com\n"
        ),
    )

    message = _git_error_cause("c" * 40, "https://example.com/o/r.git", failure)

    assert message is not None
    assert "git failed: fatal: unable to access" in message
    assert "Could not resolve host: example.com" in message
    assert "ghp_SENTINEL6015abc" not in message
    assert "warning: noise" not in message
    assert message.isascii()


def test_a_git_failure_with_no_explanation_keeps_the_network_message() -> None:
    failure = subprocess.CalledProcessError(128, ["git", "fetch"], stderr="warning: x\n")

    assert _git_error_cause("c" * 40, "https://example.com/o/r.git", failure) is None
