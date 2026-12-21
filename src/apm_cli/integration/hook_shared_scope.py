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

import copy
import json
import os
import posixpath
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
    # A dependency wipe's own root-local keep (#5655); None outside a wipe.
    root_keep: object = None
    # The markers the retiring scope records; ``None`` when unknown (unreadable).
    retiring_markers: frozenset[str] | None = None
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
        if self.root_keep is not None and self.root_keep(entry):
            return True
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
            return self.claims_inline(entry, marker, event)
        if form != ("user" if self.retiring_user_scope else "project"):
            return True  # the other scope's rendering: never demoted (R159d)
        # An author's text that only looks like a reference ('echo .claude/hooks/cache')
        # names no script APM deployed: it may be an inline entry both scopes render
        # alike, so it also stays while the other scope ships it (R159d, add-only).
        return not _names_deployed_script(entry, self.root_dir) and self.claims_inline(
            entry, marker, event
        )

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


def _names_deployed_script(entry: dict, root_dir: str) -> bool:
    """Whether *entry* references a script that exists under HOME's ``<root>/hooks/``.

    Used only to keep more (R159d), never to reclassify. Fail-safe for a
    relocated root (``CLAUDE_CONFIG_DIR`` outside HOME): no reference is found
    there, so the answer is ``False`` and the entry falls back to
    :meth:`SharedScopeOwner.claims_inline`, which keeps it while the other
    scope still ships it. A script the other scope records is never unlinked
    before classification (:func:`drop_other_scope_files`), so a shared
    package's deployed script is still present when this runs.
    """
    text = json.dumps(entry).replace("\\\\", "/")
    hooks_dir = Path.home() / root_dir.strip("/") / "hooks"
    named = re.findall(re.escape(root_dir.strip("/") + "/hooks/") + r"([^\s\"'\\$`;|&<>()]+)", text)
    return any((hooks_dir / name).is_file() for name in named)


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
    if target_name == "gemini":
        return native._to_gemini_hook_entries(entries, event)
    render = {
        "claude": native._to_claude_hook_entries,
        "codex": native._to_codex_hook_entries,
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
        return parse_strict_json(handle.read(), path)  # the one JSON reader (#5596, R176)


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
        if not root.is_dir() or unreadable_hook_sources(root):
            raise OSError(f"{root} is missing or unreadable")
        bindings: set[Binding] = set()
        for path in HookIntegrator().find_hook_files(root):
            bindings.update(_source_bindings(_read_hook_source(path), target_name))
        result = frozenset(bindings)
    except (OSError, UnicodeError, ValueError, LookupError, TypeError):
        result = None
    if memo is not None:
        memo[key] = result
    return result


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
        if not root.is_dir() or unreadable_hook_sources(root):
            raise OSError(f"{root} is missing or unreadable")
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
    # LockFile.read never opens a FIFO, socket or device (deps/lockfile_regular, #5622):
    # it raises, so the lockfile is unreadable and the shared config refused.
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
    from apm_cli.core.scope import InstallScope, home_project_owns_root_local, is_user_scope_root

    apm_modules = lock_root / "apm_modules"
    # The scope's own root-local hooks are its entries too (#5595), except at
    # user scope when ~/.apm/ is a HOME project's: -g owns none of it (#5646).
    # The synthesized root-local self-entry has no dependency marker; these cover it.
    user_skips = is_user_scope_root(lock_root) and home_project_owns_root_local(InstallScope.USER)
    markers: set[str] = set() if user_skips else _root_local_markers(lock_root)
    sources = [(marker, lock_root) for marker in markers]
    # The synthesized root-local self-entry has no dependency marker; the
    # root-local markers above cover it (#5595).
    dependencies = lockfile.get_package_dependencies()
    for locked in dependencies:
        install_path = locked.to_dependency_ref().get_install_path(apm_modules)
        for marker in _dependency_markers(locked, apm_modules):
            markers.add(marker)
            sources.append((marker, install_path))
    claims = bool(dependencies) or bool(lockfile.local_deployed_files)
    return SharedScopeOwner(
        frozenset(markers),
        claims_file=claims,  # a dependency or root-local row: R143a's "deploys" signal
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


def _claim_index(paths) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """The (files, directory claims, claimed-path holders) index :func:`_covered` reads."""
    paths = set(paths)
    # Any claim may be a directory, slash or not; a file has no descendants anyway.
    dirs = frozenset(path.rstrip("/") + "/" for path in paths)
    holders = frozenset(
        "/".join(parts[:depth]) + "/"
        for parts in (path.rstrip("/").split("/") for path in paths)
        for depth in range(1, len(parts))
    )
    return frozenset(path.rstrip("/") for path in paths), dirs, holders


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
            index = _claim_index(paths)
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


def other_scope_scripts(target, json_path: Path, *, user_scope: bool) -> frozenset[str]:
    """Resolved paths of the files the other scope sharing *json_path* records (#5646).

    An entry that executes one is that scope's, never this scope's to name
    (see :func:`runs_other_scope_script`). Empty when the scopes do not share
    the file, or the other lockfile is absent or unreadable (nothing is excused).
    """
    other_config = _other_scope_config(target, json_path, user_scope=user_scope)
    if other_config is None or not _same_file(json_path, other_config):
        return frozenset()
    try:
        _path, lockfile = _read_other_lockfile(_other_scope_root(user_scope=user_scope))
    except Exception:
        return frozenset()
    if lockfile is None:
        return frozenset()
    home = Path.home()  # both scopes deploy under HOME when they share a config
    return frozenset(
        os.path.realpath(home / path)
        for locked in lockfile.get_all_dependencies()
        for path in locked.deployed_files
    )


def runs_other_scope_script(commands, theirs: frozenset[str]) -> bool:
    """Whether every command executes, as a whole path, a script in *theirs*.

    Matched by the resolved executed operand (:func:`_script_paths`), never by
    substring: ``x.sh.bak`` or ``/tmp/<same relative path>`` is not theirs. An
    undecidable command is not theirs, so it is still named (I7).
    """
    if not theirs or not commands:
        return False
    for command in commands:
        paths = _script_paths(command, Path.home())
        if not paths or not all(path in theirs for path in paths):
            return False
    return True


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
        retiring_markers=_retiring_markers(_other_scope_root(user_scope=not user_scope)),
    )


def own_scope_hook_entries(entries: dict, targets, rel: str, project_root: Path) -> dict:
    """*entries* without the ones the other scope sharing the config at *rel* owns (#5658).

    *entries* is the parsed APM-owned slice of the merged config or of its
    canonical ownership sidecar: ``{event: [entries carrying _apm_source]}``;
    *rel* is either file, relative to *project_root*.

    Audit compares one scope's rendering against a merged config two scopes
    share; the other scope's entries are judged by the same owner uninstall
    and prune keep them by (:meth:`SharedScopeOwner.keeps`), so each scope's
    audit judges only its own entries. An entry both scopes claim (one package,
    one scope-neutral rendering) stays in both audits, so an edit fails both.
    Nothing is deduplicated: a duplicated owned entry still compares as two.
    """
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import target_user_scope

    for target in targets:
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        root = str(getattr(target, "root_dir", "") or "").rstrip("/")
        if config is not None and rel in (
            f"{root}/{config.config_filename}",
            f"{root}/{_APM_HOOKS_SIDECAR}",
        ):
            break
    else:
        return entries
    config_path = project_root / root / config.config_filename
    owner = other_scope_owner(target, config_path, user_scope=target_user_scope(target))
    if not owner.markers:
        return entries
    # This scope's own owner: its installed sources say which bindings it ships.
    mine = other_scope_owner(target, config_path, user_scope=not target_user_scope(target))
    kept: dict[str, object] = {}
    for event, rows in entries.items():
        if not isinstance(rows, list):
            kept[event] = rows  # a sidecar's non-list value compares as written
            continue
        for entry in rows:
            if not _other_scope_only(owner, entry, event, mine):
                kept.setdefault(event, []).append(entry)
    return {event: rows for event, rows in kept.items() if rows}


def _other_scope_only(owner: SharedScopeOwner, entry: object, event: str, mine) -> bool:
    """Whether *entry* is proven the other scope's and this scope does not claim it (#5658).

    A malformed marker is never filtered (audit reports it). A scope-neutral
    entry is jointly claimed only when this scope's sources ship that exact
    binding too; after one scope updates an inline hook, the old binding is
    the other scope's alone.
    """
    marker = entry.get("_apm_source") if isinstance(entry, dict) else None
    if not isinstance(marker, str) or not owner.keeps(entry, event):
        return False
    claimed = owner.retiring_markers
    if claimed is None or marker not in claimed:
        return True
    if entry_scope_form(entry, owner.root_dir) is not None:
        return True
    return not mine.claims_inline(entry, marker, event)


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


def retirement_keep(target, json_path: Path, markers: frozenset[str], *, proven=False):
    """The entries a package-scoped retirement in *json_path* must keep (#5595).

    The other scope sharing the config keeps its own entries
    (:meth:`SharedScopeOwner.keeps`). ``None`` when that scope's lockfile is
    unreadable: the retirement refuses. *proven* (R188): the caller retires
    only entries its own lock rows prove its own (an earlier ``-g`` copy,
    #5646), so the rendering form decides, not which scope records the
    marker. Only a marked entry (an exact record match) is ever retired, so
    an edited or unproven entry stays either way.
    """
    from apm_cli.integration.hook_ownership import LocalBundleMarkers, target_user_scope

    if isinstance(markers, LocalBundleMarkers):
        return NO_SHARED_OWNER.keeps  # a local bundle is never another scope's dependency
    shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    if shared.unreadable is not None:
        return None
    return replace(shared, retiring_markers=None).keeps if proven else shared.keeps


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
        if _unsearchable(json_path) or not json_path.exists():
            continue  # an unsearchable root is refused by its own preflight, naming it
        owner = other_scope_owner(target, json_path, user_scope=user_scope)
        if owner.unreadable is not None:
            named.append((json_path, owner.unreadable))
    return named


def _unsearchable(path: Path) -> int | None:
    """The errno when *path*'s folder cannot be searched (a missing file is fine)."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return exc.errno or 0
    return None


def unsearchable_hook_config_roots(
    project_root: Path, *, user_scope: bool, targets: Collection[str] | None = None
) -> list[tuple[Path, int]]:
    """Each merged hook config root the command cleans that it cannot search: its hook
    settings (a native plugin's enable entry included) cannot be read or updated, so the
    command refuses before any change, naming the root, never a raw error (I7)."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    blocked = []
    for name, config in _MERGE_HOOK_TARGETS.items():
        if targets is not None and name not in targets:
            continue
        profile = KNOWN_TARGETS.get(name)
        target = (
            scoped_profile_or_none(profile, user_scope=user_scope) if profile is not None else None
        )
        if target is None:
            continue
        root = project_root / target.root_dir
        if (code := _unsearchable(root / config.config_filename)) is not None:
            blocked.append((root, code))
    return blocked


def refuse_unreadable_shared_lockfile(
    project_root: Path, logger, *, user_scope: bool, targets: Collection[str] | None = None
) -> bool:
    """Refuse in ONE line (config, lockfile, remedy, I9) when a shared config's other lock is unreadable.

    *targets* (the target names the command cleans; ``None`` for all) keeps a
    config the command never touches from blocking it (#5622).
    """
    if blocked := unsearchable_hook_config_roots(
        project_root, user_scope=user_scope, targets=targets
    ):
        root, code = blocked[0]
        import errno as errno_mod

        why = f"{errno_mod.errorcode.get(code, f'errno {code}')}: {os.strerror(code)}"
        logger.error(
            f"Stopped: {root} cannot be searched ({why}), so the hook settings in "
            "it cannot be updated. Make its target reachable, then retry. "
            "No APM writes were made."
        )
        return True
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


def shares_home_config(deploy_root: Path, *, user_scope: bool) -> bool:
    """Whether a HOME-rooted project and user scope both deploy into *deploy_root*."""
    try:
        if os.path.realpath(deploy_root) != os.path.realpath(Path.home()):
            return False
        _path, lockfile = _read_other_lockfile(_other_scope_root(user_scope=user_scope))
    except Exception:
        return True  # the other scope's lockfile is unreadable: treat the file as shared
    return lockfile is not None


def other_scope_deploys_config(deploy_root: Path, target, json_path: Path) -> bool:
    """Whether the other install scope has a lockfile AND deploys *json_path* (R143a, N2).

    A HOME-rooted project and ``-g`` share the config only when the other scope
    exists (a lockfile, readable or not: :func:`shares_home_config`) and its
    projection covers this config (:func:`other_scope_owner`) with something it
    deploys (a marker, a claimed file) or cannot read. With no other lockfile, or an
    empty one, nothing is shared, so an edited entry is refused (R94b).
    """
    from apm_cli.integration.hook_ownership import target_user_scope

    user_scope = target_user_scope(target)
    if not shares_home_config(deploy_root, user_scope=user_scope):
        return False
    owner = other_scope_owner(target, json_path, user_scope=user_scope)
    # An empty lock deploys nothing into the file (QL N2 bar; b8cc9018 ed4b2caa). Its
    # root-local markers are always present and a recorded target with no dependency
    # or root-local row deploys nothing, so only a claimed file (or an unreadable lock,
    # fail closed) decides; other_scope_owner already kept only scopes for this target.
    return owner is not NO_SHARED_OWNER and bool(owner.unreadable or owner.claims_file)


def edited_owned_entry_pointers(config_path: Path, event_container_key: str) -> frozenset[str]:
    """JSON pointers of config entries that are edited copies of APM-owned rows (R151).

    The sidecar still records the entry APM wrote; the user's edit makes the
    config entry stop matching it, so the owner (``apm_owned_hook_entry_pointers``)
    no longer marks it. An unmarked entry under that row's event with the same
    matcher is that edited, APM-owned entry only when it still runs a path the
    row ran (provenance). A row whose entry was deleted claims no other entry:
    a user's own entry that merely shares the event and matcher stays untracked.
    """
    from apm_cli.integration.hook_ownership import apm_owned_hook_entry_pointers, read_hook_object

    marked = apm_owned_hook_entry_pointers(config_path, event_container_key)
    try:
        hooks = read_hook_object(config_path).get(event_container_key)
        rows_by_event = read_hook_object(config_path.parent / "apm-hooks.json", regular_only=True)
    except (OSError, ValueError, TypeError):
        return frozenset()
    if not isinstance(hooks, dict):
        return frozenset()
    prefix = "/" + event_container_key.replace("~", "~0").replace("/", "~1")
    edited: set[str] = set()
    for event, rows in rows_by_event.items():
        native = hooks.get(event)
        if not isinstance(rows, list) or not isinstance(native, list):
            continue
        at = f"{prefix}/{event.replace('~', '~0').replace('/', '~1')}/"
        spare = [i for i, item in enumerate(native) if f"{at}{i}" not in marked]
        # Rows beyond the marked entries of this event are the edited ones.
        unmatched = max(
            0, len([r for r in rows if isinstance(r, dict)]) - (len(native) - len(spare))
        )
        unclaimed = [r for r in rows if isinstance(r, dict)]
        for i in spare:
            item = native[i]
            if not unmatched or not isinstance(item, dict):
                continue
            row = next((r for r in unclaimed if edited_copy_of(event, item, r)), None)
            if row is not None:
                edited.add(f"{at}{i}")
                unclaimed.remove(row)
                unmatched -= 1
    return frozenset(edited)


def edited_copy_of(event: str, entry: dict, record: dict) -> bool:
    """Whether unmarked *entry* is an edited copy of the APM *record* in its slot (S13b, S27).

    The one provenance rule, shared by audit's inventory and the uninstall refusal:
    the same matcher AND the entry still runs a path the record ran (an inline
    record: its whole command is a prefix of the entry's). An added argument keeps
    the script; a user's own entry that merely shares the event and matcher is
    never APM's.
    """
    if not isinstance(record, dict) or record.get("matcher") != entry.get("matcher"):
        return False
    theirs = _executed_paths_of(event, record)
    if theirs:
        return bool(_executed_paths_of(event, entry) & theirs)
    # A record that runs no path (an inline command): an edit keeps its command and
    # adds arguments, so the record's shell tokens are a prefix of the entry's.
    from apm_cli.install.hook_script_refs import hook_commands

    recorded = [_tokens(c) for c in hook_commands({"hooks": {event: [record]}})]
    return any(
        base and tokens[: len(base)] == base
        for tokens in map(_tokens, hook_commands({"hooks": {event: [entry]}}))
        for base in recorded
    )


def _tokens(command: str) -> list[str]:
    """*command*'s shell words; an unparseable command yields none (never a prefix)."""
    import shlex

    try:
        return shlex.split(command)
    except ValueError:
        return []


def _executed_paths_of(event: str, entry: dict) -> frozenset[str]:
    """Every script any command of a merged *entry* executes, resolved like R135.

    ``$HOME``/``~`` expand and an absolute path is realpath'd by the one resolver
    :func:`_script_paths` uses, so a ``-g`` entry spelling its deployed script as
    ``$HOME/...``, ``~/...`` or an absolute path is the same script (N1).
    """
    from apm_cli.install.hook_script_refs import executed_script_words, hook_commands
    from apm_cli.utils.paths import caseless

    return frozenset(
        caseless(_resolved_script(word, None) or posixpath.normpath(word))
        for command in hook_commands({"hooks": {event: [entry]}})
        for word in executed_script_words(command)
    )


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

    markers = root_local_markers(Path.home())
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
    from apm_cli.integration import user_config_reader as user_config
    from apm_cli.integration._hook_dropped_targets import retirement_hook_config
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR
    from apm_cli.integration.hook_ownership import clean_source_entries, target_user_scope
    from apm_cli.utils.paths import portable_relpath

    stats: dict = {
        "files_removed": 0, "errors": 0, "failed_targets": [], "failed_paths": [],
        "deleted_paths": [],
    }  # fmt: skip
    for target in targets:
        config = retirement_hook_config(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        sidecar = json_path.parent / _APM_HOOKS_SIDECAR
        # (errors, parse refusals) so far: a refusal names its own paths (#5609, I7).
        mark, existed = user_config.cleanup_mark(stats), json_path.exists()
        owned = retirement_keep(target, json_path, markers, proven=retire is not None)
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
        if user_config.failed_since(stats, mark):
            stats["failed_targets"].append(target.name)
            for path in (json_path, sidecar):
                stats["failed_paths"].append(portable_relpath(path, project_root))
            user_config.mark_refused_paths(stats, mark, 2)
    return stats


def _config_path_shown(target) -> str:
    from apm_cli.integration._hook_dropped_targets import retirement_hook_config

    config = retirement_hook_config(getattr(target, "name", ""))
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
    r"(?:\$\{?(?:env:)?[A-Za-z_]\w*\}?|~)?[^\s\"'`]*"
    r"\.(?:sh|bash|zsh|js|mjs|cjs|ts|py|rb|pl|php|lua|ps1|psm1|cmd|bat|exe)"
)
_INTERPRETERS = frozenset(
    {"bash", "sh", "zsh", "dash", "node", "deno", "bun", "python", "python3", "py", "ruby",
     "perl", "php", "lua", "pwsh", "powershell", "cmd"}
)  # fmt: skip
_SHELL_OPERATORS = ("&&", "||", ";", "|", "`", "$(", "<", ">", "\n")
_COMMAND_KEYS = frozenset({"command", "bash", "powershell"})
_UNREADABLE_ROOT_WARNED: set[str] = set()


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


def _script_paths(command: str, project_root: Path, base: Path | None = None) -> list[str] | None:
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
    resolved = _resolved_script(executed, project_root, base)
    return None if resolved is None else [resolved]


def _resolved_script(executed: str, project_root, base: Path | None = None) -> str | None:
    """The real path of one executed script word; ``None`` when a variable is unknown.

    The one resolver for R135 and edited-entry provenance (N1). With no
    *project_root* a relative path stays relative (normalized) and
    ``$CLAUDE_PROJECT_DIR`` is unresolvable.
    """
    home = str(Path.home())
    if project_root is not None:
        for variable in (
            "${env:CLAUDE_PROJECT_DIR}", "$env:CLAUDE_PROJECT_DIR", "${CLAUDE_PROJECT_DIR}",
            "$CLAUDE_PROJECT_DIR",
        ):  # fmt: skip
            executed = executed.replace(variable, str(project_root))
    for variable in ("${HOME}", "$HOME"):
        executed = executed.replace(variable, home)
    if executed == "~" or executed.startswith("~/"):
        executed = home + executed[1:]
    if "$" in executed:
        return None  # a variable this owner cannot resolve: never decide by guess
    if os.path.isabs(executed):
        return os.path.realpath(executed)
    if project_root is None and base is None:
        return posixpath.normpath(executed)
    # A relative script runs from *base*: Antigravity's hooks.json folder (#5551).
    return os.path.realpath(Path(base or project_root) / executed)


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


def root_local_markers(project_root: Path) -> frozenset[str]:
    """The markers merge writes for *project_root*'s own ``.apm/hooks`` entries (#5655).

    The name merge uses (the root's ``apm.yml`` name, or the synthetic
    package's fallback when there is none), plus the legacy spellings.
    """
    from types import SimpleNamespace

    from apm_cli.integration.hook_integrator import HookIntegrator

    info = SimpleNamespace(package=SimpleNamespace(name="_local"), install_path=project_root)
    name = HookIntegrator._get_root_local_package_name(info, Path(project_root))
    marker = "_local" if name == "_local" else f"_local/{name}"
    return frozenset({marker, *_root_local_markers(Path(project_root))})


def _root_deployed_scripts(project_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """Resolved paths of the files the root's own lock rows claim (``local_deployed_files``)."""
    from apm_cli.core.scope import manifest_root
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(manifest_root(project_root, user_scope=user_scope)))
    except Exception:
        return None
    rows = lock.local_deployed_files if lock is not None else []
    return frozenset(os.path.realpath(Path(project_root) / row) for row in rows)


def unreadable_hook_sources(root: Path) -> list[Path]:
    """The hook sources under *root* that exist but cannot be read (R138, class 3).

    A hook directory (``.apm/hooks`` or ``hooks``) that cannot be listed, a
    dangling link in its place, a ``.apm/hooks`` that is not a directory, and
    every hook file that is not a readable, parseable regular file (a FIFO,
    socket or device is judged without opening it). Never blocks.
    """
    from apm_cli.integration.hook_integrator import HookIntegrator

    found: list[Path] = []
    for name in (".apm/hooks", "hooks"):
        directory = Path(root) / name
        if not os.path.lexists(directory):
            continue
        if not directory.is_dir():
            if name == ".apm/hooks" or not directory.exists():
                found.append(directory)  # a dangling link, or not a directory at all
            continue
        try:
            os.listdir(directory)
        except OSError:
            found.append(directory)
    if found:
        return found
    try:
        hook_files = HookIntegrator().find_hook_files(Path(root))
    except OSError:
        return [Path(root) / ".apm" / "hooks"]
    for path in hook_files:
        try:
            _read_hook_source(path)
        except (OSError, UnicodeError, ValueError):
            found.append(path)
    return found


def warn_unreadable_root_hooks(project_root: Path) -> bool:
    """Name each unreadable root hook source once, with the remedy (R138, class 3).

    Its merged entries cannot be refreshed or told apart, so install and the
    dependency wipe remove them; fixing the source and running ``apm install``
    restores them. Returns whether any source was unreadable.
    """
    from apm_cli.core.remediation import PROJECT_HOOK_FILE_UNREADABLE
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    unreadable = unreadable_hook_sources(Path(project_root))
    for path in unreadable:
        if str(path) in _UNREADABLE_ROOT_WARNED:
            continue
        _UNREADABLE_ROOT_WARNED.add(str(path))
        _rich_warning(
            printable_ascii_text(
                f"Could not read the project hook source {path}, so its merged hook "
                f"entries were removed. {PROJECT_HOOK_FILE_UNREADABLE.sentence()}"
            ),
            symbol="warning",
        )
    return bool(unreadable)


def unreadable_root(integrator, package_info, project_root: Path) -> bool:
    """Whether *package_info* is the project's own root and a hook source of it is unreadable.

    Its merged entries are then retired as if it shipped none (no entry
    outlives its script, and nothing merges from a source that cannot be
    read), and each source is named once with the remedy (R138, class 3).
    """
    if not integrator._is_root_local_package(package_info, project_root):
        return False
    return warn_unreadable_root_hooks(Path(package_info.install_path))


def root_local_keep(project_root: Path, *, user_scope: bool = False, base: Path | None = None):
    """The predicate a dependency wipe keeps the project's own root-local entries by (#5655).

    A marker alone never keeps an entry: a local-path dependency's
    ``_local/<slug>`` can spell the project's own marker. An entry stays only
    when EVERY command it runs is the root's own (R138): an inline command the
    root's hook files ship verbatim, or a script whose resolved path is a file
    the root's lock rows (``local_deployed_files``) claim, never a file name.
    A relative script resolves from *base* (the config's folder for Antigravity).
    An unreadable root falls back to the wipe and is named once; the next
    install restores its entries (no entry outlives a deleted script). A
    root-local entry under a marker the root no longer spells (its manifest
    was renamed since install) stays only on script evidence.
    """
    markers = root_local_markers(project_root)
    shipped = _shipped_commands(Path(project_root))
    if shipped is None:

        def wipe(entry: object) -> bool:
            if isinstance(entry, dict) and entry.get("_apm_source") in markers:
                warn_unreadable_root_hooks(project_root)  # named once, only when it matters
            return False

        return wipe
    from apm_cli.core.scope import InstallScope, home_project_owns_root_local

    # At -g with a project at HOME, ~/.apm/ is that project's: its lock is the evidence (#5646).
    evidence_user = user_scope and not home_project_owns_root_local(InstallScope.USER)
    deployed = _root_deployed_scripts(project_root, user_scope=evidence_user)

    def ships(command: str, *, scripts_only: bool = False) -> bool:
        paths = _script_paths(command, Path(project_root), base)
        if paths is None:
            return False
        if not paths:
            return not scripts_only and command in shipped
        return deployed is not None and all(path in deployed for path in paths)

    def keep(entry: object) -> bool:
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        if not isinstance(marker, str) or not (marker == "_local" or marker.startswith("_local/")):
            return False
        commands = list(_entry_commands(entry))
        if not commands:  # prompt or agent handlers: each one the root ships, verbatim
            return marker in markers and _ships_handlers(entry, Path(project_root))
        # A root renamed since install wrote another _local/<name>: only scripts its
        # own lock rows claim prove the entry is still the root's (#5654 thread).
        scripts_only = marker not in markers
        return all(ships(command, scripts_only=scripts_only) for command in commands)

    return keep


def wipe_owner(target, json_path: Path, project_root: Path, targets) -> SharedScopeOwner:
    """The owner a dependency wipe of *json_path* keeps entries by (#5595, #5655).

    The other scope's entries (:func:`other_scope_owner`) and the project's own
    root-local entries (:func:`root_local_keep`) both stay.
    """
    from apm_cli.integration.hook_ownership import target_user_scope

    owner = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    keep = root_local_keep(
        project_root,
        user_scope=any(map(target_user_scope, targets)),
        base=_command_base(target, json_path),
    )
    return replace(owner, root_keep=keep)


def _command_base(target, json_path: Path) -> Path | None:
    """Where *target* resolves a relative hook script: Antigravity's config folder (#5551)."""
    return json_path.parent if getattr(target, "name", "") == "antigravity" else None


def merge_owner(integrator, package_info, target, json_path: Path, project_root: Path, user_scope):
    """The owner a merge of *package_info* into *json_path* keeps prior entries by.

    The other scope's entries (:func:`other_scope_owner`) stay. A local-path
    dependency whose directory name spells the project's own marker
    (``_local/<name>``) shares it: the project's merge keeps the dependency's
    entries and the dependency's merge keeps the project's, each told apart by
    what its own source ships (a script by resolved path), never by marker.
    """
    owner = other_scope_owner(target, json_path, user_scope=user_scope) if target else None
    owner = owner or NO_SHARED_OWNER
    name = integrator._get_package_name(package_info, project_root)
    marker = integrator._get_hook_source_marker(package_info, project_root, name)
    if target is None or marker not in root_local_markers(Path(project_root)):
        return owner
    if not integrator._is_root_local_package(package_info, project_root):
        base = _command_base(target, json_path)
        return replace(
            owner, root_keep=root_local_keep(project_root, user_scope=user_scope, base=base)
        )
    keep = _colliding_dependency_keep(
        Path(project_root), Path(package_info.install_path), marker, name, target, user_scope
    )
    return owner if keep is None else replace(owner, root_keep=keep)


def _colliding_dependency_keep(project_root: Path, source_root: Path, marker, name, target, user):
    """Keep the entries the local dependency sharing the root's *marker* ships (collision)."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    if not marker.startswith("_local/"):
        return None
    modules = [project_root / "apm_modules"] + ([get_apm_home() / "apm_modules"] if user else [])
    dependency = next((m / marker for m in modules if (m / marker).is_dir()), None)
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if dependency is None or config is None:
        return None
    dependency_ships, root_ships = _shipped_commands(dependency), _shipped_commands(source_root)
    if dependency_ships is None or root_ships is None:
        return None
    scripts = project_root / (hook_scripts_parent(config.target_key, target.root_dir) + name)
    base = os.path.realpath(scripts)

    def ships_file(root: Path, rel: str) -> bool:
        return any((root / sub / rel).is_file() for sub in (".apm/hooks", "hooks", "."))

    def dependency_command(command: str) -> bool:
        paths = _script_paths(command, project_root)
        if paths is None:
            return False
        if not paths:
            return command in dependency_ships and command not in root_ships
        rels = [os.path.relpath(path, base) for path in paths]
        return all(
            not rel.startswith("..")
            and ships_file(dependency, rel)
            and not ships_file(source_root, rel)
            for rel in rels
        )

    def keep(entry: object) -> bool:
        if not isinstance(entry, dict) or entry.get("_apm_source") != marker:
            return False
        commands = list(_entry_commands(entry))
        return bool(commands) and all(map(dependency_command, commands))

    return keep


def _ships_handlers(entry: dict, root: Path) -> bool:
    """Whether every handler of a command-less *entry* is one the root's hook files ship."""
    from apm_cli.integration.hook_integrator import HookIntegrator

    handlers = entry.get("hooks")
    if not isinstance(handlers, list) or not handlers:
        return False
    shipped: set[str] = set()
    try:
        for path in HookIntegrator().find_hook_files(root):
            document = _read_hook_source(path)
            events = document.get("hooks", {}) if isinstance(document, dict) else {}
            for groups in events.values() if isinstance(events, dict) else ():
                for group in groups if isinstance(groups, list) else ():
                    for handler in group.get("hooks", []) if isinstance(group, dict) else ():
                        shipped.add(json.dumps(handler, sort_keys=True))
    except (OSError, UnicodeError, ValueError, AttributeError):
        return False
    return all(json.dumps(handler, sort_keys=True) in shipped for handler in handlers)
