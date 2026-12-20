"""The -g link preflight of uninstall and prune (R-5720), moved verbatim from
``path_security`` (which re-exports it) to keep that module within its length budget.

It reads the link walk's own judgments from ``path_security`` at call time.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable
from pathlib import Path


def pin_user_links_before_changes(paths: Iterable[Path]) -> str | None:
    """Judge every link between HOME (or the configured user root outside HOME that holds
    it) and each of *paths* before a command changes anything (#7279).

    R-5720-preflight: uninstall -g removes through the user-owned links install -g
    writes through. Each link is judged once (:func:`_judged_link`); a foreign one, or
    one whose target is no longer the directory its verdict judged, returns the one
    refusal naming it. A user-owned link's target directory is opened and held for the
    command (closed by :func:`close_preflight_link_pins` at the command boundary), so every
    later delete below it lands in that directory, even if the link changes
    mid-command (``preflight_link_fd``). ``None`` when nothing is refused.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    from .path_security import (
        _DIR_FLAGS,
        _USER_LINK_ROOTS,
        _child_links,
        _foreign_link_refusal,
        _judged_link,
        _named_link,
        _opened_is,
        _within_a_root,
    )
    from .user_link_policy import preflight_region, unresolved_link_refusal

    roots = _USER_LINK_ROOTS.get()
    if not roots:
        return None
    pins = invocation_memo("preflight-link-pins")
    home = os.path.abspath(Path.home()).rstrip(os.sep) + os.sep
    seen: set[str] = set()
    listings: dict[str, tuple[frozenset[str], frozenset[str]] | None] = {}
    for path in paths:
        absolute = os.path.abspath(path)
        region = preflight_region(absolute, home, roots)
        if region is None:
            continue
        for candidate in reversed(Path(absolute).parents):
            text = str(candidate)
            if text in seen or not region(text):
                continue
            seen.add(text)
            if _within_a_root(str(candidate.parent)):
                # One scandir per parent, not one lstat per component (R-198u -g lstat bar).
                listing = _child_links(str(candidate.parent), listings)
                linked = (
                    None
                    if listing is None or candidate.name not in listing[0]
                    else (candidate.name in listing[1])
                )
            else:
                # Above every root (HOME): probe the NAMED component, never list the
                # directory, so an unrelated entry there changes nothing (#5838).
                linked = _named_link(text)
            if linked is None:
                if refusal := _unprobed_refusal(text):
                    return refusal  # unreadable, not missing: never read as absent (#7279)
                break  # missing: nothing below it to remove through
            if not linked or (pins is not None and text in pins):
                continue
            allowed, key = _judged_link(text, roots)
            if not allowed or key is None:
                return unresolved_link_refusal(candidate) or _foreign_link_refusal(candidate)
            try:
                fd = os.open(text, _DIR_FLAGS)
            except OSError:
                continue  # a file link: the path gates judge it
            if not _opened_is(fd, key):
                os.close(fd)
                return _foreign_link_refusal(candidate)
            if pins is None or text in pins:
                os.close(fd)
                continue
            pins[text] = fd
            _PREFLIGHT_FDS.append(fd)
    return None


# Every held preflight descriptor, so the command boundary closes them even after
# the invocation memo that indexes them is gone.
_PREFLIGHT_FDS: list[int] = []


def close_preflight_link_pins() -> None:
    """Close every descriptor :func:`pin_user_links_before_changes` held (command end)."""
    from apm_cli.core.invocation_memo import invocation_memo

    pins = invocation_memo("preflight-link-pins")
    if pins:
        pins.clear()
    while _PREFLIGHT_FDS:
        with contextlib.suppress(OSError):
            os.close(_PREFLIGHT_FDS.pop())


def _unprobed_refusal(text: str) -> str | None:
    """The refusal for a path component the walk could not probe, or ``None`` when it is
    missing: a folder without search permission must not read as an absent one."""
    import errno

    from .user_link_policy import unresolved_link_refusal

    try:
        os.lstat(text)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None
        return unresolved_link_refusal(text)
    return None
