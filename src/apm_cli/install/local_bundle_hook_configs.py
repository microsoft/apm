"""Edited per-file local-bundle hook configs survive retirement (#5667).

A per-file hook config (for example ``.github/hooks/<bundle>.json``) is
removed on retirement only while its bytes match the hash the lockfile
records for it, as hook scripts are. Any other config is the user's: a
reinstall that drops the bundle's hooks keeps it in place with its claim, and
a trust revocation moves it aside, unregistered, into APM's own state
directory so it never runs and is never deleted. A config with no recorded
hash cannot be proven APM's or the user's (a local bundle records no source
to re-render), so it is moved aside on every path, never kept active (R156).
"""

from __future__ import annotations

import contextlib
import os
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
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Return ``(retirable, edited, unproven)`` per-file configs.

    *resolve* maps a config value to its contained path (``None`` when
    refused). A regular file whose bytes differ from its recorded hash is
    edited; one with no recorded hash is unproven. Anything else (absent, a
    link, a refused path) is left to the existing retirement, which keeps what
    it cannot remove.
    """
    from apm_cli.utils.content_hash import compute_file_hash

    rows = {_relative(value, project_root): value for value in lock_paths}
    retirable: list[str] = []
    edited: list[str] = []
    unproven: list[str] = []
    for value in configs:
        path = resolve(value)
        if path is None or path.is_symlink() or not path.is_file():
            retirable.append(value)
            continue
        digest = recorded.get(rows.get(_relative(value, project_root), value))
        if digest is None:
            unproven.append(value)
            continue
        try:
            unchanged = digest == compute_file_hash(path)
        except OSError:
            unchanged = False
        (retirable if unchanged else edited).append(value)
    return tuple(retirable), tuple(edited), tuple(unproven)


def kept_config_notice(project_root: Path, value: str, slug: str) -> str:
    """The one line naming an edited config a reinstall kept (class 3)."""
    from apm_cli.core.remediation import kept_note

    return kept_note(
        f"hook config {_relative(value, project_root)} of local bundle '{slug}'",
        "you edited it, so APM did not remove it",
        "Keep it, or remove it yourself if you no longer need it.",
    )


def _user_scope(project_root: Path, lock_dir: Path | None) -> bool:
    """User scope keeps its lockfile in the APM home, not in the deploy root."""
    return lock_dir is not None and Path(lock_dir).resolve() != Path(project_root).resolve()


def disabled_hooks_root(
    project_root: Path, lock_dir: Path | None, user_scope: bool | None = None
) -> Path:
    """APM's state directory for set-aside hook configs: project or user ``.apm``.

    *user_scope* comes from the caller's scope; ``None`` infers it from where the
    lockfile lives, which cannot tell the scopes apart when ``APM_HOME`` is ``$HOME``.
    """
    if _user_scope(project_root, lock_dir) if user_scope is None else user_scope:
        return Path(lock_dir) / DISABLED_HOOKS_DIR  # the user scope's APM home is its .apm
    return Path(project_root) / ".apm" / DISABLED_HOOKS_DIR


def move_aside(
    project_root: Path,
    path: Path,
    value: str,
    *,
    lock_dir: Path | None,
    stamp: str | None = None,
    user_scope: bool | None = None,
) -> Path:
    """Move a config out of its active path, byte-identical and not executable.

    The destination is under APM's state directory and must not cross a link
    (#5174): a linked ``.apm`` or component raises ``SymlinkedDeployError`` and
    nothing moves. A rename keeps the move atomic; a cross-device move copies
    and then unlinks. Each move gets its own stamp directory, created
    exclusively, so an earlier move is never overwritten.
    """
    from apm_cli.install.deployed_paths import refuse_symlinked_deploy
    from apm_cli.integration import write_seam

    rel = _relative(value, project_root).lstrip("/")
    user = _user_scope(project_root, lock_dir) if user_scope is None else user_scope
    root = disabled_hooks_root(project_root, lock_dir, user)
    # Project scope checks every component below the project (.apm included);
    # user scope, every component below the APM home (itself may be a dotfiles link).
    base = Path(lock_dir) if user and lock_dir is not None else Path(project_root)
    stamp = stamp or time.strftime("%Y%m%dT%H%M%S")
    refuse_symlinked_deploy(root / stamp, base)
    folder = _exclusive_dir(root, stamp)
    aside = folder / f"{rel}{DISABLED_SUFFIX}"
    write_seam.mkdir(aside.parent, parents=True, exist_ok=True)
    refuse_symlinked_deploy(aside, base)
    try:
        write_seam.rename(path, aside)
    except OSError:
        write_seam.copyfile(path, aside)
        write_seam.unlink(path)
    write_seam.chmod(aside, 0o600)
    return aside


def _exclusive_dir(root: Path, stamp: str) -> Path:
    """Create and return a fresh ``<stamp>[-n]`` directory; never reuse one."""
    from apm_cli.integration import write_seam

    write_seam.mkdir(root, parents=True, exist_ok=True)
    for n in range(10_000):
        folder = root / (stamp if n == 0 else f"{stamp}-{n}")
        try:
            write_seam.mkdir(folder)  # exist_ok=False: an existing directory is skipped
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(f"no free set-aside directory under {root} for {stamp}")


def moved_aside_notice(
    project_root: Path,
    value: str,
    aside: Path,
    slug: str,
    why: str,
    *,
    revoked: bool,
    user_scope: bool = False,
) -> str:
    """The one line naming a config moved aside: *why* it can no longer run."""
    shown = aside.as_posix()
    with contextlib.suppress(ValueError):
        shown = aside.relative_to(project_root).as_posix()
    from apm_cli.core.remediation import BUNDLE_HOOK_CONFIG_RESTORE

    rel = _relative(value, project_root)
    remedy = BUNDLE_HOOK_CONFIG_RESTORE
    if user_scope:  # a -g bundle is restored at user scope
        remedy = remedy.with_command("apm install -g <bundle>")
    restore = (
        f"To restore it, {remedy.bind(aside=shown).clause()}."
        if revoked
        else f"Copy {shown} back to {rel} if you still need it."
    ) + f" Delete {shown} once you have reviewed it."

    return (
        f"Moved hook config {rel} of local bundle '{slug}' "
        f"aside to {shown}: {why}, so it no longer runs. " + restore
    )


def config_key(project_root: Path, value: str) -> str:
    """The canonical key of a recorded config, so each file is acted on once.

    Resolved against the deploy root; ``./``, separators, (on Windows) case and a
    linked parent directory (a user link such as ``~/.copilot``) are normalised. The
    file name itself is not followed, so a linked config never merges with its target.
    """
    path = Path(value) if Path(value).is_absolute() else Path(project_root) / value
    return os.path.normcase(os.path.join(os.path.realpath(path.parent), path.name))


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
    A revocation moves it aside so it no longer runs, and an unproven config
    (no recorded hash) is moved aside on either path (R156); one it cannot move stays
    in place with its claim and the caller reports the retirement incomplete.
    """
    from apm_cli.install.local_bundle_hook_trust import (
        _hooks_dir_prefix,
        _per_file_targets,
        contained_bundle_path,
    )
    from apm_cli.utils.path_security import SymlinkedDeployError

    # One config can be recorded in several spellings (relative, absolute, through a
    # user link): act once per file, keyed by its canonical path.
    aliases: dict[str, set[str]] = {}
    for value in sorted(state.hook_files) if state else ():
        aliases.setdefault(config_key(project_root, value), set()).add(value)
    configs = tuple(
        min(forms, key=lambda form: (Path(form).is_absolute(), form)) for forms in aliases.values()
    )
    prefixes = tuple(_hooks_dir_prefix(target.root_dir) for target in _per_file_targets(targets))
    retirable, edited, unproven = split_edited_configs(
        project_root,
        configs,
        lock_paths,
        recorded,
        lambda value: contained_bundle_path(project_root, value, prefixes),
    )
    diagnostics, logger, *scoped = report
    user_scope = scoped[0] if scoped and scoped[0] is not None else None
    user_scope = _user_scope(project_root, lock_dir) if user_scope is None else user_scope
    retained: set[str] = set()
    unmoved: set[str] = set()
    notices: list[str] = []
    admitted = f"its hooks are no longer admitted ({reason or 'denied'})"
    for value in (*edited, *unproven):
        forms = aliases[config_key(project_root, value)]
        if value in edited and not revoked:
            retained.update(forms)
            notices.append(kept_config_notice(project_root, value, slug))
            continue
        why = admitted if revoked else "no recorded hash proves it unedited"
        path = contained_bundle_path(project_root, value, prefixes)
        try:
            aside = move_aside(project_root, path, value, lock_dir=lock_dir, user_scope=user_scope)
        except SymlinkedDeployError as exc:
            unmoved.update(forms)
            notices.append(f"Cannot move hook config {_relative(value, project_root)} aside: {exc}")
            continue
        except OSError:
            unmoved.update(forms)
            continue
        notices.append(
            moved_aside_notice(
                project_root, value, aside, slug, why, revoked=revoked, user_scope=user_scope
            )
        )
    for notice in notices:
        if diagnostics is not None:
            diagnostics.warn(message=notice, package=slug)
        elif logger is not None:
            logger.warning(notice)
    return retirable, retained, unmoved
