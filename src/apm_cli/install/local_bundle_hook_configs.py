"""Edited per-file local-bundle hook configs survive retirement (#5667).

A per-file hook config (for example ``.github/hooks/<bundle>.json``) is
removed on retirement only while its bytes match the hash the lockfile
records for it, as hook scripts are. Any other config is the user's: a
reinstall that drops the bundle's hooks keeps it in place with its claim, and
a trust revocation moves it aside, unregistered, into APM's own state
directory so it never runs and is never deleted.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Collection
from pathlib import Path

DISABLED_HOOKS_DIR = "disabled-hooks"
DISABLED_SUFFIX = ".disabled"


def split_edited_configs(
    project_root: Path,
    configs: Collection[str],
    lock_paths: Collection[str],
    recorded: dict[str, str],
    resolve,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(retirable, edited)`` per-file configs.

    *resolve* maps a config value to its contained path (``None`` when
    refused). A regular file whose bytes do not match its recorded hash, or
    that has no recorded hash, is edited. Anything else (absent, a link, a
    refused path) is left to the existing retirement, which keeps what it
    cannot remove.
    """
    from apm_cli.utils.content_hash import compute_file_hash

    rows = {_relative(value, project_root): value for value in lock_paths}
    retirable: list[str] = []
    edited: list[str] = []
    for value in configs:
        path = resolve(value)
        if path is None or path.is_symlink() or not path.is_file():
            retirable.append(value)
            continue
        digest = recorded.get(rows.get(_relative(value, project_root), value))
        try:
            unchanged = digest is not None and digest == compute_file_hash(path)
        except OSError:
            unchanged = False
        (retirable if unchanged else edited).append(value)
    return tuple(retirable), tuple(edited)


def kept_config_notice(project_root: Path, value: str, slug: str) -> str:
    """The one line naming an edited config a reinstall kept (class 3)."""
    from apm_cli.core.remediation import kept_note

    return kept_note(
        f"hook config {_relative(value, project_root)} of local bundle '{slug}'",
        "you edited it, so APM did not remove it",
        "Keep it, or remove it yourself if you no longer need it.",
    )


def disabled_hooks_root(project_root: Path, lock_dir: Path | None) -> Path:
    """APM's state directory for set-aside hook configs: project or user ``.apm``."""
    if lock_dir is not None and Path(lock_dir).resolve() != Path(project_root).resolve():
        return Path(lock_dir) / DISABLED_HOOKS_DIR  # the user scope's APM home is its .apm
    return Path(project_root) / ".apm" / DISABLED_HOOKS_DIR


def move_aside(
    project_root: Path, path: Path, value: str, *, lock_dir: Path | None, stamp: str | None = None
) -> Path:
    """Move an edited config out of its active path, byte-identical and not executable."""
    from apm_cli.integration import write_seam

    rel = _relative(value, project_root).lstrip("/")
    stamp = stamp or time.strftime("%Y%m%dT%H%M%S")
    aside = disabled_hooks_root(project_root, lock_dir) / stamp / f"{rel}{DISABLED_SUFFIX}"
    write_seam.mkdir(aside.parent, parents=True, exist_ok=True)
    write_seam.copyfile(path, aside)
    write_seam.chmod(aside, 0o600)
    write_seam.unlink(path)
    return aside


def moved_aside_notice(project_root: Path, value: str, aside: Path, slug: str, reason: str) -> str:
    """The one line naming an edited config a revocation moved aside."""
    shown = aside.as_posix()
    with contextlib.suppress(ValueError):
        shown = aside.relative_to(project_root).as_posix()
    from apm_cli.core.remediation import BUNDLE_HOOK_CONFIG_RESTORE

    return (
        f"Moved edited hook config {_relative(value, project_root)} of local bundle "
        f"'{slug}' aside to {shown}: its hooks are no longer admitted ({reason}), so it "
        f"no longer runs. To restore it, {BUNDLE_HOOK_CONFIG_RESTORE.bind(aside=shown).clause()}."
    )


def _relative(value: str, project_root: Path) -> str:
    from apm_cli.install.local_bundle_hook_trust import _relative_value

    return _relative_value(value, project_root)


def settle_edited_configs(
    project_root: Path,
    targets,
    state,
    lock_paths: Collection[str],
    recorded: dict[str, str],
    lock_dir: Path | None,
    slug: str,
    revoked: bool,
    reason: str | None,
    report=(None, None),
) -> tuple[tuple[str, ...], set[str], set[str]]:
    """Return ``(retirable, kept in place, not moved)`` configs; name each edited one once.

    A reinstall that drops the hooks keeps an edited config and its claim.
    A revocation moves it aside so it no longer runs; one it cannot move stays
    in place with its claim and the caller reports the retirement incomplete.
    """
    from apm_cli.install.local_bundle_hook_trust import (
        _hooks_dir_prefix,
        _per_file_targets,
        contained_bundle_path,
    )

    configs = tuple(sorted(state.hook_files)) if state else ()
    prefixes = tuple(_hooks_dir_prefix(target.root_dir) for target in _per_file_targets(targets))
    retirable, edited = split_edited_configs(
        project_root,
        configs,
        lock_paths,
        recorded,
        lambda value: contained_bundle_path(project_root, value, prefixes),
    )
    retained: set[str] = set()
    unmoved: set[str] = set()
    notices: list[str] = []
    for value in edited:
        if not revoked:
            retained.add(value)
            notices.append(kept_config_notice(project_root, value, slug))
            continue
        path = contained_bundle_path(project_root, value, prefixes)
        try:
            aside = move_aside(project_root, path, value, lock_dir=lock_dir)
        except OSError:
            unmoved.add(value)
            continue
        notices.append(moved_aside_notice(project_root, value, aside, slug, reason or "denied"))
    diagnostics, logger = report
    for notice in notices:
        if diagnostics is not None:
            diagnostics.warn(message=notice, package=slug)
        elif logger is not None:
            logger.warning(notice)
    return retirable, retained, unmoved
