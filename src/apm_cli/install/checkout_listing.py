"""One ``git ls-files`` per compile for every question it asks of the checkout (#7446).

Compile asks git two things: which files git ignores and does not track
(placement skips them) and which harness paths git tracks (personal detection).
``git ls-files -z -t -c -o --exclude-standard --directory`` answers both: tag ``?``
marks an untracked file git does not ignore (a wholly untracked folder comes back
as one ``dir/`` entry); every other tag is a tracked file. A path the project
holds that git lists neither way is ignored and untracked.

When ``--directory`` collapses an untracked folder (``? dir/``), one more batched
``git ls-files -o -i`` over those folders names the ignored paths inside them.

A command opts in with :func:`share_checkout_listing`; the listing is then kept
for the invocation, so :func:`apm_cli.install.overlay_state.tracked_paths` answers
from it instead of spawning its own. Without that opt-in (install) nothing changes.
``--watch`` calls :func:`forget_checkout_listing` before each rebuild.

cost: one spawn per compile (two when untracked folders exist); its output is every
tracked path under the project.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_MEMO = "checkout-listing"
_SHARED = "shared"


class ListingUnknownError(Exception):
    """Git could not list the checkout: never read as "nothing tracked"."""


@dataclass(frozen=True)
class CheckoutListing:
    """Project-relative POSIX paths: tracked files, untracked unignored files and folders."""

    tracked: frozenset[str]
    other_files: frozenset[str]
    other_dirs: frozenset[str]
    # Ignored paths inside the collapsed ``other_dirs`` (a folder ends with ``/``).
    ignored_in_other: frozenset[str] = frozenset()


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
    ignored: frozenset[str] = frozenset()
    if other_dirs and "." not in other_dirs:
        ignored = _ignored_under(root, sorted(other_dirs))
    return CheckoutListing(
        frozenset(tracked), frozenset(other_files), frozenset(other_dirs), ignored
    )


def _ignored_under(root: Path, folders: list[str]) -> frozenset[str]:
    """The ignored paths inside untracked folders ``--directory`` collapsed: one batched
    call, made only when the listing has such folders (#7446 review)."""
    from apm_cli.install.overlay_state import git_run

    done = git_run(
        root,
        "ls-files",
        "-z",
        "-o",
        "-i",
        "--exclude-standard",
        "--directory",
        "--",
        *(f"{folder}/" for folder in folders),
    )
    if done is None or done.returncode != 0:
        raise ListingUnknownError("git could not list ignored paths")
    entries = done.stdout.decode("utf-8", "surrogateescape").split("\0")
    return frozenset(entry for entry in entries if entry)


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
