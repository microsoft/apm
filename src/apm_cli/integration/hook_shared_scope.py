"""Hook entries in a merged config that two install scopes share (#5595).

A project rooted at the home directory and user scope (``-g``) both merge
their hooks into the same file, ``~/.claude/settings.json``. Each scope owns
only the entries its own lockfile records: cleanup in one scope keeps every
entry the other scope's lockfile records, and never deletes the shared file
while the other scope still records a dependency. The other scope is the one
the caller did not declare (``TargetProfile.user_scope``, #5587); sharing is
decided by both scopes' config paths naming the same file, never by the
project root being HOME alone.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path


@dataclass(frozen=True)
class SharedScopeOwner:
    """What the other scope sharing a merged hook config still owns in it."""

    markers: frozenset[str] = frozenset()
    claims_file: bool = False
    # The other scope's lockfile when it cannot be read: its entries cannot be
    # told apart, so the shared config is refused, never cleaned.
    unreadable: Path | None = None
    # The retiring scope and the shared target root, to tell the two scopes'
    # renderings of one package apart.
    retiring_user_scope: bool = False
    root_dir: str = ""

    def keeps(self, entry: object) -> bool:
        """Whether *entry* is the other scope's and stays when this scope retires (#5595).

        One package installed in both scopes has one marker in both; its two
        renderings differ only in how a script is referenced (project form
        ``${CLAUDE_PROJECT_DIR}/...`` or a relative path; user form an absolute
        or home-anchored path). The retiring scope removes its own form; an
        inline entry both scopes render alike stays while the other owns it.
        """
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        if marker not in self.markers:
            return False
        form = entry_scope_form(entry, self.root_dir)
        return form is None or form != ("user" if self.retiring_user_scope else "project")


NO_SHARED_OWNER = SharedScopeOwner()


def entry_scope_form(entry: dict, root_dir: str) -> str | None:
    """``"project"``, ``"user"`` or ``None`` (scope-neutral) for one merged hook entry."""
    from apm_cli.integration.hook_integrator import CLAUDE_PROJECT_DIR

    text = json.dumps({key: value for key, value in entry.items() if key != "_apm_source"})
    # Windows renders backslashes (JSON-escaped as two); classify one separator (#5637).
    text = text.replace("\\\\", "/")
    if CLAUDE_PROJECT_DIR in text:
        return "project"
    root = root_dir.strip("/") + "/"
    if not root_dir or root not in text:
        return None
    # A project rendering references the target root relatively; a user one under a path.
    relative = re.search(r"(?<![\w/.~$}-])" + re.escape(root), text)
    return "project" if relative else "user"


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.realpath(left) == os.path.realpath(right)
    except (OSError, ValueError):
        return False


def _other_scope_config(target, json_path: Path, *, user_scope: bool) -> Path | None:
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none
    from apm_cli.utils.path_security import PathTraversalError

    base = KNOWN_TARGETS.get(getattr(target, "name", ""))
    try:
        other = scoped_profile_or_none(base, user_scope=not user_scope) if base else None
    except PathTraversalError:
        return None  # an unresolvable other-scope root shares nothing with this one
    if other is None:
        return None
    return Path.home() / other.root_dir / json_path.name


def _other_scope_root(*, user_scope: bool) -> Path:
    """The directory of the other scope's manifest and lockfile."""
    from apm_cli.core.scope import get_apm_home

    return Path.home() if user_scope else get_apm_home()


def _read_other_lockfile(lock_root: Path):
    """``(path, lockfile)``: ``lockfile`` is ``None`` when absent; raises when unreadable.

    A dangling link is not absence: it is an unreadable lockfile (fail closed).
    """
    from apm_cli.deps.lockfile import LockFile, resolve_lockfile_path_for_read
    from apm_cli.deps.lockfile_write_authority import lockfile_exists

    # Read-only: the other scope's legacy ``apm.lock`` still counts, unmigrated.
    lockfile_path = resolve_lockfile_path_for_read(lock_root, read_only=True)
    if not lockfile_exists(lockfile_path) and not lockfile_path.is_symlink():
        return lockfile_path, None
    lockfile = LockFile.read(lockfile_path)
    if lockfile is None:
        raise ValueError(f"unreadable lockfile {lockfile_path}")
    return lockfile_path, lockfile


def _lockfile_owner(lock_root: Path) -> SharedScopeOwner:
    """Hook markers of every dependency and root-local source the lockfile records."""
    lockfile_path = None
    try:
        lockfile_path, lockfile = _read_other_lockfile(lock_root)
        if lockfile is None:
            return NO_SHARED_OWNER
        return _markers(lockfile, lock_root)
    except Exception:
        from apm_cli.deps.lockfile import get_lockfile_path

        return SharedScopeOwner(
            claims_file=True, unreadable=lockfile_path or get_lockfile_path(lock_root)
        )


def _root_local_markers(manifest_root: Path) -> set[str]:
    """The markers of the scope's own ``.apm/hooks`` entries (``_local/<name>``)."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.utils.yaml_io import load_yaml

    markers = {"_local"}
    try:
        data = load_yaml(manifest_file(manifest_root))
    except Exception:
        return markers
    name = HookIntegrator._safe_source_name(data.get("name") if isinstance(data, dict) else None)
    if name != "_local":
        markers.add(f"_local/{name}")
    return markers


def _markers(lockfile, lock_root: Path) -> SharedScopeOwner:
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    apm_modules = lock_root / "apm_modules"
    # The scope's own root-local hooks are its entries too (#5595).
    markers: set[str] = _root_local_markers(lock_root)
    # The synthesized root-local self-entry has no dependency marker; the
    # root-local markers above cover it (#5595).
    dependencies = lockfile.get_package_dependencies()
    for locked in dependencies:
        dependency = locked.to_dependency_ref()
        markers.add(dependency_hook_source_marker(dependency))
        # Entries written before collision-resistant markers carry the leaf name.
        markers.add(dependency.get_install_path(apm_modules).name)
    claims = bool(dependencies) or bool(lockfile.local_deployed_files)
    return SharedScopeOwner(frozenset(markers), claims)


_UNREADABLE = object()


def _covered(path: str, claims: tuple[frozenset[str], ...]) -> bool:
    """Whether *path* is claimed, lies below a directory claim, or is a directory holding one.

    O(path depth). A retiring directory that still holds a claimed path is the
    other scope's too: cleanup's deferred directory pass would otherwise rmtree
    the claimed file with it (#5678 review).
    """
    files, dirs, holders = claims
    if path in files or path in holders:
        return True
    parts = path.split("/")
    return any("/".join(parts[:depth]) + "/" in dirs for depth in range(1, len(parts)))


def _lock_identity(lock_root: Path):
    """``(resolved lock path, stat signature)``; the signature is ``None`` when absent."""
    from apm_cli.deps.lockfile import resolve_lockfile_path_for_read

    path = os.path.realpath(resolve_lockfile_path_for_read(lock_root, read_only=True))
    try:
        info = os.stat(path)
    except OSError:
        return path, None
    return path, (info.st_ino, info.st_size, info.st_mtime_ns)


def _other_scope_claims(lock_root: Path):
    """The other scope's claim index (files, directory prefixes); ``None`` when no lockfile.

    Built once per invocation (#5622 perf): every package's stale cleanup in a
    bulk install asks it. Keyed by the resolved lock path and revalidated by
    one ``stat``, so a symlinked HOME never aliases and a lock rewritten during
    the command is read again. ``_UNREADABLE`` when it cannot be read (callers
    fail closed).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("hook-shared-scope-claims")
    key, signature = _lock_identity(lock_root)
    cached = memo.get(key) if memo is not None else None
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        _path, lockfile = _read_other_lockfile(lock_root)
    except Exception:
        index = _UNREADABLE
    else:
        index = None
        if lockfile is not None:
            paths = {
                path for locked in lockfile.get_all_dependencies() for path in locked.deployed_files
            } | set(lockfile.local_deployed_files)
            dirs = frozenset(path for path in paths if path.endswith("/"))
            holders = frozenset(
                "/".join(parts[:depth]) + "/"
                for parts in (path.rstrip("/").split("/") for path in paths)
                for depth in range(1, len(parts))
            )
            index = (frozenset(paths) - dirs, dirs, holders)
    if memo is not None:
        memo[key] = (signature, index)
    return index


def drop_other_scope_files(managed_files, project_root: Path, *, user_scope: bool | None) -> set:
    """*managed_files* without the files the other scope sharing HOME still records (#5595).

    A project rooted at HOME and user scope deploy to the same tree, so a
    package installed in both records the same hook scripts; deleting them for
    one scope would leave the other scope's kept entries running a missing
    script. An unreadable other lockfile keeps every file below a root the
    other scope deploys to (fail closed) and names them once; a file no other
    scope could have deployed is removed as usual (I7, #5622).
    *user_scope* is the caller's declared scope; ``None`` (unknown) changes nothing.
    """
    managed_files = set(managed_files)
    if not managed_files or user_scope is None:
        return managed_files
    try:
        shared = os.path.realpath(project_root) == os.path.realpath(Path.home())
    except (OSError, ValueError):
        shared = False
    if not shared:
        return managed_files
    lock_root = _other_scope_root(user_scope=user_scope)
    claims = _other_scope_claims(lock_root)
    if claims is _UNREADABLE:
        roots = other_scope_roots(user_scope=user_scope)
        kept = {path for path in managed_files if any(_below(path, root) for root in roots)}
        _name_kept_for_unreadable(kept, lock_root, user_scope=user_scope)
        return managed_files - kept
    if claims is None:
        return managed_files
    return {path for path in managed_files if not _covered(path, claims)}


def _below(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def other_scope_roots(*, user_scope: bool) -> frozenset[str]:
    """The HOME-relative roots the other install scope may deploy to (the caller's inverted).

    From the KNOWN_TARGETS owner table: each target's root for the other scope
    as this environment resolves it AND, at user scope, its default root, so a
    file deployed before a root variable (CODEX_HOME, COPILOT_HOME, ...) moved is
    still the other scope's (fail closed).
    """
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots = set()
    for profile in KNOWN_TARGETS.values():
        try:
            other = profile.for_scope(user_scope=not user_scope)
        except Exception:
            other = None
        candidates = [getattr(other, "root_dir", None)]
        if not user_scope and getattr(profile, "user_supported", True):
            candidates.append(profile.user_root_dir or profile.root_dir)  # default user root
        roots.update(str(root).replace("\\", "/") for root in candidates if root)
    return frozenset(roots)


def _name_kept_for_unreadable(kept: set, lock_root: Path, *, user_scope: bool) -> None:
    """Name each file kept for an unreadable other-scope lock once per command.

    Packages are cleaned one by one, so a later package's kept files get their own
    line; the repair step is printed once per lockfile (#5622 review, I7/I9).
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import SHARED_SCOPE_LOCKFILE_UNREADABLE, kept_note
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    if not kept:
        return
    memo = invocation_memo("hook-shared-scope-kept")
    key = os.fspath(lock_root)
    named = memo.setdefault(key, set()) if memo is not None else set()
    first, kept = not named, set(kept) - named
    if not kept:
        return
    named |= kept
    # Every file is named: this command drops its record, so only the user can retire them.
    shown = ", ".join(printable_ascii_text(path) for path in sorted(kept))
    lockfile = printable_ascii_text(os.path.join(key, "apm.lock.yaml"))
    remedy = SHARED_SCOPE_LOCKFILE_UNREADABLE.bind(lockfile=lockfile)
    # The other scope repairs its own lockfile: -g for user scope, plain for HOME.
    remedy = remedy if user_scope else remedy.with_command("apm install -g")
    _rich_warning(
        kept_note(
            f"{len(kept)} deployed file(s) the other install scope may still use ({shown})",
            f"its lockfile {lockfile} is unreadable",
            remedy.sentence() + " Then delete any of these files no install scope uses."
            if first
            else "Once that lockfile is repaired, delete any of these no install scope uses.",
        ),
        symbol="warning",
    )


def other_scope_owner(target, json_path: Path, *, user_scope: bool) -> SharedScopeOwner:
    """What the other install scope owns in *json_path* when both scopes share it.

    ``NO_SHARED_OWNER`` when the other scope's config for *target* is a
    different file. An unreadable lockfile of the other scope makes the file
    refused: ``unreadable`` names that lockfile.
    """
    other_config = _other_scope_config(target, json_path, user_scope=user_scope)
    if other_config is None or not _same_file(json_path, other_config):
        return NO_SHARED_OWNER
    root = _other_scope_root(user_scope=user_scope)
    if not _declares_target(root, getattr(target, "name", "")):
        return NO_SHARED_OWNER  # the other scope deploys nothing to this target
    owner = _lockfile_owner(root)
    return replace(owner, retiring_user_scope=user_scope, root_dir=getattr(target, "root_dir", ""))


def _declares_target(manifest_root: Path, name: str) -> bool:
    """Whether the other scope may deploy to *name*: false only for an explicit list without it."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import ManifestTargetDeclaration
    from apm_cli.utils.yaml_io import load_yaml

    try:
        path = manifest_file(manifest_root)
        declaration = ManifestTargetDeclaration.from_mapping(load_yaml(path), path)
        restricted = declaration.restriction() is not None
        declared = declaration.canonical
    except Exception:
        return True
    if not restricted:
        return True  # auto-detected, legacy all or unreadable targets: protect conservatively
    return name in declared


def retirement_keep(target, json_path: Path, markers: frozenset[str]):
    """The entries a package-scoped retirement in *json_path* must keep (#5595).

    The other scope sharing the config keeps its own entries
    (:meth:`SharedScopeOwner.keeps`). ``None`` when that scope's lockfile is
    unreadable: the retirement refuses.
    """
    from apm_cli.integration.hook_ownership import LocalBundleMarkers, target_user_scope

    if isinstance(markers, LocalBundleMarkers):
        return NO_SHARED_OWNER.keeps  # a local bundle is never another scope's dependency
    shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    return None if shared.unreadable is not None else shared.keeps


def unreadable_shared_lockfiles(
    project_root: Path, *, user_scope: bool, targets: Collection[str] | None = None
) -> list[tuple[Path, Path]]:
    """Each shared merged hook config whose other scope's lockfile is unreadable, and that lock.

    A command that would clean such a config refuses before any change: the
    other scope's entries cannot be told from its own (#5595). *targets* (the
    target names the command cleans; ``None`` for all) keeps a config the
    command never touches from blocking it.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    named = []
    for name, config in _MERGE_HOOK_TARGETS.items():
        if targets is not None and name not in targets:
            continue
        profile = KNOWN_TARGETS.get(name)
        # A target whose user root cannot resolve (a relative CODEX_HOME) is
        # skipped, so it never blocks another target's cleanup.
        target = (
            scoped_profile_or_none(profile, user_scope=user_scope) if profile is not None else None
        )
        if target is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        if not json_path.exists():
            continue
        owner = other_scope_owner(target, json_path, user_scope=user_scope)
        if owner.unreadable is not None:
            named.append((json_path, owner.unreadable))
    return named


def refuse_unreadable_shared_lockfile(
    project_root: Path, logger, *, user_scope: bool, targets: Collection[str] | None = None
) -> bool:
    """Name every shared config :func:`unreadable_shared_lockfiles` finds; return whether any."""
    named = unreadable_shared_lockfiles(project_root, user_scope=user_scope, targets=targets)
    for config, lockfile in named:
        logger.warning(
            f"Refusing to clean a hook config another scope shares: {config} "
            f"(shared with the lockfile {lockfile})"
        )
    if named:
        from apm_cli.core.remediation import SHARED_SCOPE_LOCKFILE_UNREADABLE

        # The other scope repairs its own lockfile: -g for user scope, plain for HOME.
        remedy = SHARED_SCOPE_LOCKFILE_UNREADABLE.bind(lockfile=named[0][1])
        if not user_scope:
            remedy = remedy.with_command("apm install -g")
        logger.error(
            "Stopped: another install scope's lockfile is unreadable, so its hook entries "
            f"cannot be told apart; nothing was changed. {remedy.sentence()}"
        )
    return bool(named)


def special_merged_hook_configs(
    project_root: Path, *, user_scope: bool, targets: Collection[str] | None = None
) -> list[Path]:
    """Each existing merged hook config that is not a regular file (a FIFO, socket, device).

    Read through the one non-blocking owner, ``path_security.open_regular_file``,
    so the probe itself never waits on a FIFO (#5561, R122). A link is followed,
    as merge and cleanup do; a missing or dangling path is left to them.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none
    from apm_cli.utils.path_security import NotRegularFileError, open_regular_file

    special = []
    for name, config in _MERGE_HOOK_TARGETS.items():
        if targets is not None and name not in targets:
            continue  # cleanup never touches a target outside its selection
        profile = KNOWN_TARGETS.get(name)
        target = (
            scoped_profile_or_none(profile, user_scope=user_scope) if profile is not None else None
        )
        if target is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        if not os.path.lexists(json_path):
            continue
        try:
            with open_regular_file(json_path, follow_links=True):
                pass
        except NotRegularFileError:
            special.append(json_path)
        except OSError:
            continue
    return special


def refuse_special_merged_hook_configs(
    project_root: Path, logger, *, user_scope: bool, targets: Collection[str] | None = None
) -> bool:
    """Name each non-regular merged hook config before any change; return whether any.

    Uninstall would otherwise remove packages, the manifest and lock rows and
    only then fail to clean that config (R81/R101, R93).
    """
    from apm_cli.integration.hook_ownership import special_hook_config_refusal

    special = special_merged_hook_configs(project_root, user_scope=user_scope, targets=targets)
    for path in special:
        logger.error(
            special_hook_config_refusal(
                path, project_root, user_scope=user_scope, subject="clean hooks from a config"
            )
        )
    if special:
        logger.progress("Nothing was changed.")
    return bool(special)
