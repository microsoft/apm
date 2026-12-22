"""The APM layers of ``apm list``: what APM recorded, checked against disk.

Items come only from one scope's lockfile and its deployment ledger (never
from ``apm_modules``, never from frontmatter). Each lockfile is parsed once,
each unique physical path is classified once by
:func:`apm_cli.deps.file_provenance.classify_file`, and every judgment is
left to :mod:`apm_cli.lens.verdict`.

Recorded paths are confined lexically before any filesystem call: an
absolute, ``~``-anchored or ``..``-bearing value is reported as
``unverifiable`` and the outside target is never touched. Folder items get
a bounded recursive inventory of member names (no link following); a file
the record does not list makes the folder ``modified``, and a partial walk
leaves it ``unverifiable``.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import verdict
from .model import Content, CoverageCell, Evidence, Item, Location, Present, Scope, Source

# Walk bounds per folder item (report 2.3 / SEC-5).
MAX_WALK_ENTRIES = 2000
MAX_WALK_DEPTH = 16

_FOLDER_PRIMITIVES = frozenset({"skills", "canvas"})
_KIND_BY_PRIMITIVE = {
    "skills": "skill",
    "agents": "agent",
    "instructions": "instruction",
    "prompts": "prompt",
    "commands": "command",
    "hooks": "hook",
    "canvas": "canvas",
}
_NOT_CONFINED = "recorded path outside or not confined to {root}"
_LOCK_SOURCE = "apm.lock.yaml"


@dataclass(frozen=True)
class ScopeContext:
    """One APM scope to read: where its lockfile lives and what it deploys under."""

    scope: Scope
    deploy_root: Path
    lock_dir: Path


@dataclass(frozen=True)
class ApmLayer:
    """The APM items of one scope plus the state of its lockfile.

    ``lock`` is ``read``, ``absent`` or ``unreadable``; with ``unreadable``
    ownership was not checked for that scope.
    """

    scope: Scope
    items: tuple[Item, ...] = ()
    coverage: tuple[CoverageCell, ...] = ()
    lock: str = "absent"
    lock_path: str | None = None
    roots: tuple[str, ...] = field(default_factory=tuple)
    mcp: tuple[McpClaim, ...] = ()
    plugins: tuple[PluginClaim, ...] = ()
    in_place: tuple[InPlaceClaim, ...] = ()


@dataclass(frozen=True)
class InPlaceClaim:
    """A local dependency the lock records at its own folder: managed in place (#6550)."""

    path: str
    source: Source
    evidence_source: str
    pin: bool = False  # an init pin of a skill folder: listed even if no reader saw it
    linked: bool = False  # its path crosses a link: never followed, never verified


@dataclass(frozen=True)
class McpClaim:
    """One MCP server entry APM recorded writing for one runtime.

    ``fingerprint`` is the recorded hash of the entry as written; it is a
    comparison input only and is never rendered.
    """

    name: str
    runtime: str
    source: Source
    fingerprint: str | None
    evidence_source: str


@dataclass(frozen=True)
class PluginClaim:
    """A native plugin the lock records: APM enabled ``plugin_id`` for a package (#6764)."""

    plugin_id: str
    source: Source
    present: Present
    evidence_source: str


def scope_context(scope: Scope, *, cwd: str | None = None) -> ScopeContext:
    """Resolve *scope*'s lock directory and deploy root through the scope owner."""
    if scope == "project":
        if cwd is None:
            raise ValueError("project scope needs the working directory")
        root = Path(os.path.abspath(cwd))
        return ScopeContext(scope="project", deploy_root=root, lock_dir=root)
    from ..core.scope import InstallScope, get_deploy_root, get_lockfile_dir

    return ScopeContext(
        scope="user",
        deploy_root=Path(os.path.abspath(get_deploy_root(InstallScope.USER))),
        lock_dir=Path(os.path.abspath(get_lockfile_dir(InstallScope.USER))),
    )


def collect(scope_ctx: ScopeContext) -> list[Item]:
    """Return the APM items recorded for *scope_ctx* (the contract entry point)."""
    return list(read_layer(scope_ctx).items)


# -- lockfile --------------------------------------------------------------------


def _read_lock(ctx: ScopeContext):
    """Return ``(state, path, lockfile or None, reason)``; never raises for bad state."""
    from ..deps.lockfile import LockFile, resolve_lockfile_path_for_read

    path = resolve_lockfile_path_for_read(ctx.lock_dir, read_only=True)
    if path.is_symlink():
        return "unreadable", path, None, "lockfile is a symbolic link, which is not followed"
    if not path.exists():
        return "absent", path, None, ""
    try:
        lockfile = LockFile.read(path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "unreadable", path, None, _error_text(exc)
    except Exception as exc:  # a malformed lock must never abort the observation
        return "unreadable", path, None, _error_text(exc)
    if lockfile is None:
        return "absent", path, None, ""
    return "read", path, lockfile, ""


def _error_text(exc: BaseException) -> str:
    from ..utils.diagnostics import printable_ascii_text

    text = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    return printable_ascii_text(text.splitlines()[0] if text else type(exc).__name__)[:200]


def _scope_records(lockfile, scope: Scope):
    """Ledger rows in *scope*; legacy (synthesized) rows carry no scope evidence."""
    from ..core.deployment_ledger import DeploymentLedgerCodec

    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    canonical = bool(getattr(lockfile, "_deployments_present", False))
    return [
        record
        for record in ledger.records.values()
        if not canonical or DeploymentLedgerCodec.locator_in_scope(record.locator, scope)
    ]


# -- layout: which primitive a recorded path belongs to -------------------------


@dataclass(frozen=True)
class _Prefix:
    parts: tuple[str, ...]
    primitive: str
    suffixes: tuple[str, ...]


def _layout(user_scope: bool) -> dict[str, tuple[tuple[_Prefix, ...], tuple[_Prefix, ...]]]:
    """Per target: (deploy-root-relative prefixes, target-root-relative prefixes)."""
    from ..integration.targets import KNOWN_TARGETS

    # Every extension any target registers for a primitive, longest first: one
    # instruction deployed as rev.instructions.md and as rev.md is one item "rev".
    extensions: dict[str, set[str]] = {}
    for profile in KNOWN_TARGETS.values():
        mappings = [*profile.primitives.items(), *(profile.user_primitive_overrides or {}).items()]
        for primitive, mapping in mappings:
            if mapping.extension:
                extensions.setdefault(primitive, set()).add(mapping.extension)
    suffixes = {
        primitive: tuple(sorted(found, key=lambda ext: (-len(ext), ext)))
        for primitive, found in extensions.items()
    }
    layout: dict[str, tuple[tuple[_Prefix, ...], tuple[_Prefix, ...]]] = {}
    for name, profile in KNOWN_TARGETS.items():
        rooted: list[_Prefix] = []
        relative: list[_Prefix] = []
        overrides = (profile.user_primitive_overrides or {}) if user_scope else {}
        for primitive, mapping in profile.primitives.items():
            if primitive not in _KIND_BY_PRIMITIVE:
                continue  # a primitive with no list kind yet is reported, never guessed
            if user_scope and primitive in profile.unsupported_user_primitives:
                continue
            mapping = overrides.get(primitive, mapping)
            root = mapping.deploy_root or (
                (profile.user_root_dir or profile.root_dir) if user_scope else profile.root_dir
            )
            subdir = PurePosixPath(mapping.subdir).parts if mapping.subdir else ()
            known = suffixes.get(primitive, ())
            rooted.append(_Prefix(PurePosixPath(root).parts + subdir, primitive, known))
            relative.append(_Prefix(subdir, primitive, known))
        layout[name] = (tuple(rooted), tuple(relative))
    return layout


def _classify_path(
    parts: tuple[str, ...], prefixes: Iterable[_Prefix]
) -> tuple[str, str, tuple[str, ...]] | None:
    """Return ``(kind, name, item parts)`` for the longest matching prefix."""
    best: _Prefix | None = None
    for prefix in prefixes:
        if (
            prefix.parts
            and len(parts) > len(prefix.parts)
            and parts[: len(prefix.parts)] == prefix.parts
            and (best is None or len(prefix.parts) > len(best.parts))
        ):
            best = prefix
    if best is None:
        return None
    kind = _KIND_BY_PRIMITIVE[best.primitive]
    rest = parts[len(best.parts) :]
    if best.primitive in _FOLDER_PRIMITIVES:
        return kind, rest[0], parts[: len(best.parts) + 1]
    leaf = rest[-1]
    suffix = next((ext for ext in best.suffixes if leaf.endswith(ext) and leaf != ext), "")
    return kind, leaf[: len(leaf) - len(suffix)] if suffix else leaf, parts


def recorded_primitive_names(
    values: Iterable[str], *, user_scope: bool = False
) -> frozenset[tuple[str, str]]:
    """Return ``(kind, name)`` for recorded deploy-root-relative rows, any target (#6331)."""
    prefixes = tuple(prefix for rooted, _ in _layout(user_scope).values() for prefix in rooted)
    found: set[tuple[str, str]] = set()
    for value in values:
        parts = _confined_parts(value)
        hit = _classify_path(parts, prefixes) if parts is not None else None
        if hit is not None:
            found.add((hit[0], hit[1]))
    return frozenset(found)


# -- confinement and roots -------------------------------------------------------


def _confined_parts(value: str) -> tuple[str, ...] | None:
    """Lexically confine a recorded relative value; ``None`` when it escapes."""
    if not value or "\\" in value or value.startswith(("~", "/")) or ":" in value[:3]:
        return None
    parts = PurePosixPath(value.rstrip("/")).parts
    if (
        not parts
        or any(part in {"..", "."} for part in parts)
        or PurePosixPath(value).is_absolute()
    ):
        return None
    return parts


def _under_target_root(
    value: str, target: str, user_scope: bool
) -> tuple[Path, tuple[str, ...]] | None:
    """``(root, parts)`` when absolute *value* lies inside *target*'s resolved root.

    Lexical: a ``..`` component is rejected before anything is resolved, and
    only the admitted root itself is ever resolved, never *value*.
    """
    if not value or not os.path.isabs(value):
        return None
    if ".." in PurePosixPath(value).parts or ".." in PureWindowsPath(value).parts:
        return None
    root = _target_root(target, user_scope)
    if root is None:
        return None
    candidate = Path(os.path.normpath(value))
    for anchor in dict.fromkeys((Path(os.path.normpath(root)), Path(os.path.realpath(root)))):
        try:
            relative = candidate.relative_to(anchor)
        except ValueError:
            continue
        parts = PurePosixPath(relative.as_posix()).parts
        if parts:
            return anchor, parts
    return None


def _target_root(target: str, user_scope: bool) -> Path | None:
    """A target's managed root for target-relative rows, through the registry owner."""
    from ..integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS.get(target)
    if profile is None:
        return None
    try:
        scoped = profile.for_scope(user_scope=user_scope)
    except Exception:
        return None
    root = scoped.managed_deploy_root if scoped is not None else None
    return Path(os.path.abspath(root)) if root is not None else None


# -- grouping --------------------------------------------------------------------


@dataclass
class _Physical:
    """One physical path recorded by one or more ledger rows (deduped)."""

    base: Path
    parts: tuple[str, ...]
    targets: set[str] = field(default_factory=set)
    hashes: set[str] = field(default_factory=set)
    owners: set[str] = field(default_factory=set)


@dataclass
class _ItemLocation:
    """One physical item root (a folder or a file) and its recorded members."""

    kind: str
    name: str
    owner: str
    base: Path
    item_parts: tuple[str, ...]
    folder: bool
    members: dict[tuple[str, ...], _Physical] = field(default_factory=dict)
    targets: set[str] = field(default_factory=set)
    uri: str | None = None


def _printable(text: str) -> str:
    from ..utils.diagnostics import printable_ascii_text

    return printable_ascii_text(text)


def _owner_of(record) -> str:
    return record.active_owner


def _single_kind(prefixes: Iterable[_Prefix]) -> str | None:
    """The kind of a target that deploys exactly one primitive (vendor-store targets)."""
    kinds = {_KIND_BY_PRIMITIVE.get(prefix.primitive) for prefix in prefixes}
    return next(iter(kinds)) if len(kinds) == 1 else None


def _strip_suffix(name: str, prefixes: Iterable[_Prefix]) -> str:
    for prefix in prefixes:
        for ext in prefix.suffixes:
            if name.endswith(ext) and name != ext:
                return name[: len(name) - len(ext)]
    return name


class _Unclassified:
    """Recorded rows that map to no primitive layout: reported as coverage, never guessed."""

    def __init__(self, scope: Scope) -> None:
        self.scope = scope
        self.cells: dict[tuple[str, str], CoverageCell] = {}

    def add(self, target: str, value: str, status: str, reason: str) -> None:
        key = (target, value)
        self.cells.setdefault(
            key,
            CoverageCell(
                harness=_printable(target),
                scope=self.scope,
                source=_printable(value),
                status=status,  # type: ignore[arg-type]
                reason=reason,
            ),
        )


def _resolved_prefixes(target: str, base: Path, layout, user_scope: bool) -> tuple[_Prefix, ...]:
    """Prefixes under the target's root as install resolves it (root variables honoured).

    User-scope rows under ``$HOME`` are project-relative to it, so a root moved by
    a variable such as ``CLAUDE_CONFIG_DIR`` is matched where install wrote it.
    """
    root = _target_root(target, user_scope)
    if root is None:
        return ()
    try:
        relative = Path(os.path.normpath(root)).relative_to(Path(os.path.normpath(base)))
    except ValueError:
        return ()
    head = PurePosixPath(relative.as_posix()).parts if relative.parts else ()
    return tuple(
        _Prefix(head + prefix.parts, prefix.primitive, prefix.suffixes)
        for prefix in layout.get(target, ((), ()))[1]
    )


def _group(
    records, ctx: ScopeContext, user_scope: bool, unclassified: _Unclassified
) -> list[_ItemLocation]:
    layout = _layout(user_scope)
    all_rooted = tuple(prefix for rooted, _ in layout.values() for prefix in rooted)
    physical: dict[tuple[str, tuple[str, ...]], _Physical] = {}
    items: dict[tuple, _ItemLocation] = {}
    roots: dict[str, Path | None] = {}
    resolved: dict[str, tuple[_Prefix, ...]] = {}
    from ..core.deployment_state import LocatorKind

    for record in records:
        locator = record.locator
        owner = _owner_of(record)
        target_prefixes = layout.get(locator.target, ((), ()))
        if locator.kind is LocatorKind.URI:
            kind = _single_kind(target_prefixes[1])
            if kind is None:
                unclassified.add(
                    locator.target, locator.value, "unsupported", "recorded entry has no item kind"
                )
                continue
            leaf = locator.value.rstrip("/").rsplit("/", 1)[-1] or locator.value
            key = ("uri", owner, locator.value)
            entry = items.setdefault(
                key,
                _ItemLocation(
                    kind=kind,
                    name=_printable(_strip_suffix(leaf, target_prefixes[1])),
                    owner=owner,
                    base=ctx.deploy_root,
                    item_parts=(),
                    folder=False,
                    uri=_printable(locator.value),
                ),
            )
            entry.targets.add(locator.target)
            continue
        if locator.kind is LocatorKind.TARGET_RELATIVE:
            if locator.target not in roots:
                roots[locator.target] = _target_root(locator.target, user_scope)
            base = roots[locator.target]
            prefixes = target_prefixes[1]
        else:
            base = ctx.deploy_root
            if user_scope and locator.target not in resolved:
                resolved[locator.target] = _resolved_prefixes(
                    locator.target, base, layout, user_scope
                )
            prefixes = (*resolved.get(locator.target, ()), *target_prefixes[0]) or all_rooted
        parts = _confined_parts(locator.value)
        if parts is None and locator.kind is not LocatorKind.TARGET_RELATIVE:
            # The lockfile reads a user row under a root outside $HOME (a root
            # variable such as CLAUDE_CONFIG_DIR) as an absolute value.
            anchored = _under_target_root(locator.value, locator.target, user_scope)
            if anchored is not None:
                base, parts = anchored
                prefixes = target_prefixes[1]
        if base is None or parts is None:
            root_label = str(base) if base is not None else f"the {locator.target} root"
            unclassified.add(
                locator.target, locator.value, "unreadable", _NOT_CONFINED.format(root=root_label)
            )
            continue
        found = _classify_path(parts, prefixes) or _classify_path(parts, all_rooted)
        if found is None:
            unclassified.add(
                locator.target,
                locator.value,
                "unsupported",
                f"recorded path matches no {_printable(locator.target)} primitive layout",
            )
            continue
        kind, name, item_parts = found
        folder = item_parts != parts or _is_folder_kind(kind)
        key = (str(base), item_parts, owner)
        entry = items.setdefault(
            key,
            _ItemLocation(
                kind=kind,
                name=name,
                owner=owner,
                base=base,
                item_parts=item_parts,
                folder=folder,
            ),
        )
        entry.targets.add(locator.target)
        if folder and parts == item_parts:
            continue  # the folder row itself, not a member
        member = physical.setdefault((str(base), parts), _Physical(base=base, parts=parts))
        member.targets.add(locator.target)
        member.owners.add(owner)
        if record.content_hash:
            member.hashes.add(record.content_hash)
        entry.members[parts] = member
    _drop_directory_rows(items.values())
    return list(items.values())


def _is_folder_kind(kind: str) -> bool:
    return any(_KIND_BY_PRIMITIVE[p] == kind for p in _FOLDER_PRIMITIVES)


def _drop_directory_rows(entries: Iterable[_ItemLocation]) -> None:
    """A member that prefixes another member is a recorded subdirectory, not a file."""
    for entry in entries:
        member_parts = set(entry.members)
        for parts in list(member_parts):
            if (
                any(other != parts and other[: len(parts)] == parts for other in member_parts)
                and not entry.members[parts].hashes
            ):
                del entry.members[parts]


# -- evidence --------------------------------------------------------------------


_CONTENT_BY_STATUS = {
    "matches": "matches",
    "modified": "modified",
    "missing": "missing",
    "unverifiable": "unverifiable",
}


class _Classifier:
    """Classify each unique physical path once per run (PERF-1)."""

    def __init__(self, max_walk_entries: int = MAX_WALK_ENTRIES) -> None:
        self.max_walk_entries = max_walk_entries
        self._seen: dict[tuple[str, tuple[str, ...]], tuple[Content, str]] = {}

    def __call__(self, member: _Physical) -> tuple[Content, str]:
        key = (str(member.base), member.parts)
        if key not in self._seen:
            self._seen[key] = self._classify(member)
        return self._seen[key]

    @staticmethod
    def _classify(member: _Physical) -> tuple[Content, str]:
        from ..deps.file_provenance import classify_file

        hashes = sorted(member.hashes)
        path = member.base.joinpath(*member.parts)
        status, detail = classify_file(member.base, path, hashes[0] if hashes else None)
        content: Content = _CONTENT_BY_STATUS[status.value]  # type: ignore[assignment]
        if content == "modified" and len(hashes) > 1:
            content, detail = "unverifiable", "targets recorded different hashes for this file"
        return content, detail


def _walk_names(
    folder: Path, max_entries: int = MAX_WALK_ENTRIES
) -> tuple[set[tuple[str, ...]], bool]:
    """Relative file names under *folder*: ``(names, complete)``. No link following."""
    names: set[tuple[str, ...]] = set()
    stack: list[tuple[Path, tuple[str, ...]]] = [(folder, ())]
    visited = 0
    while stack:
        directory, prefix = stack.pop()
        if len(prefix) > MAX_WALK_DEPTH:
            return names, False
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    visited += 1
                    if visited > max_entries:
                        return names, False
                    rel = (*prefix, entry.name)
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((Path(entry.path), rel))
                    else:
                        names.add(rel)
        except OSError:
            return names, False
    return names, True


def _beside_recorded_source(rel: tuple[str, ...], recorded: set[tuple[str, ...]]) -> bool:
    """Interpreter bytecode in ``__pycache__`` next to a recorded ``.py`` file.

    The interpreter writes it on import, so it is not an edit. A loose
    ``.pyc``, an orphan cache, or any other file in ``__pycache__`` stays extra.
    """
    if len(rel) < 2 or rel[-2] != "__pycache__":
        return False
    from ..security.gate import is_python_bytecode_cache_path

    if not is_python_bytecode_cache_path(Path(*rel)):
        return False
    return (*rel[:-2], rel[-1].split(".")[0] + ".py") in recorded


def _unrecorded(
    names: set[tuple[str, ...]], recorded: set[tuple[str, ...]]
) -> set[tuple[str, ...]]:
    """Walked file names the install record does not list (bytecode caches aside)."""
    return {rel for rel in names - recorded if not _beside_recorded_source(rel, recorded)}


def _folder_evidence(
    entry: _ItemLocation, classify: _Classifier
) -> tuple[Content, str | None, bool]:
    """Return ``(content, reason, present)`` for one folder item location."""
    from ..utils.path_security import has_symlink_component

    folder = entry.base.joinpath(*entry.item_parts)
    if entry.base.is_symlink() or has_symlink_component(entry.base, folder):
        return "unverifiable", _LINK_REASON, True
    present = os.path.isdir(folder)
    if not present:
        exists = os.path.lexists(folder)
        reason = "not a folder" if exists else None
        return ("unverifiable" if exists else "missing"), reason, exists
    results: list[Content] = []
    reasons: list[str] = []
    for member in entry.members.values():
        content, detail = classify(member)
        results.append(content)
        if detail:
            reasons.append(detail)
    names, complete = _walk_names(folder, classify.max_walk_entries)
    depth = len(entry.item_parts)
    recorded = {parts[depth:] for parts in entry.members}
    extra = bool(_unrecorded(names, recorded))
    extra_files = True if extra else (False if complete else None)
    content = verdict.folder_content(results, folder_present=True, extra_files=extra_files)
    if not entry.members:
        reason = "no recorded member files to compare"
    elif extra:
        reason = "files not in the install record"
    elif content == "unverifiable":
        if not complete:
            reason = "folder walk incomplete (too many entries, too deep or unreadable)"
        else:
            reason = reasons[0] if reasons else None
    else:
        reason = None
    return content, reason, True


def _location_evidence(
    entry: _ItemLocation, classify: _Classifier, source: str
) -> tuple[str, Evidence]:
    if entry.uri is not None:
        evidence = Evidence(
            declared="yes",
            present="unknown",
            content="not-checked",
            evidence_source=source,
            reason="recorded in a vendor store, not a documented file",
        )
        return entry.uri, evidence
    path = entry.base.joinpath(*entry.item_parts)
    if entry.folder:
        content, reason, present = _folder_evidence(entry, classify)
        check = "walk"
    else:
        member = entry.members.get(entry.item_parts) or _Physical(
            base=entry.base, parts=entry.item_parts
        )
        content, detail = classify(member)
        present = content != "missing"
        reason = detail or None
        check = "hash"
    evidence = Evidence(
        declared="yes",
        present="yes" if present else "no",
        content=content,
        content_check=check,
        evidence_source=source,
        reason=reason,
    )
    return str(path), evidence


# -- items -----------------------------------------------------------------------


def _locked(lockfile, owner: str) -> dict[str, str | None] | None:
    from ..utils.diagnostics import printable_ascii_text

    if lockfile is None or owner in {".", "local-bundle"}:  # a receipt-only item (#6608)
        return None
    dependency = lockfile.dependencies.get(owner)
    if dependency is None:
        return None

    def clean(value) -> str | None:
        return printable_ascii_text(str(value)) if value else None

    # Imported here: apm list keeps its import budget (tests/lifecycle list laws).
    from apm_cli.utils.credential_rendering import display_ref

    return {
        "ref": clean(
            display_ref(dependency.resolved_ref) or getattr(dependency, "resolved_tag", None)
        ),
        "commit": clean(dependency.resolved_commit),
        "version": clean(dependency.version),
    }


def _package(owner: str) -> str | None:
    from ..utils.diagnostics import printable_ascii_text

    if owner == ".":
        return None
    return printable_ascii_text(owner)


def build_items(
    entries: Iterable[_ItemLocation],
    lockfile,
    scope: Scope,
    source_path: str,
    declared_in: str = "apm.yml",
    *,
    max_walk_entries: int = MAX_WALK_ENTRIES,
) -> tuple[Item, ...]:
    """Collapse proven projections (same owner, kind, name) into logical items."""
    classify = _Classifier(max_walk_entries)
    grouped: dict[tuple[str, str, str], list[Location]] = {}
    seen_paths: dict[tuple[str, str, str], set[str]] = {}
    for entry in entries:
        path, evidence = _location_evidence(entry, classify, source_path)
        key = (entry.owner, entry.kind, entry.name)
        if path in seen_paths.setdefault(key, set()):
            continue
        seen_paths[key].add(path)
        grouped.setdefault(key, []).append(
            Location(
                path=path,
                entry=None,
                harnesses=(),
                targets=tuple(sorted(entry.targets)),
                evidence=evidence,
            )
        )
    items = []
    for (owner, kind, name), locations in grouped.items():
        ordered = tuple(sorted(locations, key=lambda location: location.path))
        items.append(
            Item(
                kind=kind,
                name=name,
                scope=scope,
                source=_apm_source(lockfile, owner, scope, declared_in),
                state=verdict.item_state(verdict.state(loc.evidence) for loc in ordered),
                locations=ordered,
            )
        )
    return tuple(sorted(items, key=lambda item: (item.kind, item.name, item.source.package or "")))


def read_layer(scope_ctx: ScopeContext, *, max_walk_entries: int = MAX_WALK_ENTRIES) -> ApmLayer:
    """Read one scope's lockfile once and return its APM items and coverage.

    *max_walk_entries* bounds each folder item's name walk; past it the walk is
    partial and the folder is ``unverifiable``.
    """
    state, lock_path, lockfile, reason = _read_lock(scope_ctx)
    cell = CoverageCell(
        harness="apm",
        scope=scope_ctx.scope,
        source=str(lock_path),
        status="read" if state == "read" else ("unreadable" if state == "unreadable" else "absent"),
        reason=reason,
    )
    if lockfile is None:
        return ApmLayer(
            scope=scope_ctx.scope, coverage=(cell,), lock=state, lock_path=str(lock_path)
        )
    user_scope = scope_ctx.scope == "user"
    records = _scope_records(lockfile, scope_ctx.scope)
    mcp_rows = [record for record in records if _is_mcp_row(record)]
    unclassified = _Unclassified(scope_ctx.scope)
    entries = _group(
        [record for record in records if not _is_mcp_row(record)],
        scope_ctx,
        user_scope,
        unclassified,
    )
    declared_in = _declared_in(scope_ctx)
    items = build_items(
        entries,
        lockfile,
        scope_ctx.scope,
        str(lock_path),
        declared_in,
        max_walk_entries=max_walk_entries,
    )
    return ApmLayer(
        scope=scope_ctx.scope,
        items=items,
        coverage=(cell, *unclassified.cells.values()),
        lock="read",
        lock_path=str(lock_path),
        roots=tuple(sorted({str(entry.base) for entry in entries})),
        mcp=_mcp_claims(mcp_rows, lockfile, scope_ctx.scope, str(lock_path), declared_in),
        plugins=_plugin_claims(lockfile, scope_ctx, str(lock_path), declared_in),
        in_place=_in_place_claims(lockfile, scope_ctx, str(lock_path), declared_in),
    )


def _is_mcp_row(record) -> bool:
    locator = record.locator
    return locator.target == "mcp" and bool(locator.runtime) and locator.kind.value == "uri"


def _declared_in(ctx: ScopeContext) -> str:
    """The scope's manifest as shown: ``apm.yml``, or ``~/.apm/apm.yml`` for user scope."""
    if ctx.scope == "project":
        return "apm.yml"
    from ..core.scope import manifest_file

    manifest = manifest_file(ctx.lock_dir)
    try:
        relative = manifest.relative_to(ctx.deploy_root)
    except ValueError:
        return _printable(str(manifest))
    return _printable("~/" + relative.as_posix())


def _apm_source(lockfile, owner: str, scope: Scope, declared_in: str = "apm.yml") -> Source:
    return Source(
        layer="apm-project" if scope == "project" else "apm-user",
        owner="team" if scope == "project" else "you",
        tier="knows",
        package=_package(owner),
        declared_in=declared_in,
        locked=_locked(lockfile, owner),
    )


def _mcp_claims(
    records, lockfile, scope: Scope, lock_path: str, declared_in: str
) -> tuple[McpClaim, ...]:
    """Recorded MCP entries; the owner is the package the provenance names, else apm.yml."""
    provenance = getattr(lockfile, "mcp_config_provenance", None) or {}
    claims = []
    for record in records:
        name = record.locator.value
        owner = record.active_owner
        named = provenance.get(name)
        if owner == "." and isinstance(named, str) and named in lockfile.dependencies:
            owner = named
        claims.append(
            McpClaim(
                name=_printable(name),
                runtime=_printable(record.locator.runtime or ""),
                source=_apm_source(lockfile, owner, scope, declared_in),
                fingerprint=record.content_hash,
                evidence_source=lock_path,
            )
        )
    return tuple(sorted(claims, key=lambda claim: (claim.name, claim.runtime)))


def _plugin_claims(
    lockfile, ctx: ScopeContext, lock_path: str, declared_in: str
) -> tuple[PluginClaim, ...]:
    """The Claude plugins the lock says APM enabled, each owned by its locked dependency.

    Which harnesses APM enabled a record in is the native ownership owner's call
    (``native_declared``, or an older row's targets): a record APM enabled only in
    Copilot claims no Claude settings entry (#6764 review).
    """
    from apm_cli.claude_plugins.registrar import native_ownership
    from apm_cli.native_plugins.scopes import CLAUDE

    claims = [
        PluginClaim(
            plugin_id=_printable(f"{own.record.name}@{own.record.marketplace}"),
            source=_apm_source(lockfile, key, ctx.scope, declared_in),
            present=_root_present(ctx.deploy_root / own.record.root),
            evidence_source=lock_path,
        )
        for key, own in native_ownership(lockfile).items()
        if CLAUDE in own.activated
    ]
    return tuple(sorted(claims, key=lambda claim: claim.plugin_id))


def _in_place_claims(
    lockfile, ctx: ScopeContext, lock_path: str, declared_in: str
) -> tuple[InPlaceClaim, ...]:
    """Project folders a lock row records as its own ``local_path`` (an init pin, #6550).

    Only a path confined to the project counts; user scope pins nothing in place.
    """
    if ctx.scope != "project":
        return ()
    claims = []
    for key, dependency in lockfile.dependencies.items():
        local_path = getattr(dependency, "local_path", None)
        # A transitive row's local_path is relative to the package that declared it,
        # never to the project root (deps/path_anchoring.py): it claims no root folder.
        if getattr(dependency, "resolved_by", None) or not isinstance(local_path, str):
            continue
        parts = _confined_parts(local_path)
        if parts:
            from apm_cli.deps.lockfile_pins import is_init_pin

            from ..utils.path_security import has_symlink_component

            folder = ctx.deploy_root.joinpath(*parts)
            # Checked before any probe: a folder swapped for a link is never followed.
            linked = folder.is_symlink() or has_symlink_component(ctx.deploy_root, folder)
            claims.append(
                InPlaceClaim(
                    path=str(folder),
                    source=_apm_source(lockfile, key, ctx.scope, declared_in),
                    evidence_source=lock_path,
                    pin=is_init_pin(dependency, lockfile)
                    and (linked or (folder / "SKILL.md").is_file()),
                    linked=linked,
                )
            )
    return tuple(sorted(claims, key=lambda claim: claim.path))


def in_place_item(claim: InPlaceClaim, cwd: str | None, harnesses: tuple) -> Item:
    """An init-pinned skill folder no native reader emitted (a nested one, #6550)."""
    path = Path(claim.path)
    evidence = Evidence(
        declared="yes",
        present="yes" if claim.linked or path.is_dir() else "no",
        content="unverifiable" if claim.linked else "not-checked",
        evidence_source=claim.evidence_source,
        reason=_LINK_REASON if claim.linked else _IN_PLACE_REASON,
    )
    where = None
    if cwd is not None and path.parent.is_relative_to(cwd):
        where = path.parent.relative_to(cwd).as_posix()
    location = Location(
        path=claim.path, entry=None, harnesses=harnesses, targets=(), evidence=evidence
    )
    return Item(
        kind="skill",
        name=_printable(path.name),
        scope="project",
        source=replace(claim.source, where=where),
        state=verdict.state(evidence),
        locations=(location,),
    )


_IN_PLACE_REASON = "recorded in place by init; no install has recorded its files yet"
_LINK_REASON = "path crosses a symlink, which is not followed"


def not_followed(evidence: Evidence) -> bool:
    """Whether *evidence* refused a path for crossing a symlink: nothing under it is opened."""
    return evidence.reason == _LINK_REASON


def claimed_in_place(item: Item, claim: InPlaceClaim) -> Item:
    """A native folder its lock row records in place: that package's, edits not tracked.

    The row's fingerprint is not an install's integrity record, so the bytes are not
    compared (``unverifiable``) until an install records the files (#6550).
    """
    source = replace(claim.source, where=item.source.where)
    locations = tuple(
        replace(
            location,
            evidence=replace(
                location.evidence,
                declared="yes",
                content="unverifiable" if claim.linked else "not-checked",
                evidence_source=claim.evidence_source,
                reason=_LINK_REASON if claim.linked else _IN_PLACE_REASON,
            ),
        )
        for location in item.locations
    )
    state = verdict.item_state(verdict.state(location.evidence) for location in locations)
    return replace(item, source=source, locations=locations, state=state)


def _root_present(root: Path) -> Present:
    """Whether a locked plugin root is deployed; ``unknown`` when it cannot be probed.

    A parent without search permission raises on ``is_dir``; the claim stays,
    unjudged, rather than aborting the whole listing (#6764 review).
    """
    try:
        return "yes" if root.is_dir() else "no"
    except OSError:
        return "unknown"


def recorded_paths(layers: Mapping[str, ApmLayer]) -> frozenset[str]:
    """Every absolute path the APM layers listed (for the native-item join)."""
    return frozenset(
        location.path
        for layer in layers.values()
        for item in layer.items
        for location in item.locations
    )


__all__ = [
    "MAX_WALK_DEPTH",
    "MAX_WALK_ENTRIES",
    "ApmLayer",
    "McpClaim",
    "PluginClaim",
    "ScopeContext",
    "collect",
    "read_layer",
    "recorded_paths",
    "scope_context",
]
