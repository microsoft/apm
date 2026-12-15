"""Cleanup's symlink outcomes: link refusals, linked directories and released links.

Moved out of ``integration/cleanup.py`` unchanged to keep it within the module
budget; ``cleanup`` re-exports these names.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.remediation import KEPT_DELETE_MANUALLY, kept_note

if TYPE_CHECKING:
    from apm_cli.integration.cleanup import CleanupResult


_LINK_REFUSAL = "Refusing deployment through a symlinked path component: "


def refused_link(exc: BaseException) -> str | None:
    """The symlinked component a link refusal names, relative to its root, else None."""
    link = getattr(exc, "link_rel", None) or getattr(exc, "link", None)
    if isinstance(link, str) and link:
        return link
    text = str(exc)
    if not text.startswith(_LINK_REFUSAL):
        return None
    named = text[len(_LINK_REFUSAL) :].split(". ", 1)[0].rstrip(".")
    return named or None


def removal_refusal_text(exc: BaseException) -> str:
    """A link refusal raised during cleanup, worded for a removal (no double period)."""
    text = str(exc).strip()
    return text.replace("Refusing deployment through", "Refusing to remove through", 1)


def refused_link_names() -> frozenset[str]:
    """The links this command already named as refused (cleanup.name_refused_link_once)."""
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("cleanup-refused-links")
    return frozenset(named or ())


def name_refused_link_once(link_rel: str | None) -> bool:
    """Whether a refusal naming the link *link_rel* is the first in this command."""
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("cleanup-refused-links") if link_rel else None
    if named is None:
        return True
    key = link_rel.rstrip("/")
    first = key not in named
    named[key] = True
    return first


def _followed_user_dir_link(stale_target: Path) -> bool:
    """Whether a -g deployed path already known to be a link is a user-owned dir link.

    Callers reach this only after their own lstat saw a link, so ordinary paths
    pay no extra filesystem call.

    Its APM files were removed through it like any followed link (#5578); the link
    itself is the user's, so it stays and is never reported as a skipped file (B-LS2).
    """
    from apm_cli.utils.path_security import followed_user_link

    try:
        return stale_target.is_dir() and followed_user_link(stale_target)
    except OSError:
        return False


def _tracks_below(rel: str, tracked) -> bool:
    """Whether APM recorded a file below *rel* (a deployed directory, not a file)."""
    prefix = rel.replace("\\", "/").rstrip("/") + "/"
    return any(path.replace("\\", "/").startswith(prefix) for path in tracked)


def _dir_link_outcome(
    target: Path, rel: str, recorded_hashes, result: CleanupResult, diagnostics, dep_key: str
) -> Callable[[], None] | None:
    """The outcome of a stale path already known to be a link to a deployed directory."""
    if _tracks_below(rel, recorded_hashes) or target.is_dir():
        return _linked_outcome(target, rel, result, diagnostics, dep_key)
    return None


def _linked_outcome(
    target: Path, rel: str, result: CleanupResult, diagnostics, dep_key: str
) -> Callable[[], None]:
    """A deployed directory now a link: -g follows a user-owned one, else it is refused.

    The target is already known to be a link, so no extra filesystem call is paid
    on ordinary paths (R198). A refusal leaves APM files behind: named once, failed.
    """
    if result.user_scope and _followed_user_dir_link(target):
        return lambda: _release_followed_link(result, diagnostics, rel, dep_key)
    return lambda: _refuse_linked_dir(result, diagnostics, rel, dep_key)


def _refuse_linked_dir(result: CleanupResult, diagnostics, rel: str, dep_key: str) -> None:
    """Fail a deployed directory replaced by a link APM does not remove through; name it once."""
    key = rel.rstrip("/")
    result.failed.append(rel)
    if not name_refused_link_once(key):
        return
    diagnostics.warn(
        f"Refusing to remove through a symlinked path component: {key}. "
        "Replace the link with a real directory, or delete it, then retry.",
        package=dep_key,
    )


def _release_followed_link(
    result: CleanupResult, diagnostics, stale_path: str, dep_key: str
) -> None:
    """Keep the user's linked directory; it is named after its files' outcome is known."""
    result.linked_out.append(stale_path)


def _name_released_link_once(key: str) -> bool:
    """Whether this command has not yet named the kept user-linked directory *key*."""
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("cleanup-released-links")
    if named is None:
        return True
    first = key not in named
    named[key] = True
    return first


def _pinned_links_removed_through(result: CleanupResult) -> list[str]:
    """HOME-relative user links below a harness root that a -g delete went through.

    Read from the preflight pins already held for this command, so naming them
    costs no filesystem call (R198); a harness root itself is never named.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.utils import path_security

    pins = invocation_memo("preflight-link-pins") or {}
    roots = set(path_security._USER_LINK_ROOTS.get() or ())
    home = os.path.abspath(Path.home())
    deleted = [os.path.abspath(target) for target in result.deleted_targets]
    links = []
    for link in pins:
        if link in roots or not link.startswith(home + os.sep):
            continue
        if any(path.startswith(link + os.sep) for path in deleted):
            links.append(os.path.relpath(link, home).replace(os.sep, "/"))
    return links


def _name_released_links(result: CleanupResult, diagnostics, dep_key: str) -> None:
    """Name each kept user-linked directory once, unless a delete through it was refused.

    A refused link is already named once (:func:`name_refused_link_once`) and nothing
    went through it, so no "Kept" line contradicts that refusal (B-LS2).
    """
    refused = refused_link_names()
    if result.user_scope:
        result.linked_out.extend(_pinned_links_removed_through(result))
    for stale_path in result.linked_out:
        key = stale_path.rstrip("/")
        if any(key == link or key.endswith(f"/{link}") or link.endswith(key) for link in refused):
            result.failed.append(stale_path)
            continue
        result.released.append(stale_path)
        if not _name_released_link_once(key):
            continue
        diagnostics.warn(
            kept_note(
                key,
                "it is a link you own; APM removed only its own files through it",
                KEPT_DELETE_MANUALLY,
            ),
            package=dep_key,
        )
