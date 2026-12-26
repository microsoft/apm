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
from collections.abc import Callable, Collection
from pathlib import Path, PureWindowsPath

DISABLED_HOOKS_DIR = "disabled-hooks"
DISABLED_SUFFIX = ".disabled"


def _record_value(path: Path, project_root: Path) -> str:
    """Return the lockfile value for *path*: project-relative, else absolute."""
    if path.is_relative_to(project_root):
        return path.relative_to(project_root).as_posix()
    return path.as_posix()


def _relative_value(value: str, project_root: Path) -> str:
    path = Path(value)
    return _record_value(path, project_root) if path.is_absolute() else value


def contained_bundle_path(project_root: Path, value: str, prefixes: Collection[str]) -> Path | None:
    """Return the in-project path a bundle record or lock row names, or ``None``.

    Records and lock rows are committed files, so a value is acted on only
    when it names a path under one of *prefixes* (project-relative roots such
    as ``.github/hooks/``) with no ``.``/``..`` segment and no linked
    component, and resolves inside *project_root*.
    """
    from pathlib import PureWindowsPath

    from apm_cli.utils.path_security import (
        PathTraversalError,
        ensure_path_within,
        has_symlink_component,
    )

    root = Path(project_root)
    rel = _relative_value(value, root).replace("\\", "/")
    parts = rel.split("/")
    if (
        not prefixes
        or Path(rel).is_absolute()
        or PureWindowsPath(rel).is_absolute()
        or any(part in ("", ".", "..") for part in parts)
        or not rel.startswith(tuple(prefixes))
    ):
        return None
    path = root / rel
    if has_symlink_component(root, path):
        return None
    try:
        ensure_path_within(path, root)
    except PathTraversalError:
        return None
    return path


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


def bundle_config_path(project_root: Path, value: str, targets) -> Path | None:
    """The one resolver of a per-file config row, for the edit check and the removal.

    A row under a per-file target's hooks folder, else an absolute row of a root
    relocated outside HOME (``COPILOT_HOME``, #7229) under that root; ``None`` when refused.
    """
    from apm_cli.install.local_bundle_hook_trust import (
        _hooks_dir_prefix,
        _per_file_targets,
        _script_path,
    )

    per_file = _per_file_targets(targets)
    prefixes = tuple(_hooks_dir_prefix(target.root_dir) for target in per_file)
    path = contained_bundle_path(project_root, value, prefixes)
    if path is None and Path(value).is_absolute():
        found = _script_path(project_root, value, per_file)
        path = found[0] if found else None
    return path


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
    exclusively, so an earlier move is never overwritten. A *value* outside the
    deploy root is absolute: it keeps its path below that directory.
    """
    from apm_cli.install.deployed_paths import refuse_symlinked_deploy
    from apm_cli.integration import write_seam
    from apm_cli.utils.path_security import ensure_path_within

    rel = _relative(value, project_root).lstrip("/")
    rel = rel[len(PureWindowsPath(rel).anchor) :]  # drop drive (C:/) so it stays inside (#7838)
    user = _user_scope(project_root, lock_dir) if user_scope is None else user_scope
    root = disabled_hooks_root(project_root, lock_dir, user)
    # Project scope checks every component below the project (.apm included);
    # user scope, every component below the APM home (itself may be a dotfiles link).
    base = Path(lock_dir) if user and lock_dir is not None else Path(project_root)
    stamp = stamp or time.strftime("%Y%m%dT%H%M%S")
    refuse_symlinked_deploy(root / stamp, base)
    folder = _exclusive_dir(root, stamp)
    aside = folder / f"{rel}{DISABLED_SUFFIX}"
    ensure_path_within(aside, folder)
    write_seam.mkdir(aside.parent, parents=True, exist_ok=True)
    refuse_symlinked_deploy(aside, base)
    try:
        write_seam.rename(path, aside)
    except OSError:
        write_seam.copyfile(path, aside)
        write_seam.chmod(aside, 0o600)  # set before the source goes
        write_seam.unlink(path)
        return aside
    # The move is complete: a mode the filesystem refuses does not make it unmoved.
    with contextlib.suppress(OSError):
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
    command = "apm install -g <bundle>" if user_scope else "apm install <bundle>"
    restore = (
        f"To restore it, {remedy.bind(aside=shown).clause()}."
        if revoked
        else f"If you still need it, reinstall a version of local bundle '{slug}' that "
        f"ships its hooks ('{command}'), then copy {shown} back to {rel}."
    ) + f" Delete {shown} once you have reviewed it."

    return (
        f"Moved hook config {rel} of local bundle '{slug}' "
        f"aside to {shown}: {why}, so it no longer runs. " + restore
    )


def script_row_slugs(project_root: Path, value: str, bases: Collection[str]) -> tuple[str, ...]:
    """The bundle slugs a lock row may name under the hook script *bases*, most specific
    base first (Claude's ``hooks/`` and Copilot's ``hooks/scripts/`` can share a root).

    The one resolver of "is this row a bundle's script" (#7289): the row as recorded,
    else both sides as :func:`config_key` reads them, so a row install recorded at the
    resolved spelling of a folder the user linked (``<root>/hooks`` into dotfiles) is
    still the bundle's. A row with an empty, ``.`` or ``..`` segment names nothing.
    """
    rel = _relative_value(value, project_root).replace("\\", "/")
    if any(part in ("", ".", "..") for part in rel.split("/")[rel.startswith("/") :]):
        return ()
    ordered = sorted(bases, key=len, reverse=True)
    found = [_slug_after(rel, base, "/") for base in ordered if rel.startswith(base)]
    if not found:
        # Longest resolved folder first: two roots' links may share one folder (#7372).
        key = config_key(project_root, value)
        stems = sorted(
            (
                os.path.normcase(os.path.realpath(Path(project_root) / base)) + os.sep
                for base in ordered
            ),
            key=len,
            reverse=True,
        )
        found = [_slug_after(key, stem, os.sep) for stem in stems if key.startswith(stem)]
    return tuple(slug for slug in found if slug)


def script_row_owner(
    project_root: Path,
    value: str,
    bases: Collection[str],
    known: Collection[str] = (),
    runs: Callable[[str, str], bool] | None = None,
) -> str | None:
    """The one bundle a hook script row belongs to (#7334).

    Where Claude's ``hooks/`` and Copilot's ``hooks/scripts/`` share a root, a row
    reads as a slug under each base. When two readings name bundles in *known*, the
    one whose own hook entries run the row (*runs*) owns it; when both or neither do,
    no bundle does, so no uninstall removes a script another bundle runs (#7373). Otherwise the
    most specific base names its owner, unless only a less specific reading names a
    bundle in *known*.
    """
    slugs = script_row_slugs(project_root, value, bases)
    folded = {os.path.normcase(slug) for slug in known}
    # One bundle may read under both bases (Claude's and Copilot's): it is one reading.
    named = list(
        {
            os.path.normcase(slug): slug for slug in slugs if os.path.normcase(slug) in folded
        }.values()
    )
    if runs is not None and len(named) > 1:
        running = [slug for slug in named if runs(slug, value)]
        # Both run it, or neither: no one bundle may remove it (#7373).
        return running[0] if len(running) == 1 else None
    return named[0] if named else (slugs[0] if slugs else None)


def shared_script_rows(
    project_root: Path, lock_paths, bases, known, runs, slug: str
) -> list[tuple[str, bool]]:
    """The script rows *slug* may claim that :func:`script_row_owner` gives no one bundle,
    each with whether two or more of the bundles named by it run it (else none does).

    An uninstall keeps them and names them: another installed bundle's hooks may run them.
    """
    folded = {os.path.normcase(name) for name in known}
    rows = []
    for value in sorted(lock_paths):
        names = [
            name
            for name in script_row_slugs(project_root, value, bases)
            if os.path.normcase(name) in folded
        ]
        named = {os.path.normcase(name) for name in names}
        if len(named) > 1 and os.path.normcase(slug) in named:
            if script_row_owner(project_root, value, bases, known, runs) is None:
                running = runs is not None and sum(bool(runs(n, value)) for n in names) > 1
                rows.append((value, running))
    return rows


def _slug_after(text: str, base: str, sep: str) -> str | None:
    slug, found, _rest = text[len(base) :].partition(sep)
    return slug if slug and found else None


def row_through_user_link(project_root: Path, value: str, targets) -> tuple[Path, Path] | None:
    """``(file, root)`` for a row install recorded through the user's ``<root>/hooks`` link
    at its resolved spelling (#7289), or ``None``. Only at ``-g``, only through a hooks
    folder that is a link the ``-g`` link policy follows (the user's, never into a
    package), only below its target, never a row with a ``.``/``..`` segment, and never
    through a folder below the hooks root that is a link the same policy refuses."""
    from apm_cli.utils.path_security import is_user_link, owned_link_target
    from apm_cli.utils.user_link_policy import USER_LINK_ROOTS

    rel = value.replace("\\", "/")
    if not USER_LINK_ROOTS.get() or any(p in (".", "..") for p in rel.split("/")):
        return None
    key = config_key(project_root, value)
    for target in targets or ():
        if not (callable(getattr(target, "supports", None)) and target.supports("hooks")):
            continue
        hooks = Path(project_root) / target.root_dir / "hooks"
        if not is_user_link(hooks) or owned_link_target(hooks) is None:
            continue
        real = os.path.realpath(hooks)
        if key.startswith(os.path.normcase(real) + os.sep):
            spelled = Path(value) if Path(value).is_absolute() else Path(project_root) / value
            if not _links_admitted(spelled.parent, (Path(real), hooks)):
                return None
            return Path(os.path.realpath(spelled.parent)) / spelled.name, Path(real)
    return None


def _links_admitted(folder: Path, bases: tuple[Path, ...]) -> bool:
    """Whether every link between a hooks root in *bases* and *folder* is one the ``-g``
    link policy follows: the user's own and never into a package. Resolving *folder*
    whole would hide such a link from the removal guard (#7355: one owner,
    path_security.owned_link_target)."""
    from apm_cli.utils.path_security import is_user_link, owned_link_target

    for base in bases:
        try:
            parts = folder.relative_to(base).parts
        except ValueError:
            continue
        current = base
        for part in parts:
            current = current / part
            if is_user_link(current) and owned_link_target(current) is None:
                return False
        return True
    return False


def config_key(project_root: Path, value: str) -> str:
    """The canonical key of a recorded config, so each file is acted on once.

    Resolved against the deploy root; ``./``, separators, (on Windows) case and a
    linked parent directory (a user link such as ``~/.copilot``) are normalised. The
    file name itself is not followed, so a linked config never merges with its target.
    """
    value = value.replace("\\", "/")  # one spelling per file, as contained_bundle_path reads it
    path = Path(value) if Path(value).is_absolute() else Path(project_root) / value
    return os.path.normcase(os.path.join(os.path.realpath(path.parent), path.name))


def claims_of(project_root: Path, configs, claims, lockfile=None) -> set[str]:
    """Every claim that names one of *configs*, in any recorded spelling.

    *claims* plus, with *lockfile*, its raw ``local_deployed_files`` rows: a
    legacy spelling the ledger view does not carry is still the file's claim.
    """
    keys = {config_key(project_root, value) for value in configs}
    raw = getattr(lockfile, "local_deployed_files", None) or ()
    return {value for value in {*claims, *raw} if config_key(project_root, value) in keys}


def _relative(value: str, project_root: Path) -> str:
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
    from apm_cli.utils.path_security import PathTraversalError

    # One config can be recorded in several spellings (relative, absolute, through a
    # user link): act once per file, keyed by its canonical path.
    aliases: dict[str, set[str]] = {}
    for value in sorted(state.hook_files) if state else ():
        aliases.setdefault(config_key(project_root, value), set()).add(value)
    configs = tuple(
        min(forms, key=lambda form: (Path(form).is_absolute(), form)) for forms in aliases.values()
    )
    retirable, edited, unproven = split_edited_configs(
        project_root,
        configs,
        lock_paths,
        recorded,
        lambda value: bundle_config_path(project_root, value, targets),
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
        path = bundle_config_path(project_root, value, targets)
        try:
            aside = move_aside(project_root, path, value, lock_dir=lock_dir, user_scope=user_scope)
        except PathTraversalError as exc:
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


def set_aside_running_entries(
    project_root: Path,
    targets,
    slug: str,
    scripts,
    lock_dir: Path | None,
    reason: str | None,
    report=(None, None, None),
) -> set[str]:
    """Move each merged entry that runs *slug*'s scripts out of its config (#5667).

    On a trust revocation, an entry not recorded as the bundle's (the user
    edited it) whose command resolves, links followed, to a bundle script is
    removed from the active config as a whole and written,
    byte-identical as JSON, under APM's own state (``disabled-hooks``), never
    deleted; the sidecar is untouched. One line names each entry and how to
    restore it. Returns the configs that could not be rewritten.
    """
    import json

    from apm_cli.install.hook_script_refs import resolves_to_script
    from apm_cli.install.local_bundle_hook_entries import hook_entry_commands
    from apm_cli.integration import config_file_provenance as provenance
    from apm_cli.integration import write_seam
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import (
        LocalBundleMarkers,
        cleanup_config_target,
        read_cleanup_hook_configs,
        reinject_apm_source_from_sidecar,
        remove_emptied_hook_file,
        target_user_scope,
    )
    from apm_cli.utils.path_security import PathTraversalError

    diagnostics, logger, scoped = (*report, None, None, None)[:3]
    markers = LocalBundleMarkers(slug)
    paths = [Path(v) if Path(v).is_absolute() else project_root / v for v in scripts]
    failed: set[str] = set()
    if not paths:
        return failed
    for target in targets or ():
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", None))
        if config is None:
            continue
        target_root = project_root / target.root_dir
        json_path = target_root / config.config_filename
        if not json_path.is_file():
            continue
        user_scope = target_user_scope(target) if scoped is None else scoped
        try:
            path, root = cleanup_config_target(
                json_path, hook_cleanup_root(target, project_root), user_scope=user_scope
            )
            data, sidecar = read_cleanup_hook_configs(
                path, json_path.parent / _APM_HOOKS_SIDECAR, root, user_scope=user_scope
            )
        except (OSError, ValueError, TypeError, PathTraversalError):
            continue  # an unreadable config is refused by the retirement
        hooks = data.get(config.event_container_key)
        if not isinstance(hooks, dict):
            continue
        view = json.loads(json.dumps(hooks))
        if sidecar:
            reinject_apm_source_from_sidecar(view, sidecar)
        moved: dict[str, list] = {}
        for event, entries in view.items():
            for index, entry in enumerate(entries if isinstance(entries, list) else ()):
                if isinstance(entry, dict) and entry.get("_apm_source") in markers:
                    continue
                if any(
                    resolves_to_script(text, paths, (project_root, target_root))
                    for text in hook_entry_commands(entry)
                ):
                    moved.setdefault(event, []).append(hooks[event][index])
        if not moved:
            continue
        shown = f"{target.root_dir}/{config.config_filename}"
        refuse_linked_aside(
            project_root,
            scripts,
            targets,
            lock_dir,
            (slug, reason, diagnostics, logger, user_scope),
        )
        try:
            aside = _write_entries_aside(
                project_root, shown, moved, lock_dir=lock_dir, user_scope=user_scope
            )
            for event, entries in moved.items():
                hooks[event] = [e for e in hooks[event] if not any(e is m for m in entries)]
                if not hooks[event]:
                    del hooks[event]
            if not hooks:
                data.pop(config.event_container_key, None)
            if not remove_emptied_hook_file(path, data, config.top_level_defaults or {}, root):
                with provenance.recorded_config_write(
                    path, skeleton=config.top_level_defaults or {}
                ):
                    write_seam.atomic_write_text(path, json.dumps(data, indent=2) + "\n")
        except (OSError, PathTraversalError) as exc:
            failed.add(shown)
            _report(diagnostics, logger, slug, f"Cannot move hook entries in {shown} aside: {exc}")
            continue
        for event, entries in moved.items():
            for entry in entries:
                _report(
                    diagnostics,
                    logger,
                    slug,
                    moved_entry_notice(
                        project_root, shown, event, entry, aside, slug, reason, user_scope
                    ),
                )
    return failed


def _write_entries_aside(
    project_root: Path, shown: str, moved: dict, *, lock_dir: Path | None, user_scope: bool
) -> Path:
    """Write *moved* entries, as JSON, to a fresh file under APM's state; return it."""
    import json

    from apm_cli.install.deployed_paths import refuse_symlinked_deploy
    from apm_cli.integration import write_seam

    root = disabled_hooks_root(project_root, lock_dir, user_scope)
    base = Path(lock_dir) if user_scope and lock_dir is not None else Path(project_root)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    refuse_symlinked_deploy(root / stamp, base)
    folder = _exclusive_dir(root, stamp)
    aside = folder / f"{shown.lstrip('/')}.entries{DISABLED_SUFFIX}"
    write_seam.mkdir(aside.parent, parents=True, exist_ok=True)
    refuse_symlinked_deploy(aside, base)
    write_seam.atomic_write_text(aside, json.dumps(moved, indent=2) + "\n")
    write_seam.chmod(aside, 0o600)
    return aside


def moved_entry_notice(
    project_root: Path,
    shown: str,
    event: str,
    entry: dict,
    aside: Path,
    slug: str,
    reason: str | None,
    user_scope: bool,
) -> str:
    """The one line naming a merged entry moved aside on a trust revocation (#5667)."""
    from apm_cli.core.remediation import BUNDLE_HOOK_CONFIG_RESTORE
    from apm_cli.utils.diagnostics import printable_ascii_text

    where = aside.as_posix()
    with contextlib.suppress(ValueError):
        where = aside.relative_to(project_root).as_posix()
    matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
    remedy = BUNDLE_HOOK_CONFIG_RESTORE
    if user_scope:  # a -g bundle is restored at user scope
        remedy = remedy.with_command("apm install -g <bundle>")
    return (
        f"Moved hook entry {printable_ascii_text(f'{event}/{matcher}')} of local bundle "
        f"'{slug}' in {shown} aside to {where}: its hooks are no longer admitted "
        f"({reason or 'not approved'}), so it does not run. "
        f"To restore it, {remedy.bind(aside=where).clause()}. "
        f"Delete {where} once you have reviewed it."
    )


def _report(diagnostics, logger, slug: str, line: str) -> None:
    if diagnostics is not None:
        diagnostics.warn(message=line, package=slug)
    elif logger is not None:
        logger.warning(line)


def set_aside_edited_scripts(
    project_root: Path, scripts, recorded: dict, targets, lock_dir: Path | None, report
) -> set[str]:
    """On a withdrawal, move each edited bundle hook script aside; return those that failed.

    A script whose bytes no longer match the lock is still the bundle's file,
    so a withdrawn approval must not leave it where any hook entry may run it.
    It moves, byte-identical and not executable, under APM's ``disabled-hooks``
    state (never overwritten), and one line names it and how to restore it.
    So does a script with no recorded hash outside the deploy root (a relocated
    root or the user's hooks link): nothing proves it unedited. An unedited
    script is retired by the byte check as before.
    """
    from apm_cli.core.remediation import BUNDLE_HOOK_CONFIG_RESTORE
    from apm_cli.install.local_bundle_hook_trust import _script_path
    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.path_security import PathTraversalError, SymlinkedDeployError

    slug, reason, diagnostics, logger, user_scope = report
    failed: set[str] = set()
    for value in sorted(scripts):
        found = _script_path(project_root, value, targets)
        if found is None or os.path.islink(found[0]) or not found[0].is_file():
            continue  # refused or linked paths are the byte check's to name
        digest = recorded.get(value)
        try:
            # Any link below the root, the user's followed hooks link included, relocates it.
            at_root = found[1] == project_root and os.path.realpath(found[0]) == os.path.join(
                os.path.realpath(project_root), os.path.relpath(found[0], project_root)
            )
            if digest is None and at_root:
                continue  # unhashed at the deploy root itself: the byte check retires it
            if digest is not None and digest == compute_file_hash(found[0]):
                continue
            refuse_linked_aside(project_root, scripts, targets, lock_dir, report)
            aside = move_aside(
                project_root, found[0], value, lock_dir=lock_dir, user_scope=user_scope
            )
        except SymlinkedDeployError:
            raise
        except (OSError, PathTraversalError) as exc:
            failed.add(value)
            _report(diagnostics, logger, slug, f"Cannot move hook script {value} aside: {exc}")
            continue
        shown = aside.as_posix()
        with contextlib.suppress(ValueError):
            shown = aside.relative_to(project_root).as_posix()
        remedy = BUNDLE_HOOK_CONFIG_RESTORE
        if user_scope:
            remedy = remedy.with_command("apm install -g <bundle>")
        _report(
            diagnostics,
            logger,
            slug,
            f"Moved hook script {_relative(value, project_root)} of local bundle '{slug}' "
            f"aside to {shown}: its hooks are no longer admitted "
            f"({reason or 'not approved'}), so it does not run. "
            f"To restore it, {remedy.bind(aside=shown).clause()}. "
            f"Delete {shown} once you have reviewed it.",
        )
    return failed


def refuse_linked_aside(project_root: Path, scripts, targets, lock_dir, report) -> None:
    """Before any move aside: when APM's aside root is refused (a link), neutralise and raise.

    Each of the withdrawn bundle's hook scripts is renamed in place to
    ``<script>.disabled`` (same directory, bytes kept, never through a link),
    so no hook entry runs it in any form; one refusal names the link and how
    to restore. Nothing is written outside the project.
    """
    from apm_cli.install.deployed_paths import refuse_symlinked_deploy
    from apm_cli.install.local_bundle_hook_trust import _script_path
    from apm_cli.integration import write_seam
    from apm_cli.utils.path_security import SymlinkedDeployError

    slug, _reason, _diagnostics, _logger, user_scope = report
    user = _user_scope(project_root, lock_dir) if user_scope is None else user_scope
    root = disabled_hooks_root(project_root, lock_dir, user)
    base = Path(lock_dir) if user and lock_dir is not None else Path(project_root)
    try:
        refuse_symlinked_deploy(root, base)
    except SymlinkedDeployError as exc:
        renamed = []
        for value in sorted(scripts):
            found = _script_path(project_root, value, targets)
            if found is None or os.path.islink(found[0]) or not found[0].is_file():
                continue  # a linked script is the byte check's to name; nothing follows it
            suffix = next(
                f"{DISABLED_SUFFIX}{n or ''}"
                for n in range(10_000)
                if not os.path.lexists(f"{found[0]}{DISABLED_SUFFIX}{n or ''}")
            )  # never replace a file the user already has there
            write_seam.rename(found[0], found[0].with_name(found[0].name + suffix))
            renamed.append(f"{_relative(value, project_root)}{suffix}")
        exc.args = (
            f"{exc} The hook scripts of local bundle '{slug}' were renamed in place so they "
            f"do not run: {', '.join(renamed) or 'none'}. To restore them, rename each back, "
            "approve the bundle again and reinstall.",
        )
        raise
