"""Hook entries in a merged config that two install scopes share (#5595).

A project rooted at the home directory and user scope (``-g``) both merge
their hooks into the same file, ``~/.claude/settings.json``. Each scope owns
only the entries its own lockfile records: cleanup in one scope keeps every
entry the other scope's lockfile records, and never deletes the shared file
while the other scope still records a dependency. The other scope is the one
the caller did not declare (``TargetProfile.user_scope``, #5587); sharing is
decided by both scopes' config paths naming the same file, never by the
project root being HOME alone. Ownership is what each scope's lockfile
records: an entry only the other scope records stays whatever its command
text says, and a ``targets:`` edit without a reinstall changes nothing.
"""

from __future__ import annotations

import json
import os
import re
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
    # Marker -> the other scope's installed sources of that marker (#5641).
    sources: tuple[tuple[str, Path], ...] = ()
    # The markers the retiring scope records; ``None`` when unknown (unreadable).
    retiring_markers: frozenset[str] | None = None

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
        if self.retiring_markers is not None and marker not in self.retiring_markers:
            # Only the other scope recorded it: its text never decides (#5595 (1)).
            return True
        form = entry_scope_form(entry, self.root_dir)
        if form is None:
            # Both scopes render an inline entry alike: it stays only while the other
            # scope's installed package still ships it (#5641).
            return self.claims_inline(entry, marker)
        return form != ("user" if self.retiring_user_scope else "project")

    def _shipped(self, marker: str) -> frozenset[str] | None:
        """Every command the other scope's readable sources of *marker* ship, or ``None``."""
        found = [
            commands
            for owner, root in self.sources
            if owner == marker and (commands := _shipped_commands(root)) is not None
        ]
        return frozenset().union(*found) if found else None

    def claims_inline(self, entry: dict, marker: str) -> bool:
        """Whether the other scope's installed sources of *marker* still ship *entry*.

        Every command of the entry must equal (parsed, not by text) a command
        in a hook file of those sources. A marker with no readable source keeps
        the entry (fail closed: one the other scope may still own is never removed).
        """
        shipped = self._shipped(marker)
        return shipped is None or all(command in shipped for command in _commands(entry))

    def unverified(self, entry: object) -> bool:
        """Whether *entry* is kept only because the other scope's source is unreadable (#5641)."""
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        return (
            marker in self.markers
            and entry_scope_form(entry, self.root_dir) is None
            and self._shipped(marker) is None
        )


NO_SHARED_OWNER = SharedScopeOwner()


def entry_scope_form(entry: dict, root_dir: str) -> str | None:
    """``"project"``, ``"user"`` or ``None`` (scope-neutral) for one merged hook entry.

    Only the script reference APM rewrote (``<root>/hooks/...``) differs between
    the two scopes' renderings of one package. Any other text, even one naming
    ``$CLAUDE_PROJECT_DIR`` or ``.claude/``, is the package's own command and
    never decides a scope (#5650); a neutral entry is judged by the lockfiles.
    """
    from apm_cli.integration.hook_integrator import CLAUDE_PROJECT_DIR

    text = json.dumps({key: value for key, value in entry.items() if key != "_apm_source"})
    # Windows renders backslashes (JSON-escaped as two); classify one separator (#5637).
    text = text.replace("\\\\", "/")
    script = root_dir.strip("/") + "/hooks/"
    # Only a reference to a script APM deployed under the shared root counts.
    named = re.findall(re.escape(script) + r"([^\s\"'\\$`;|&<>()]+)", text) if root_dir else []
    if not any((Path.home() / script / name).is_file() for name in named):
        return None
    if re.search(re.escape(CLAUDE_PROJECT_DIR) + r'\}?(?:\\")?/' + re.escape(script), text):
        return "project"
    # A project rendering references the scripts relatively; a user one under a path.
    relative = re.search(r"(?<![\w/.~$}-])" + re.escape(script), text)
    return "project" if relative else "user"


def _commands(value: object):
    """Every hook ``command`` string inside a merged entry."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "command" and isinstance(item, str):
                yield item
            else:
                yield from _commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from _commands(item)


_SHIPPED_MEMO = "hook-shared-scope-shipped-commands"


def _read_hook_source(path: Path) -> object:
    """Parse one hook source file; a special file (FIFO, device) raises, never blocks."""
    import stat

    from apm_cli.integration.user_config_reader import parse_strict_json
    from apm_cli.utils.path_security import open_regular_file

    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(f"{path} is not a regular file")
    with open_regular_file(path) as handle:
        return parse_strict_json(handle.read(), path)  # one parse owner (#5596)


def _shipped_commands(root: Path) -> frozenset[str] | None:
    """Every hook command an installed package (or ``.apm`` root) ships.

    ``None`` (unknown, so callers fail closed) when the root is missing or any
    of its hook files cannot be read or parsed, a special file included; an
    empty set for a readable root that ships no hooks. Files are found by the
    hook owner (``HookIntegrator.find_hook_files``), parsed, and their commands
    read through the canonical grammar (``hook_contract.walk_hook_commands``:
    every accepted command key), so a command compares by value whatever its
    JSON escaping or source key. Computed once per command invocation.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.hook_contract import walk_hook_commands
    from apm_cli.integration.hook_integrator import HookIntegrator

    memo = invocation_memo(_SHIPPED_MEMO)
    key = str(root)
    if memo is not None and key in memo:
        return memo[key]
    result: frozenset[str] | None
    try:
        if not root.is_dir():
            raise OSError(f"{root} is missing")
        commands: set[str] = set()
        for path in HookIntegrator().find_hook_files(root):
            document = _read_hook_source(path)
            commands.update(declaration.command for declaration in walk_hook_commands(document))
        result = frozenset(commands)
    except (OSError, UnicodeError, ValueError):
        result = None
    if memo is not None:
        memo[key] = result
    return result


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
    import stat

    # A FIFO or device is never opened (a read would block): it is unreadable.
    if os.path.lexists(lockfile_path) and not stat.S_ISREG(os.stat(lockfile_path).st_mode):
        raise OSError(f"{lockfile_path} is not a regular file")
    lockfile = LockFile.read(lockfile_path)
    if lockfile is None:
        raise ValueError(f"unreadable lockfile {lockfile_path}")
    return lockfile_path, lockfile


_SCOPE_MEMO = "hook-shared-scope-projections"


def _scope_signature(lock_root: Path) -> tuple:
    """Stat of one scope's lockfile and manifest: a rewrite in the command changes it."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.deps.lockfile import resolve_lockfile_path_for_read

    signature = []
    for path in (
        resolve_lockfile_path_for_read(lock_root, read_only=True),
        manifest_file(lock_root),
    ):
        try:
            st = os.stat(path)
            signature.append((str(path), st.st_mtime_ns, st.st_size, st.st_ino))
        except (OSError, ValueError):
            signature.append((str(path), None))
    return tuple(signature)


def _scope_projection(lock_root: Path):
    """``(path, lockfile, owner)`` of one scope; ``lockfile`` ``None`` when absent.

    Raises when the lockfile is unreadable. Read and projected once per command
    invocation and scope (not per package and target), keyed by the lockfile's
    and manifest's stat so a rewrite within the command is read again.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_SCOPE_MEMO)
    key = _scope_signature(lock_root)
    if memo is not None and key in memo:
        cached = memo[key]
    else:
        try:
            path, lockfile = _read_other_lockfile(lock_root)
            cached = (path, lockfile, None if lockfile is None else _markers(lockfile, lock_root))
        except Exception as exc:
            cached = exc
        if memo is not None:
            memo[key] = cached
    if isinstance(cached, Exception):
        raise cached
    return cached


def _lockfile_owner(lock_root: Path) -> SharedScopeOwner:
    """Hook markers of every dependency and root-local source the lockfile records."""
    lockfile_path = None
    try:
        lockfile_path, lockfile, owner = _scope_projection(lock_root)
        return NO_SHARED_OWNER if lockfile is None else owner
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


def _dependency_markers(locked, apm_modules: Path) -> set[str]:
    """The hook source markers one locked dependency's entries carry."""
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    dependency = locked.to_dependency_ref()
    # Entries written before collision-resistant markers carry the leaf name.
    return {
        dependency_hook_source_marker(dependency),
        dependency.get_install_path(apm_modules).name,
    }


def _markers(lockfile, lock_root: Path) -> SharedScopeOwner:
    """The scope's recorded markers, their installed sources and its file claim.

    Protection comes from what the lockfile records, never from the manifest's
    current ``targets:`` (#5595 (2)). Merged hook configs are never recorded in
    ``deployed_files``, so recorded paths cannot prove which targets a
    dependency's hooks reach: every recorded dependency counts on every target.
    """
    apm_modules = lock_root / "apm_modules"
    # The scope's own root-local hooks are its entries too (#5595). The
    # synthesized root-local self-entry has no dependency marker; these cover it.
    markers: set[str] = _root_local_markers(lock_root)
    sources = [(marker, lock_root) for marker in markers]
    dependencies = lockfile.get_package_dependencies()
    for locked in dependencies:
        install_path = locked.to_dependency_ref().get_install_path(apm_modules)
        for marker in _dependency_markers(locked, apm_modules):
            markers.add(marker)
            sources.append((marker, install_path))
    claims = bool(dependencies) or bool(lockfile.local_deployed_files)
    return SharedScopeOwner(frozenset(markers), claims, sources=tuple(sources))


def note_retiring_dependencies(dependencies, lock_root: Path) -> None:
    """Remember the markers a command retires before it rewrites its lockfile.

    Prune commits its lockfile before hook reconciliation; the retiring scope
    still recorded these dependencies when the command began (#5595 (1)).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("hook_retiring_markers")
    if memo is None:
        return
    apm_modules = lock_root / "apm_modules"
    for locked in dependencies:
        for marker in _dependency_markers(locked, apm_modules):
            memo[marker] = True


def _retiring_markers(lock_root: Path) -> frozenset[str] | None:
    """Every marker the retiring scope records or retired in this command; ``None`` if unknown."""
    from apm_cli.core.invocation_memo import invocation_memo

    try:
        _path, lockfile, owner = _scope_projection(lock_root)
    except Exception:
        return None
    noted = frozenset(invocation_memo("hook_retiring_markers") or ())
    return noted if lockfile is None else owner.markers | noted


def removed_markers(lock_root: Path, survivors) -> frozenset[str]:
    """Markers the scope's on-disk lockfile records that the post-removal *survivors* lose.

    Uninstall flushes its lockfile last, so during cleanup the file on disk still
    records the removed dependencies (R149). Empty when either side is unknown.
    """
    try:
        _path, lockfile, owner = _scope_projection(lock_root)
    except Exception:
        return frozenset()
    if lockfile is None or survivors is None:
        return frozenset()
    return owner.markers - _markers(survivors, lock_root).markers


def _covered(path: str, claims, directories) -> bool:
    """True when *path* is an exact claim or sits under a directory claim.

    Looks up each ancestor prefix of *path* in the *directories* set, so the
    cost is O(depth) per path, not O(len(claims)).
    """
    if path in claims:
        return True
    end = path.find("/")
    while end != -1:
        if path[: end + 1] in directories:
            return True
        end = path.find("/", end + 1)
    return False


def drop_other_scope_files(managed_files, project_root: Path, *, user_scope: bool | None) -> set:
    """*managed_files* without the files the other scope sharing HOME still records (#5595).

    A project rooted at HOME and user scope deploy to the same tree, so a
    package installed in both records the same hook scripts; deleting them for
    one scope would leave the other scope's kept entries running a missing
    script. An unreadable other lockfile keeps every file (fail closed).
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
    try:
        _path, lockfile, _owner = _scope_projection(lock_root)
    except Exception:
        return set()
    if lockfile is None:
        return managed_files
    claims = frozenset(
        path for locked in lockfile.get_all_dependencies() for path in locked.deployed_files
    ) | frozenset(lockfile.local_deployed_files)
    directories = frozenset(claim for claim in claims if claim.endswith("/"))
    return {path for path in managed_files if not _covered(path, claims, directories)}


def other_scope_owner(target, json_path: Path, *, user_scope: bool) -> SharedScopeOwner:
    """What the other install scope owns in *json_path* when both scopes share it.

    ``NO_SHARED_OWNER`` when the other scope's config for *target* is a
    different file. An unreadable lockfile of the other scope makes the file
    refused: ``unreadable`` names that lockfile.
    """
    other_config = _other_scope_config(target, json_path, user_scope=user_scope)
    if other_config is None or not _same_file(json_path, other_config):
        return NO_SHARED_OWNER
    root_dir = getattr(target, "root_dir", "")
    owner = _lockfile_owner(_other_scope_root(user_scope=user_scope))
    retiring = _retiring_markers(_other_scope_root(user_scope=not user_scope))
    return replace(
        owner, retiring_user_scope=user_scope, root_dir=root_dir, retiring_markers=retiring
    )


def own_scope_hook_projection(projection: bytes, targets, rel: str, config_path: Path) -> bytes:
    """*projection* without the entries the other scope sharing *config_path* owns (#5658).

    *projection* is the APM-owned slice of the merged config or its canonical
    ownership sidecar: ``{event: [entries carrying _apm_source]}``.

    Audit compares one scope's rendering against a merged config two scopes
    share; the other scope's entries are judged by the same owner uninstall
    and prune keep them by (:meth:`SharedScopeOwner.keeps`), so each scope's
    audit judges only its own entries. An entry both scopes claim (one package,
    one scope-neutral rendering) stays in both audits, so an edit fails both.
    Nothing is deduplicated: a duplicated owned entry still compares as two.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import target_user_scope

    target = next(
        (
            candidate
            for candidate in targets
            if (config := _MERGE_HOOK_TARGETS.get(getattr(candidate, "name", ""))) is not None
            and f"{str(getattr(candidate, 'root_dir', '')).rstrip('/')}/{config.config_filename}"
            == rel
        ),
        None,
    )
    if target is None:
        return projection
    owner = other_scope_owner(target, config_path, user_scope=target_user_scope(target))
    if not owner.markers:
        return projection
    entries = json.loads(projection)
    kept: dict[str, object] = {}
    for event, rows in entries.items():
        if not isinstance(rows, list):
            kept[event] = rows  # a sidecar's non-list value compares as written
            continue
        for entry in rows:
            if not _other_scope_only(owner, entry):
                kept.setdefault(event, []).append(entry)
    return json.dumps(
        {event: rows for event, rows in kept.items() if rows}, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _other_scope_only(owner: SharedScopeOwner, entry: object) -> bool:
    """Whether *entry* is proven the other scope's and this scope does not claim it (#5658)."""
    if not owner.keeps(entry):
        return False
    claimed = owner.retiring_markers
    if claimed is None or entry.get("_apm_source") not in claimed:
        return True
    return entry_scope_form(entry, owner.root_dir) is not None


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


def unreadable_shared_lockfiles(project_root: Path, *, user_scope: bool) -> list[tuple[Path, Path]]:
    """Each shared merged hook config whose other scope's lockfile is unreadable, and that lock.

    A command that would clean such a config refuses before any change: the
    other scope's entries cannot be told from its own (#5595).
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    named = []
    for name, config in _MERGE_HOOK_TARGETS.items():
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


def refuse_unreadable_shared_lockfile(project_root: Path, logger, *, user_scope: bool) -> bool:
    """Refuse in ONE line (config, lockfile, remedy, I9) when a shared config's other lock is unreadable."""
    named = unreadable_shared_lockfiles(project_root, user_scope=user_scope)
    if named:
        from apm_cli.core.remediation import SHARED_SCOPE_LOCKFILE_UNREADABLE

        # The other scope repairs its own lockfile: -g for user scope, plain for HOME.
        remedy = SHARED_SCOPE_LOCKFILE_UNREADABLE.bind(lockfile=named[0][1])
        if not user_scope:
            remedy = remedy.with_command("apm install -g")
        configs = ", ".join(str(config) for config, _lockfile in named)
        logger.error(
            f"Stopped: another install scope shares {configs} and its lockfile is unreadable, "
            f"so its hook entries cannot be told apart; nothing was changed. {remedy.sentence()}"
        )
    return bool(named)


def refuse_install_on_unreadable_lockfile(scope, logger, *, dry_run: bool) -> None:
    """Refuse install/update/lock before any write when the other scope's lockfile is unreadable.

    A project rooted at HOME and ``-g`` merge hooks into one config; with the
    other scope's lockfile unreadable its entries cannot be told apart, so
    install, update and lock exit 1 with nothing changed (#5645, R130).
    """
    from apm_cli.core.scope import InstallScope, get_deploy_root

    if dry_run or logger is None:
        return
    if refuse_unreadable_shared_lockfile(
        get_deploy_root(scope), logger, user_scope=scope is InstallScope.USER
    ):
        raise SystemExit(1)


def report_unverified_entries(hooks: dict, shared: SharedScopeOwner, config: Path, stats) -> None:
    """Name each entry a cleanup kept only because the other scope's source is unreadable.

    The entry may still be the other scope's, so it stays (fail closed). It is
    named once (kept_note) and counted in ``stats["kept_unverified"]``, apart
    from errors, so no caller reports it as an unreadable config (#5641).
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    for entries in hooks.values():
        for entry in entries if isinstance(entries, list) else ():
            if not shared.unverified(entry):
                continue
            commands = ", ".join(sorted(set(_commands(entry)))) or "an inline hook"
            subject = printable_ascii_text(
                f"hook entry '{commands}' of {entry['_apm_source']} in {config}"
            )
            _rich_warning(
                kept_note(
                    subject,
                    "the other install scope's copy of that package cannot be read, so APM "
                    "cannot tell whether that scope still ships it",
                    "Reinstall the package in the other scope (or remove it there), then retry.",
                ),
                symbol="warning",
            )
            stats["kept_unverified"] = stats.get("kept_unverified", 0) + 1
