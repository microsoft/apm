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

import copy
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
    # The shared config's target, to normalise source event names (#5659).
    target_name: str = ""
    # Marker -> the other scope's installed sources of that marker (#5641).
    sources: tuple[tuple[str, Path], ...] = ()
    # Targets the other scope's lockfile records deployments for; ``None`` when
    # unknown (every target stays protected).
    recorded_targets: frozenset[str] | None = None

    def keeps(self, entry: object, event: str | None = None) -> bool:
        """Whether *entry* is the other scope's and stays when this scope retires (#5595).

        One package installed in both scopes has one marker in both; its two
        renderings differ only in how a script is referenced (project form
        ``${CLAUDE_PROJECT_DIR}/...`` or a relative path; user form an absolute
        or home-anchored path). The retiring scope removes its own form; an
        inline entry both scopes render alike stays while the other scope still
        ships that exact binding (event, matcher and command, #5659); *event* is
        the config event the entry sits under (``None`` matches any event).
        """
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        if marker not in self.markers:
            return False
        form = entry_scope_form(entry, self.root_dir)
        if form is None:
            # Both scopes render an inline entry alike: it stays only while the other
            # scope's installed package still ships it (#5641).
            return self.claims_inline(entry, marker, event)
        return form != ("user" if self.retiring_user_scope else "project")

    def _shipped(self, marker: str) -> frozenset[Binding] | None:
        """Every binding the other scope's readable sources of *marker* ship, or ``None``."""
        found = [
            bindings
            for owner, root in self.sources
            if owner == marker
            and (bindings := _shipped_bindings(root, self.target_name)) is not None
        ]
        return frozenset().union(*found) if found else None

    def claims_inline(self, entry: dict, marker: str, event: str | None = None) -> bool:
        """Whether the other scope's installed sources of *marker* still ship *entry*.

        Every command of the entry, with its event and matcher, must equal
        (parsed, not by text) a binding in a hook file of those sources. A
        marker with no readable source keeps the entry (fail closed: one the
        other scope may still own is never removed).
        """
        shipped = self._shipped(marker)
        if shipped is None:
            return True
        matcher = _matcher_key(entry.get("matcher"))
        events = {
            (shipped_event, command)
            for shipped_event, shipped_matcher, command in shipped
            if shipped_matcher == matcher
        }
        wanted = _event_key(event, self.target_name) if event is not None else None
        return all(
            any(c == command and wanted in (None, e) for e, c in events)
            for command in _commands(entry)
        )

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
    """``"project"``, ``"user"`` or ``None`` (scope-neutral) for one merged hook entry."""
    from apm_cli.integration.hook_integrator import CLAUDE_PROJECT_DIR

    text = json.dumps({key: value for key, value in entry.items() if key != "_apm_source"})
    # Windows renders backslashes (JSON-escaped as two); classify one separator (#5637).
    text = text.replace("\\\\", "/")
    if not root_dir:
        return None
    # Only a rewritten script reference (<root>/hooks/...) tells the scopes apart;
    # other text naming CLAUDE_PROJECT_DIR or the root is the author's (#5659).
    scripts = re.escape(root_dir.strip("/") + "/hooks/")
    references = [text[: match.start()] for match in re.finditer(scripts, text)]
    if not references:
        return None
    # A project rendering anchors on CLAUDE_PROJECT_DIR or is relative; a user one is a path.
    project = re.compile(CLAUDE_PROJECT_DIR + r"\}?/$|(?:^|[^\w/.~$}%:-])$")
    return "project" if any(project.search(before) for before in references) else "user"


def _commands(value: object):
    """Every hook command string (any canonical command key) inside a merged entry."""
    from apm_cli.hook_contract import HOOK_COMMAND_KEYS

    if isinstance(value, dict):
        for key, item in value.items():
            if key in HOOK_COMMAND_KEYS and isinstance(item, str):
                yield item
            else:
                yield from _commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from _commands(item)


_SHIPPED_MEMO = "hook-shared-scope-shipped-bindings"

# (normalised event, normalised matcher, command): one rendered hook binding.
Binding = tuple[str, str, str]


def _event_key(event: str, target_name: str) -> str:
    """A source or config event name in the target's native vocabulary, case-folded."""
    from apm_cli.integration.hook_integrator import _HOOK_EVENT_MAP

    return _HOOK_EVENT_MAP.get(target_name, {}).get(event, event).lower()


def _matcher_key(matcher: object) -> str:
    """A matcher in one spelling: absent, empty and ``*`` all match every tool."""
    if matcher in (None, "", "*"):
        return ""
    return matcher if isinstance(matcher, str) else json.dumps(matcher, sort_keys=True)


def _rendered(target_name: str, entries: list, event: str, *, foreign: bool) -> list:
    """*entries* in the merged config's native schema, as the hook merge renders them."""
    from apm_cli.integration import hook_native_formats as native

    if target_name == "cursor":
        return native._to_cursor_hook_entries(entries, event, foreign=foreign)
    if target_name == "antigravity":
        return native._to_antigravity_hook_entries(entries, event)
    render = {
        "claude": native._to_claude_hook_entries,
        "codex": native._to_codex_hook_entries,
        "gemini": native._to_gemini_hook_entries,
    }.get(target_name)
    return render(entries) if render is not None else entries


def _source_bindings(document: object, target_name: str):
    """Each (event, matcher, command) a hook source document renders for *target_name*.

    The source is rendered exactly as the hook merge renders it (event alias,
    native schema and matcher), so a binding compares with a config entry by
    value. Raises ``ValueError`` for a document the merge would not deploy.
    """
    from apm_cli.integration.hook_integrator import _HOOK_EVENT_MAP

    if not isinstance(document, dict):
        raise ValueError("hook source is not a JSON object")
    hooks = document.get("hooks", document)
    if not isinstance(hooks, dict):
        raise ValueError("hooks must be a JSON object")
    event_map = _HOOK_EVENT_MAP.get(target_name, {})
    for raw_event, entries in hooks.items():
        if not isinstance(entries, list) or not entries:
            continue
        event = event_map.get(raw_event, raw_event)
        foreign = raw_event in event_map
        for entry in _rendered(target_name, copy.deepcopy(entries), event, foreign=foreign):
            if isinstance(entry, dict):
                matcher = _matcher_key(entry.get("matcher"))
                for command in _commands(entry):
                    yield _event_key(event, target_name), matcher, command


def _read_hook_source(path: Path) -> object:
    """Parse one package-shipped hook source; a link or special file raises, never blocks."""
    from apm_cli.integration.user_config_reader import parse_strict_json
    from apm_cli.utils.path_security import open_regular_file

    with open_regular_file(path) as handle:
        return parse_strict_json(handle.read(), path)


def _shipped_bindings(root: Path, target_name: str) -> frozenset[Binding] | None:
    """Every hook binding an installed package (or ``.apm`` root) ships.

    ``None`` (unknown, so callers fail closed) when the root is missing or any
    of its hook files cannot be read or parsed, a special file included; an
    empty set for a readable root that ships no hooks. Files are found by the
    hook owner (``HookIntegrator.find_hook_files``), parsed, and their commands
    rendered as the merge renders them for *target_name* (every accepted
    command key, with the event and matcher each is bound to), so a binding
    compares by value whatever its JSON escaping or source key (#5641, #5659).
    Computed once per command invocation.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.hook_integrator import HookIntegrator

    memo = invocation_memo(_SHIPPED_MEMO)
    key = (str(root), target_name)
    if memo is not None and key in memo:
        return memo[key]
    result: frozenset[Binding] | None
    try:
        if not root.is_dir():
            raise OSError(f"{root} is missing")
        bindings: set[Binding] = set()
        for path in HookIntegrator().find_hook_files(root):
            bindings.update(_source_bindings(_read_hook_source(path), target_name))
        result = frozenset(bindings)
    except (OSError, UnicodeError, ValueError, LookupError, TypeError):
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
    # LockFile.read never opens a FIFO, socket or device (deps/lockfile_regular, #5622):
    # it raises, so the lockfile is unreadable and the shared config refused.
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
    from apm_cli.core.scope import InstallScope, home_project_owns_root_local, is_user_scope_root
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    apm_modules = lock_root / "apm_modules"
    # The scope's own root-local hooks are its entries too (#5595), except at
    # user scope when ~/.apm/ is a HOME project's: -g owns none of it (#5646).
    user_skips = is_user_scope_root(lock_root) and home_project_owns_root_local(InstallScope.USER)
    markers: set[str] = set() if user_skips else _root_local_markers(lock_root)
    sources = [(marker, lock_root) for marker in markers]
    # The synthesized root-local self-entry has no dependency marker; the
    # root-local markers above cover it (#5595).
    dependencies = lockfile.get_package_dependencies()
    for locked in dependencies:
        dependency = locked.to_dependency_ref()
        install_path = dependency.get_install_path(apm_modules)
        # Entries written before collision-resistant markers carry the leaf name.
        for marker in (dependency_hook_source_marker(dependency), install_path.name):
            markers.add(marker)
            sources.append((marker, install_path))
    claims = bool(dependencies) or bool(lockfile.local_deployed_files)
    return SharedScopeOwner(
        frozenset(markers),
        claims,
        sources=tuple(sources),
        recorded_targets=_recorded_targets(lockfile),
    )


def _recorded_targets(lockfile) -> frozenset[str] | None:
    """The targets *lockfile*'s deployment rows name (``None`` when unreadable).

    A row whose target cannot be attributed adds nothing; the manifest's
    declared targets still protect it (:func:`_declares_target`).
    """
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET, DeploymentLedgerCodec

    try:
        records = DeploymentLedgerCodec.from_lockfile(lockfile).records.values()
        return frozenset(record.locator.target for record in records) - {UNATTRIBUTED_TARGET}
    except Exception:
        return None


_UNREADABLE = object()


def _covered(path: str, claims: tuple[frozenset[str], ...]) -> bool:
    """Whether *path* is claimed, lies below a directory claim, or is a directory holding one.

    O(path depth). A retiring directory that still holds a claimed path is the
    other scope's too: cleanup's deferred directory pass would otherwise rmtree
    the claimed file with it (#5678 review).
    """
    files, dirs, holders = claims
    path = path.rstrip("/")  # a directory claim may be spelled with or without "/"
    if path in files or path + "/" in holders:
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
            # Any claim may be a directory, slash or not; a file has no descendants anyway.
            dirs = frozenset(path.rstrip("/") + "/" for path in paths)
            holders = frozenset(
                "/".join(parts[:depth]) + "/"
                for parts in (path.rstrip("/").split("/") for path in paths)
                for depth in range(1, len(parts))
            )
            index = (frozenset(path.rstrip("/") for path in paths), dirs, holders)
    if memo is not None:
        memo[key] = (signature, index)
    return index


def _shares_home(project_root: Path, user_scope: bool | None) -> bool:
    """Whether *project_root* is HOME, so the other install scope deploys to the same tree."""
    if user_scope is None:
        return False
    try:
        return os.path.realpath(project_root) == os.path.realpath(Path.home())
    except (OSError, ValueError):
        return False


def other_scope_claim(project_root: Path, *, user_scope: bool | None):
    """A predicate: does the other scope sharing HOME record this path (#5595)?

    Decided once per call site: a project not rooted at HOME, or an unknown
    *user_scope*, never shares a file. An unreadable other lockfile claims
    every path below a root the other scope deploys to (fail closed;
    :func:`drop_other_scope_files` names them, I7). Lookups are O(path depth).
    """
    if not _shares_home(project_root, user_scope):
        return lambda _path: False
    claims = _other_scope_claims(_other_scope_root(user_scope=user_scope))
    if claims is _UNREADABLE:
        roots = other_scope_roots(user_scope=user_scope)
        return lambda path: any(_below(path, root) for root in roots)
    if claims is None:
        return lambda _path: False
    return lambda path: _covered(path, claims)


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
    if not managed_files or not _shares_home(project_root, user_scope):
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
    name = getattr(target, "name", "")
    owner = _lockfile_owner(root)
    # Protection follows what the other scope recorded, not only its current
    # targets: a manifest edit without a reinstall keeps its entries (#5659).
    recorded = owner.recorded_targets is None or name in owner.recorded_targets
    if owner.unreadable is None and not (recorded or _declares_target(root, name)):
        return NO_SHARED_OWNER  # the other scope deploys nothing to this target
    return replace(
        owner,
        retiring_user_scope=user_scope,
        root_dir=getattr(target, "root_dir", ""),
        target_name=getattr(target, "name", ""),
    )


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
    """Refuse in ONE line (config, lockfile, remedy, I9) when a shared config's other lock is unreadable.

    *targets* (the target names the command cleans; ``None`` for all) keeps a
    config the command never touches from blocking it (#5622).
    """
    named = unreadable_shared_lockfiles(project_root, user_scope=user_scope, targets=targets)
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


def retire_user_scope_root_local(project_root: Path, targets, dependency_claimed=frozenset()):
    """Retire ``-g``'s own earlier renderings of the HOME project's ``~/.apm/`` hooks (#5646).

    Only an entry proven to be ``-g``'s earlier root-local deployment goes:
    every command runs a script whose resolved path the user lock's own
    root-local rows (``local_deployed_files``) claim. Inline commands render
    alike in both scopes and a marker or text never decides, so a current
    ``-g`` dependency spelling the project's marker, or a project hook whose
    text mentions ``$HOME``, stays. A refused config link is a per-target
    failure the caller names, never an install failure. A path a dependency of
    this install now claims (*dependency_claimed*, rows relative to HOME) is
    that dependency's, so its entry is never retired as the earlier copy.
    """
    from apm_cli.utils.path_security import PathTraversalError

    markers = frozenset(_root_local_markers(Path.home()))
    current = {os.path.realpath(Path(project_root) / row) for row in dependency_claimed}
    claimed = _user_root_local_claims(Path(project_root)) - current
    stats = {"files_removed": 0, "errors": 0, "failed_paths": [], "failed_targets": []}
    stats["deleted_paths"] = []
    if not claimed:
        return stats

    def earlier_copy(entry: object) -> bool:
        commands = list(_entry_commands(entry))
        for command in commands:
            paths = _script_paths(command, Path(project_root))
            if not paths or any(path not in claimed for path in paths):
                return False
        return bool(commands)

    for target in targets:
        if not _sidecar_names_local(project_root, target):
            continue
        try:
            result = retire_marker_entries(project_root, [target], markers, retire=earlier_copy)
        except (PathTraversalError, OSError):
            config = _config_path_shown(target)
            result = {"errors": 1, "failed_paths": [config], "failed_targets": [target.name]}
        stats["errors"] += result.get("errors", 0)
        stats["failed_paths"] += list(result.get("failed_paths", []))
        stats["failed_targets"] += list(result.get("failed_targets", []))
        stats["deleted_paths"] += list(result.get("deleted_paths", []))
    return stats


def _kept_by(owned, retire):
    """An entry stays when the other scope owns it or *retire* declines it."""

    def kept(entry: object, event: str | None = None) -> bool:
        # *owned* matches the full binding, so it takes the config event (#5659).
        return owned(entry, event) or (retire is not None and not retire(entry))

    return kept


def retire_marker_entries(
    project_root: Path,
    targets,
    markers: frozenset[str],
    *,
    dry_run=False,
    retire=None,
    keep_events=(),
) -> dict:
    """Remove *markers*' entries from each merged target config; the one retire loop.

    The other scope's entries stay (:func:`retirement_keep`, #5595); with
    *retire*, only the entries it accepts go (#5646); Claude entries under a
    refused *keep_events* stay (#5584). A config the removal
    empties is reported in ``deleted_paths``; a target that fails names its
    config and sidecar in ``failed_paths``.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import clean_source_entries, target_user_scope
    from apm_cli.utils.paths import portable_relpath

    stats: dict = {
        "files_removed": 0, "errors": 0, "failed_targets": [], "failed_paths": [],
        "deleted_paths": [],
    }  # fmt: skip
    for target in targets:
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        sidecar = json_path.parent / _APM_HOOKS_SIDECAR
        # (errors, parse refusals) so far: a refusal names its own paths (#5609, I7).
        mark, existed = (stats["errors"], len(stats.get("refusals", []))), json_path.exists()
        owned = retirement_keep(target, json_path, markers)
        if owned is None:
            stats["errors"] += 1
        else:
            kept = _kept_by(owned, retire)
            clean_source_entries(
                json_path, markers, stats, container=config.event_container_key,
                sidecar_path=sidecar, dry_run=dry_run, defaults=config.top_level_defaults,
                root=hook_cleanup_root(target, project_root),
                user_scope=target_user_scope(target), keep=kept,
                keep_events=frozenset(keep_events if target.name == "claude" else ()),
            )  # fmt: skip
        if existed and not dry_run and not json_path.exists():
            stats["deleted_paths"].append(portable_relpath(json_path, project_root))
        if stats["errors"] != mark[0]:
            stats["failed_targets"].append(target.name)
            for path in (json_path, sidecar):
                stats["failed_paths"].append(portable_relpath(path, project_root))
            if len(stats.get("refusals", [])) != mark[1]:
                stats.setdefault("refused_paths", []).extend(stats["failed_paths"][-2:])
    return stats


def _config_path_shown(target) -> str:
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    name = config.config_filename if config is not None else ""
    return f"{target.root_dir}/{name}".strip("/")


def _user_root_local_claims(project_root: Path) -> frozenset[str]:
    """Resolved paths the user lock's root-local rows claim (an earlier ``-g`` deployment)."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(get_apm_home()))
    except Exception:
        return frozenset()
    rows = lock.local_deployed_files if lock is not None else []
    return frozenset(os.path.realpath(project_root / row) for row in rows)


_SCRIPT_PATH = re.compile(
    r"(?:\$\{?[A-Za-z_]\w*\}?|~)?[^\s\"'`]*\.(?:sh|bash|js|mjs|cjs|ts|py|ps1|cmd|bat)"
)
_INTERPRETERS = frozenset(
    {"bash", "sh", "zsh", "dash", "node", "deno", "bun", "python", "python3", "py", "ruby",
     "perl", "pwsh", "powershell", "cmd"}
)  # fmt: skip
_SHELL_OPERATORS = ("&&", "||", ";", "|", "`", "$(", "<", ">", "\n")
_COMMAND_KEYS = frozenset({"command", "bash", "powershell"})


def _entry_commands(value: object):
    """Every command string inside a merged entry, whatever its command key."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _COMMAND_KEYS and isinstance(item, str):
                yield item
            else:
                yield from _entry_commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from _entry_commands(item)


def _script_paths(command: str, project_root: Path) -> list[str] | None:
    """The resolved path of the script *command* executes; ``None`` when undecidable.

    Only the executed position counts (R135 anchoring): the command itself, or
    the first operand of a known interpreter (``bash x.sh``, ``pwsh -File
    x.ps1``), as one whole shell token that ends exactly in a script
    extension. A path merely mentioned (``echo .../own.sh``) or a longer name
    (``own.sh.backup``) is no script. A compound command, inline code
    (``-c``) or a variable this owner cannot resolve is undecidable.
    """
    import shlex

    text = command.replace("\\", "/")
    if any(operator in text for operator in _SHELL_OPERATORS):
        return None
    try:
        tokens = shlex.split(text)
    except ValueError:
        return None
    if not tokens:
        return []
    executed = tokens[0]
    if os.path.basename(executed).lower().removesuffix(".exe") in _INTERPRETERS:
        operands = tokens[1:]
        lowered = [operand.lower() for operand in operands]
        if any(flag in lowered for flag in ("-c", "-command", "/c", "-e", "--eval")):
            return None
        if "-file" in lowered:
            position = lowered.index("-file") + 1
            operands = operands[position : position + 1]
        operands = [operand for operand in operands if not operand.startswith("-")]
        if not operands:
            return []
        executed = operands[0]
    if not _SCRIPT_PATH.fullmatch(executed):
        return []
    home = str(Path.home())
    for variable in ("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR"):
        executed = executed.replace(variable, str(project_root))
    for variable in ("${HOME}", "$HOME"):
        executed = executed.replace(variable, home)
    if executed.startswith("~/"):
        executed = home + executed[1:]
    if "$" in executed:
        return None  # a variable this owner cannot resolve: never decide by guess
    path = Path(executed) if os.path.isabs(executed) else Path(project_root) / executed
    return [os.path.realpath(path)]


def _sidecar_names_local(project_root: Path, target) -> bool:
    """Whether *target*'s ownership sidecar records any root-local entry (cheap pre-check)."""
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS

    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if config is None:
        return False
    json_path = project_root / target.root_dir / config.config_filename
    sidecar = json_path.parent / _APM_HOOKS_SIDECAR
    if not os.path.lexists(sidecar):
        # A config written before the sidecar carries its markers inline: let the owner read it.
        return os.path.lexists(json_path)
    try:
        return not sidecar.is_file() or '"_local' in sidecar.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return True  # unreadable: let the owner refuse and name it


def refuse_install_on_unreadable_lockfile(ctx) -> None:
    """Refuse install/update before it writes a config the other scope shares, unreadably.

    A project rooted at HOME and ``-g`` merge hooks into one config; with the
    other scope's lockfile unreadable its entries cannot be told apart, so the
    run exits 1 and its transaction rolls back (#5645, R130). Only configs this
    run may write count: its resolved targets and the targets its own lockfile
    records (a dropped target is cleaned); otherwise it proceeds (R139, #5659).
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    if ctx.dry_run or ctx.lockfile_only:
        return
    # A programmatic caller without a logger still refuses (fail closed).
    if ctx.logger is None:
        from apm_cli.core.command_logger import InstallLogger

        logger = InstallLogger()
    else:
        logger = ctx.logger
    targets = {target.name for target in ctx.targets or ()}
    if ctx.existing_lockfile is not None:
        recorded = _recorded_targets(ctx.existing_lockfile)
        targets |= set(_MERGE_HOOK_TARGETS) if recorded is None else recorded
    if refuse_unreadable_shared_lockfile(
        ctx.project_root,
        logger,
        user_scope=ctx.scope is InstallScope.USER,
        targets=frozenset(targets),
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
