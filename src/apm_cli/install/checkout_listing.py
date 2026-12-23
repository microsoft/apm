"""The compile's ``git ls-files`` questions, each answered by one batched call (#7446).

Compile asks git two things. Which files git ignores and does not track (placement
skips them): :func:`ignored_listing` runs
``git ls-files -z -t -c -o -i --exclude-standard --directory``, whose ``?`` entries
are the ignored untracked files and folders (a wholly ignored folder comes back as
one ``dir/`` entry; git never collapses a folder that holds a tracked file) and whose
other tags are tracked files an ignore rule matches (tracked wins). Which harness
paths git tracks (personal detection): :func:`checkout_listing` runs
``git ls-files -z -t -c -o --exclude-standard --directory``.

A command opts in with :func:`share_checkout_listing`; both listings are then kept
for the invocation, so :func:`apm_cli.install.overlay_state.tracked_paths` answers
from it instead of spawning its own. Without that opt-in (install) nothing changes.
``--watch`` calls :func:`forget_checkout_listing` before each rebuild.

cost: one spawn per question asked, at most two per compile: placement's ignored
listing, and the tracked listing personal detection (or, on a case-insensitive disk,
the case check in :mod:`apm_cli.compilation.git_ignored`) asks.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_MEMO = "checkout-listing"
_SHARED = "shared"


@dataclass(frozen=True)
class IgnoredListing:
    """Project-relative POSIX paths git names as ignored: untracked files, untracked
    folders (no trailing slash), and tracked files an ignore rule matches."""

    files: frozenset[str]
    dirs: frozenset[str]
    tracked: frozenset[str]


class ListingUnknownError(Exception):
    """Git could not list the checkout: never read as "nothing tracked"."""


@dataclass(frozen=True)
class CheckoutListing:
    """Project-relative POSIX paths: tracked files, untracked unignored files and folders."""

    tracked: frozenset[str]
    other_files: frozenset[str]
    other_dirs: frozenset[str]


def share_checkout_listing() -> None:
    """Keep this invocation's listing for every reader (a compile, one listing)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo is not None:
        memo[_SHARED] = True


def forget_checkout_listing() -> None:
    """Drop the kept listing: the next reader lists the checkout again (a watch rebuild)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo is not None:
        for key in [key for key in memo if key != _SHARED]:
            del memo[key]


def _list(root: Path) -> CheckoutListing | None:
    from apm_cli.install.overlay_state import git_run

    done = git_run(root, "ls-files", "-z", "-t", "-c", "-o", "--exclude-standard", "--directory")
    if done is None:
        raise ListingUnknownError("git could not run")
    if done.returncode != 0:
        if b"not a git repository" in done.stderr:
            return None
        raise ListingUnknownError(f"git ls-files exited {done.returncode}")
    tracked: set[str] = set()
    other_files: set[str] = set()
    other_dirs: set[str] = set()
    for raw in done.stdout.split(b"\0"):
        tag, _, path = raw.decode("utf-8", "surrogateescape").partition(" ")
        if not path:
            continue
        if tag != "?":
            tracked.add(path)
        elif path.endswith("/"):
            other_dirs.add(path.rstrip("/"))
        else:
            other_files.add(path)
    return CheckoutListing(frozenset(tracked), frozenset(other_files), frozenset(other_dirs))


def checkout_listing(root: Path) -> CheckoutListing | None:
    """The listing of *root*; ``None`` outside git. Raises :class:`ListingUnknownError`
    when git cannot answer. Kept for the invocation once a command shares it."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    shared = memo is not None and memo.get(_SHARED, False)
    key = os.path.abspath(root)  # no syscall: the listing is keyed, never resolved
    if shared and key in memo:
        return memo[key]
    listing = _list(root)
    if shared:
        memo[key] = listing
    return listing


def shared_tracked(root: Path) -> frozenset[str] | None:
    """The tracked paths under *root* when this command shares its listing, else ``None``
    (the caller lists what it wants). Raises :class:`ListingUnknownError` as above."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo is None or not memo.get(_SHARED, False):
        return None
    listing = checkout_listing(root)
    return frozenset() if listing is None else listing.tracked


def _list_ignored(root: Path) -> IgnoredListing | None:
    from apm_cli.install.overlay_state import git_run

    done = git_run(
        root, "ls-files", "-z", "-t", "-c", "-o", "-i", "--exclude-standard", "--directory"
    )
    if done is None:
        raise ListingUnknownError("git could not run")
    if done.returncode != 0:
        if b"not a git repository" in done.stderr:
            return None
        raise ListingUnknownError(f"git ls-files exited {done.returncode}")
    files: set[str] = set()
    dirs: set[str] = set()
    tracked: set[str] = set()
    for raw in done.stdout.split(b"\0"):
        tag, _, path = raw.decode("utf-8", "surrogateescape").partition(" ")
        if not path:
            continue
        if tag != "?":
            tracked.add(path)
        elif path.endswith("/"):
            dirs.add(path.rstrip("/"))
        else:
            files.add(path)
    return IgnoredListing(frozenset(files), frozenset(dirs), frozenset(tracked))


def ignored_listing(root: Path) -> IgnoredListing | None:
    """What git names as ignored under *root*; ``None`` outside git. Raises
    :class:`ListingUnknownError` when git cannot answer. Kept for the invocation once
    a command shares its listings."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    shared = memo is not None and memo.get(_SHARED, False)
    key = ("ignored", os.path.abspath(root))  # no syscall: keyed, never resolved
    if shared and key in memo:
        return memo[key]
    listing = _list_ignored(root)
    if shared:
        memo[key] = listing
    return listing
