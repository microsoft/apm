"""Canonical Git LFS pins for APM's Git children (#5828)."""

from __future__ import annotations

_LFS_PIN_ENTRIES: tuple[tuple[str, str], ...] = (
    ("filter.lfs.smudge", ""),
    ("filter.lfs.clean", ""),
    ("filter.lfs.process", ""),
    ("filter.lfs.required", "false"),
)


def git_lfs_pin_entries() -> tuple[tuple[str, str], ...]:
    """Return the canonical ``(key, value)`` pins that keep Git LFS filters inert."""
    return _LFS_PIN_ENTRIES


def git_lfs_pin_args() -> tuple[str, ...]:
    """Return the canonical per-command pins that keep Git LFS filters inert.

    A user's ``git lfs install`` sets ``filter.lfs.required=true``. APM's bare
    caches hold no LFS objects, so a checkout that runs the smudge filter
    fails or downloads every object of the repository (#5828). With these pins
    a checkout writes each LFS file's committed pointer, the exact blob bytes
    ``cache/checkout_verify`` proves; ``deps/lfs_hydration`` then fetches the
    content a package needs. The empty value works on every host (``cat`` is
    not on the Windows PATH), and ``-c`` outranks every config file and
    ``GIT_CONFIG_KEY_n`` snapshot.
    """
    return tuple(arg for key, value in _LFS_PIN_ENTRIES for arg in ("-c", f"{key}={value}"))
