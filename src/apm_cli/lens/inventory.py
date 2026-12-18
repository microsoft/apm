"""``apm list`` inventory: the APM layers joined with the harness readers.

:func:`build` reads each requested scope's APM layer once, asks the reader
package for the non-APM observations, and joins them:

* one physical path is one location: a native observation at (or inside) a
  path an APM item already lists is dropped, so APM's recorded claim stands;
* when a scope's lockfile could not be read, its native observations are
  ``not-checked`` (ownership unknown), never ``unrecorded``;
* HARNESSES on APM locations come from the reader records, never from the
  folder name; ledger targets stay in ``Location.targets``;
* ``--target`` and NAME selection run before any state is summarised;
* under exactly one ``--target`` same-name copies get the documented ORDER.

Nothing here reads file content or judges state: states come from
:mod:`apm_cli.lens.verdict`.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import verdict
from .apm_layers import (
    ApmLayer,
    PluginClaim,
    ScopeContext,
    claimed_in_place,
    in_place_item,
    not_followed,
    read_layer,
)
from .model import (
    APM_LAYERS,
    CoverageCell,
    Evidence,
    HarnessRef,
    Inventory,
    Item,
    Location,
    NotVisible,
    Scope,
    Source,
)

_MANIFEST = "apm.yml"
_ANCESTOR_PROBE_LIMIT = 32


@dataclass(frozen=True)
class NativeScan:
    """What the harness readers observed (empty until the readers land)."""

    items: tuple[Item, ...] = ()
    coverage: tuple[CoverageCell, ...] = ()
    not_visible: tuple[NotVisible, ...] = ()
    skipped: tuple[str, ...] = ()
    order_rules: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class _Readers:
    """The reader package surface, resolved once per build."""

    scan: Any = None
    harnesses_for: Any = None
    tier_of: Any = None
    records: Mapping[str, Any] = field(default_factory=dict)


def _readers() -> _Readers:
    try:
        from . import readers as package  # type: ignore[attr-defined]
    except ImportError:
        return _Readers()
    return _Readers(
        scan=getattr(package, "scan", None),
        harnesses_for=getattr(package, "harnesses_for", None),
        tier_of=getattr(package, "tier_of", None),
        records=getattr(package, "READERS", None) or {},
    )


# -- context ---------------------------------------------------------------------


def _has_manifest(cwd: str | None) -> bool:
    return cwd is not None and os.path.isfile(os.path.join(cwd, _MANIFEST))


def _ancestor_manifest(cwd: str | None) -> str | None:
    """Name an ``apm.yml`` above the cwd, up to the git root (bounded lstat probe)."""
    if cwd is None:
        return None
    current = Path(cwd)
    if os.path.lexists(current / ".git") or current.parent == current:
        return None
    for depth, parent in enumerate(current.parents, start=1):
        if depth > _ANCESTOR_PROBE_LIMIT:
            return None
        if os.path.lexists(parent / _MANIFEST):
            return "/".join([*([".."] * depth), _MANIFEST])
        if os.path.lexists(parent / ".git"):
            return None
    return None


def _scope_contexts(ctx: Mapping[str, Any]) -> list[ScopeContext]:
    contexts: list[ScopeContext] = []
    scopes = list(ctx.get("scopes") or ())
    cwd = ctx.get("cwd")
    if "project" in scopes and cwd is not None:
        root = Path(os.path.abspath(cwd))
        contexts.append(ScopeContext(scope="project", deploy_root=root, lock_dir=root))
    if "user" in scopes:
        from ..core.scope import InstallScope, get_lockfile_dir

        home = ctx.get("home") or os.path.expanduser("~")
        contexts.append(
            ScopeContext(
                scope="user",
                deploy_root=Path(os.path.abspath(home)),
                lock_dir=Path(os.path.abspath(get_lockfile_dir(InstallScope.USER))),
            )
        )
    return contexts


# -- join ------------------------------------------------------------------------


def _norm(path: str) -> str:
    """One comparable spelling of a path: normalized separators and case."""
    return os.path.normcase(os.path.normpath(path))


def _under(path: str, roots: Iterable[str]) -> bool:
    """Whether *path* is one of *roots* or inside one (separator-agnostic)."""
    target = _norm(path)
    for root in roots:
        base = _norm(root)
        if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def _not_checked(item: Item) -> Item:
    """Ownership could not be checked: the APM lock of this scope was unreadable."""
    source = Source(
        layer="not-checked",
        owner="none",
        tier="unknown",
        where=item.source.where,
    )
    return replace(item, source=source, state="found")


def _harness_refs(
    path: str,
    scope: Scope,
    readers: _Readers,
    scan_ctx: Mapping[str, Any],
    detected: frozenset[str],
) -> tuple[HarnessRef, ...]:
    if readers.harnesses_for is None:
        return ()
    try:
        names = readers.harnesses_for(path, scope, scan_ctx) or ()
    except Exception:
        return ()
    return tuple(HarnessRef(harness=name, detected=name in detected) for name in sorted(names))


def join(
    layers: Sequence[ApmLayer],
    scan: NativeScan,
    readers: _Readers | None = None,
    *,
    scan_ctx: Mapping[str, Any] | None = None,
    detected: Iterable[str] = (),
) -> list[Item]:
    """Join APM and native items, one location per physical path."""
    readers = readers or _Readers()
    seen_detected = frozenset(detected)
    apm_paths = sorted(
        {location.path for layer in layers for item in layer.items for location in item.locations},
        key=len,
    )
    unreadable = {layer.scope for layer in layers if layer.lock == "unreadable"}
    items: list[Item] = []
    for layer in layers:
        for item in layer.items:
            locations = tuple(
                replace(
                    location,
                    harnesses=_harness_refs(
                        location.path, item.scope, readers, scan_ctx or {}, seen_detected
                    ),
                )
                for location in item.locations
            )
            items.append(replace(item, locations=locations))
    apm_mcp, claimed = mcp_items(layers, scan, (scan_ctx or {}).get("cwd"))
    items.extend(apm_mcp)
    plugins = {
        (layer.scope, _claude_plugin_kind(), claim.plugin_id): claim
        for layer in layers
        for claim in layer.plugins
    }
    seen: set[tuple[str, str | None]] = {(_norm(path), entry) for path, entry in claimed}
    in_place = {
        (layer.scope, _norm(claim.path)): claim for layer in layers for claim in layer.in_place
    }
    matched: set[int] = set()
    for native in scan.items:
        if native.source.layer in APM_LAYERS:
            continue  # only the ledger makes an APM claim
        kept = []
        for location in native.locations:
            key = (_norm(location.path), location.entry)
            if key in seen or (location.entry is None and _under(location.path, apm_paths)):
                continue
            seen.add(key)
            kept.append(location)
        if not kept:
            continue
        item = replace(native, locations=tuple(kept), state="found")
        pin = next(
            (
                claim
                for location in kept
                if (claim := in_place.get((native.scope, _norm(location.path)))) is not None
            ),
            None,
        )
        if pin is not None:
            matched.add(id(pin))
        items.append(
            claimed_in_place(item, pin) if pin else _judged(item, native, plugins, unreadable)
        )
    # A pin no reader saw (a nested skill folder) is still the package's item (#6550).
    for (scope, _), claim in in_place.items():
        if claim.pin and id(claim) not in matched:
            refs = _harness_refs(claim.path, scope, readers, scan_ctx or {}, seen_detected)
            items.append(in_place_item(claim, (scan_ctx or {}).get("cwd"), refs))
    return items


def _judged(item: Item, native: Item, plugins: dict, unreadable: set[str]) -> Item:
    """The native *item* as the APM locks of its claim scopes judge it (#6764).

    Each scope is tried in :func:`_claim_scopes` order: an unreadable lock there
    leaves ownership not checked, a claim names the package, and a readable lock
    without one hands over to the next scope.
    """
    source = native.source
    for scope in _claim_scopes(native):
        if scope in unreadable:
            return _not_checked(item)
        claim = plugins.get((scope, source.record_kind, source.plugin_id))
        if claim is not None:
            return _claimed_plugin(item, claim)
    return item


def _claim_scopes(native: Item) -> tuple[str, ...]:
    """The scope that activated the plugin, then the scope that installed it.

    A project settings entry folded into a user install record keeps its project
    scope (``declared_scope``): the project lock's claim names it first, and the
    user lock's claim still names a user-installed plugin the project overrides.
    """
    declared = native.source.declared_scope or native.scope
    return (declared,) if declared == native.scope else (declared, native.scope)


def _claude_plugin_kind() -> str:
    """The record kind of Claude's plugin entries: the only ones a lock record claims.

    The lock's native_plugin records are Claude plugins; another harness's entry for
    the same id keeps its own row (#6764 scope). Imported here, not at module level,
    to keep ``apm list``'s import budget (test_list_laws).
    """
    from ..native_plugins.scopes import CLAUDE

    return f"{CLAUDE} plugin"


def _claimed_plugin(item: Item, claim: PluginClaim) -> Item:
    """A plugin entry the lock says APM enabled: its package, judged as APM's (#6764).

    The harness reader saw the entry; the lock names the package and whether the
    deployed plugin root is there. Its bytes are not compared here.
    """
    native = item.source
    source = replace(
        claim.source, plugin_id=native.plugin_id, record_kind=native.record_kind, where=native.where
    )
    locations = tuple(
        replace(
            location,
            evidence=replace(
                location.evidence,
                declared="yes",
                present=claim.present,
                evidence_source=claim.evidence_source,
            ),
        )
        for location in item.locations
    )
    state = verdict.item_state(verdict.state(location.evidence) for location in locations)
    return replace(item, source=source, locations=locations, state=state)


# -- MCP entries APM recorded --------------------------------------------------

_MAX_CONFIG_BYTES = 1 << 20


class _EntryReader:
    """Read each MCP config file once and fingerprint one entry at a time.

    Entry values are read only to compare their fingerprint with the recorded
    one; nothing read here is returned except the comparison result.
    """

    def __init__(self) -> None:
        self._documents: dict[str, Any] = {}

    def _document(self, path: str) -> Any:
        if path not in self._documents:
            self._documents[path] = self._load(path)
        return self._documents[path]

    @staticmethod
    def _load(path: str) -> Any:
        import json
        import stat

        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_CONFIG_BYTES:
                return None
            with open(path, "rb") as handle:
                data = handle.read(_MAX_CONFIG_BYTES + 1)
        except OSError:
            return None
        try:
            text = data.decode("utf-8")
            if path.endswith(".toml"):
                import tomllib

                return tomllib.loads(text)
            if path.endswith((".yaml", ".yml")):
                from ..utils.yaml_io import load_yaml_str

                return load_yaml_str(text)
            return json.loads(text)
        except Exception:  # an unparseable config is unverifiable, never a crash
            return None

    def content(
        self, path: str, entry: str | None, name: str, fingerprint: str | None, client: Any = None
    ):
        """``(content, reason)`` of the entry at *path* / *entry* versus *fingerprint*.

        *client* is the adapter that wrote the entry; it owns the fingerprint.
        """
        if not fingerprint:
            return "unverifiable", "no entry fingerprint was recorded"
        document = self._document(path)
        container = entry[: -(len(name) + 1)] if entry and entry.endswith("." + name) else None
        if document is None or container is None:
            return "unverifiable", "config entry could not be read for comparison"
        node = document
        for key in container.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        value = node.get(name) if isinstance(node, dict) else None
        if not isinstance(value, dict):
            return "unverifiable", "config entry could not be read for comparison"
        if client is None:
            return "unverifiable", "config entry could not be read for comparison"
        if client.proves_managed_fingerprint(value, fingerprint):
            return "matches", None
        return "modified", "differs from the entry APM wrote"


def _observed_mcp(scan: NativeScan) -> dict[tuple[str, str, str], tuple[Item, Location]]:
    observed: dict[tuple[str, str, str], tuple[Item, Location]] = {}
    for item in scan.items:
        if item.kind != "mcp":
            continue
        for location in item.locations:
            for ref in location.harnesses:
                observed.setdefault((item.scope, item.name, ref.harness), (item, location))
    return observed


def _written_config(runtime: str, scope: str, project_root: str | None) -> str | None:
    """The config file APM writes *runtime*'s MCP entries to at *scope* (adapter owner).

    Asked only when no same-scope observation matched: some harnesses document
    only a user file, so a project install lands there. Building the adapter
    reads no file and writes nothing.
    """
    client = _adapter(runtime, scope, project_root)
    try:
        return None if client is None else str(client.get_config_path())
    except Exception:
        return None


def _adapter(runtime: str, scope: str, project_root: str | None) -> Any:
    """*runtime*'s MCP adapter at *scope*, or ``None``; building it reads and writes nothing."""
    try:
        from ..factory import ClientFactory

        return ClientFactory.create_client(
            runtime, project_root=project_root, user_scope=scope == "user"
        )
    except Exception:
        return None


def _match_written(claim, scope: str, by_path, project_root: str | None):
    """The observation at the exact file APM writes for *claim*, never by name alone."""
    written = _written_config(claim.runtime, scope, project_root)
    if not written:
        return None
    return by_path.get((_norm(written), claim.name))


def _mcp_location(
    claim, scope: str, observed, reader: _EntryReader, by_path=None, project_root=None
) -> tuple[Location, Any]:
    match = observed.get((scope, claim.name, claim.runtime))
    if match is None and by_path:
        match = _match_written(claim, scope, by_path, project_root)
    if match is None:
        evidence = Evidence(
            declared="yes",
            present="unknown",
            content="unverifiable",
            content_check="entry-fingerprint",
            evidence_source=claim.evidence_source,
            reason=f"no {claim.runtime} MCP entry observed in its documented config files",
        )
        return (
            Location(
                path=claim.evidence_source,
                entry=None,
                harnesses=(),
                targets=(claim.runtime,),
                evidence=evidence,
            ),
            None,
        )
    item, location = match
    content, reason = reader.content(
        location.path,
        location.entry,
        claim.name,
        claim.fingerprint,
        client=_adapter(claim.runtime, scope, project_root),
    )
    evidence = Evidence(
        declared="yes",
        present="yes",
        configured=location.evidence.configured,
        content=content,
        content_check="entry-fingerprint",
        evidence_source=location.path,
        reason=reason,
    )
    return replace(location, targets=(claim.runtime,), evidence=evidence), item


def _observed_by_path(scan: NativeScan) -> dict[tuple[str, str], tuple[Item, Location]]:
    found: dict[tuple[str, str], tuple[Item, Location]] = {}
    for item in scan.items:
        if item.kind == "mcp":
            for location in item.locations:
                found.setdefault((_norm(location.path), item.name), (item, location))
    return found


def mcp_items(
    layers: Sequence[ApmLayer], scan: NativeScan, project_root: str | None = None
) -> tuple[list[Item], set[tuple]]:
    """APM MCP items and the native observations they claim ``(path, entry)``."""
    observed = _observed_mcp(scan)
    by_path = _observed_by_path(scan)
    reader = _EntryReader()
    claimed: set[tuple] = set()
    items: list[Item] = []
    for layer in layers:
        grouped: dict[tuple, list] = {}
        for claim in layer.mcp:
            grouped.setdefault((claim.source.package, claim.name), []).append(claim)
        for (_package, name), claims in grouped.items():
            locations: dict[tuple, Location] = {}
            shape = None
            for claim in claims:
                location, native = _mcp_location(
                    claim, layer.scope, observed, reader, by_path, project_root
                )
                key = (location.path, location.entry) if native else ("", claim.runtime)
                if key in locations and native:
                    previous = locations[key]
                    targets = tuple(sorted({*previous.targets, *location.targets}))
                    worse = verdict.item_state(
                        [verdict.state(previous.evidence), verdict.state(location.evidence)]
                    )
                    kept = previous if verdict.state(previous.evidence) == worse else location
                    locations[key] = replace(kept, targets=targets)
                else:
                    locations[key] = location
                if native is not None:
                    claimed.add((location.path, location.entry))
                    shape = shape or native.mcp
            ordered = tuple(sorted(locations.values(), key=lambda loc: (loc.path, loc.targets)))
            items.append(
                Item(
                    kind="mcp",
                    name=name,
                    scope=layer.scope,
                    source=claims[0].source,
                    state=verdict.item_state(verdict.state(loc.evidence) for loc in ordered),
                    locations=ordered,
                    mcp=shape,
                )
            )
    return items, claimed


# -- detection -------------------------------------------------------------------


def detect(
    ctx: Mapping[str, Any], layers: Sequence[ApmLayer], readers: _Readers
) -> tuple[str, ...]:
    """Harnesses detected here: a signal folder exists, apm.yml or the ledger targets it."""
    from ..core.target_detection import detect_signals, read_manifest_target

    found: set[str] = set()
    scopes = set(ctx.get("scopes") or ())
    cwd = ctx.get("cwd")
    if cwd is not None and "project" in scopes:
        found.update(signal.target for signal in detect_signals(Path(cwd)))
        found.update(read_manifest_target(Path(cwd)) or ())
    if "user" in scopes:
        home = ctx.get("home") or os.path.expanduser("~")
        found.update(signal.target for signal in detect_signals(Path(home)))
    found.update(
        target
        for layer in layers
        for item in layer.items
        for location in item.locations
        for target in location.targets
    )
    found.update(claim.runtime for layer in layers for claim in layer.mcp)
    if readers.records:
        found = {
            name
            for name in found
            if name in readers.records and getattr(readers.records[name], "is_harness", True)
        }
    return tuple(sorted(found))


# -- selection -------------------------------------------------------------------


def _names_of(item: Item) -> set[str]:
    names = {item.name.casefold()}
    package = item.source.package
    if package:
        names.add(package.casefold())
        names.add(package.rsplit("/", 1)[-1].casefold())
    if item.source.profile:
        names.add(item.source.profile.casefold())
    if item.source.plugin_id:
        names.add(item.source.plugin_id.casefold())
    return names


def matches_name(item: Item, name: str) -> bool:
    """Case-insensitive exact match on item, package, short package, profile or plugin id."""
    return name.casefold() in _names_of(item)


def _select_harnesses(item: Item, wanted: frozenset[str]) -> Item | None:
    kept = tuple(
        location
        for location in item.locations
        if wanted.intersection(ref.harness for ref in location.harnesses)
        or wanted.intersection(location.targets)
    )
    if not kept:
        return None
    if len(kept) == len(item.locations):
        return item
    return _restate(replace(item, locations=kept))


def _restate(item: Item) -> Item:
    if item.source.layer not in APM_LAYERS:
        return item
    state = verdict.item_state(verdict.state(location.evidence) for location in item.locations)
    return replace(item, state=state)


def select(
    items: Iterable[Item], *, harnesses: Sequence[str] | None, name: str | None
) -> list[Item]:
    """Apply ``--target`` and NAME before anything is summarised."""
    selected: list[Item] = []
    wanted = frozenset(harnesses or ())
    for item in items:
        if name is not None and not matches_name(item, name):
            continue
        if wanted:
            narrowed = _select_harnesses(item, wanted)
            if narrowed is None:
                continue
            item = narrowed
        selected.append(item)
    return selected


# -- ORDER under one target ------------------------------------------------------


def _rule_for(readers: _Readers, harness: str, kind: str) -> Any:
    record = readers.records.get(harness)
    for rule in getattr(record, "order_rules", None) or ():
        if getattr(rule, "kind", None) == kind:
            return rule
    return None


def _copy_position(
    item: Item, harness: str, ranking: Sequence[str], readers: _Readers, scan_ctx
) -> int | None:
    """Rank of a copy's BEST present location in *ranking*.

    A location *harness* does not read is ignored; a tier the rule does not
    rank, or no ranked location at all, leaves the copy unranked (``None``).
    """
    if readers.tier_of is None:
        return None
    best: int | None = None
    for location in item.locations:
        if location.evidence.present == "no":
            continue
        try:
            tier = readers.tier_of(harness, location.path, item.scope, scan_ctx)
        except Exception:
            return None
        if tier is None:
            continue
        if tier not in ranking:
            return None
        position = ranking.index(tier)
        best = position if best is None else min(best, position)
    return best


def _copy_orders(
    copies: Sequence[Item], rule: Any, harness: str, readers: _Readers, scan_ctx
) -> list[tuple[str | None, int | None]]:
    missing = [all(loc.evidence.present == "no" for loc in item.locations) for item in copies]
    kind = getattr(rule, "rule", None)
    if kind == "coexist":
        return [(None, None) if gone else ("coexist", None) for gone in missing]
    ranking = tuple(getattr(rule, "ranking", None) or ())
    if kind != "ranked" or not ranking:
        return [(None, None) if gone else ("unknown", None) for gone in missing]
    positions = [
        None if gone else _copy_position(item, harness, ranking, readers, scan_ctx)
        for item, gone in zip(copies, missing, strict=True)
    ]
    observed = [pos for pos, gone in zip(positions, missing, strict=True) if not gone]
    if any(pos is None for pos in observed):
        return [(None, None) if gone else ("unknown", None) for gone in missing]
    tied = {pos for pos in observed if observed.count(pos) > 1}
    tie_word = "coexist" if getattr(rule, "ties", None) == "coexist" else "unknown"
    distinct = sorted(set(observed))
    result: list[tuple[str | None, int | None]] = []
    for pos, gone in zip(positions, missing, strict=True):
        if gone or pos is None:
            result.append((None, None))
        elif pos in tied:
            result.append((tie_word, None))
        else:
            rank = distinct.index(pos) + 1
            result.append(("higher" if rank == 1 else "lower", rank))
    return result


def apply_order(
    items: Sequence[Item],
    target: str,
    readers: _Readers,
    scan_ctx: Mapping[str, Any] | None = None,
) -> list[Item]:
    """Annotate same-name copies with the target's documented ORDER.

    ORDER reports the documented order of the observed copies, never what a
    session picked: a missing copy is never ranked; no rule, a tie within one
    tier or a copy whose tier cannot be read gives ``unknown``.
    """
    copies: dict[tuple[str, str], list[int]] = {}
    for index, item in enumerate(items):
        copies.setdefault((item.kind, item.name.casefold()), []).append(index)
    result = list(items)
    for (kind, _name), indexes in copies.items():
        if len(indexes) < 2:
            continue
        rule = _rule_for(readers, target, kind)
        url = getattr(rule, "doc_url", None) if rule is not None else None
        group = [items[index] for index in indexes]
        orders = _copy_orders(group, rule, target, readers, scan_ctx or {})
        for index, (order, rank) in zip(indexes, orders, strict=True):
            result[index] = _with_order(items[index], target, order, rank, url)
    return result


def _with_order(
    item: Item, target: str, order: str | None, order_rank: int | None, url: str | None
) -> Item:
    locations = tuple(
        replace(
            location,
            harnesses=tuple(
                replace(ref, order=order, order_rank=order_rank, rule_url=url)
                if ref.harness == target
                else ref
                for ref in location.harnesses
            ),
        )
        for location in item.locations
    )
    return replace(item, locations=locations)


# -- build -----------------------------------------------------------------------


def _scan(readers: _Readers, scan_ctx: Mapping[str, Any]) -> NativeScan:
    if readers.scan is None:
        return NativeScan()
    result = readers.scan(dict(scan_ctx))
    return NativeScan(
        items=tuple(getattr(result, "items", ()) or ()),
        coverage=tuple(getattr(result, "coverage", ()) or ()),
        not_visible=tuple(getattr(result, "not_visible", ()) or ()),
        skipped=tuple(getattr(result, "skipped", ()) or ()),
        order_rules=dict(getattr(result, "order_rules", None) or {}),
    )


def _sort_key(item: Item) -> tuple:
    scope_rank = {"project": 0, "user": 1, "system": 2}.get(item.scope, 3)
    return (
        item.kind,
        item.name.casefold(),
        scope_rank,
        item.source.layer,
        item.source.package or "",
    )


# Content comparison of same-name copies (``apm list`` "files" labels).
# Size first: the relative file set and sizes come from lstat only; raw bytes
# are read and compared only when those match. Links
# below a copy, non-regular files and copies over a cap are "not compared".
COMPARE_MAX_ENTRIES = 2000
COMPARE_MAX_FILE_BYTES = 1024 * 1024
COMPARE_MAX_COPY_BYTES = 8 * 1024 * 1024
COMPARE_MAX_COMMAND_BYTES = 64 * 1024 * 1024
_COMPARE_DEPTH = 16


@dataclass
class _CompareBudget:
    bytes_left: int = COMPARE_MAX_COMMAND_BYTES
    opens: int = 0
    hashed_bytes: int = 0


def _followable(path: str) -> bool:
    """The lens root rule: a copy behind a link the user does not own is never compared."""
    from .readers import walk as reader_walk

    st = reader_walk.probe(path)
    return st is not None and (
        not stat.S_ISLNK(st.st_mode) or reader_walk.root_stat(path) is not None
    )


def _copy_shape(path: str) -> tuple[tuple[str, int], ...] | None:
    """``(rel, size)`` per regular file of one copy, from lstat only; None when not comparable."""
    from .readers import walk as reader_walk

    st = reader_walk.root_stat(path)
    if st is None:
        return None
    if stat.S_ISREG(st.st_mode):
        return (("", st.st_size),) if st.st_size <= COMPARE_MAX_FILE_BYTES else None
    if not stat.S_ISDIR(st.st_mode):
        return None
    listing = reader_walk.walk(
        path, _COMPARE_DEPTH, follow_user_link=True, max_entries=COMPARE_MAX_ENTRIES
    )
    if listing.status != "read":
        return None
    shape: list[tuple[str, int]] = []
    total = 0
    for entry in listing.entries:
        if entry.is_dir:
            continue
        if not entry.is_file:
            return None
        try:
            size = os.lstat(os.path.join(path, *entry.rel.split("/"))).st_size
        except OSError:
            return None
        total += size
        if size > COMPARE_MAX_FILE_BYTES or total > COMPARE_MAX_COPY_BYTES:
            return None
        shape.append((entry.rel, size))
    return tuple(sorted(shape))


class _CopyHashes:
    """Per-file raw-byte hashes of one copy, read lazily and at most once.

    "Same files" means raw-byte equality: no line-ending normalization.
    """

    def __init__(self, path: str, shape: tuple[tuple[str, int], ...], budget: _CompareBudget):
        self.path, self.shape, self.budget = path, shape, budget
        self.hashes: list[str] = []
        self.failed = False

    def hash_at(self, index: int) -> str | None:
        from .readers import walk as reader_walk

        while len(self.hashes) <= index and not self.failed:
            rel, size = self.shape[len(self.hashes)]
            if size > self.budget.bytes_left:
                self.failed = True
                break
            member = os.path.join(self.path, *rel.split("/")) if rel else self.path
            self.budget.opens += 1
            result = reader_walk.read_file(member, COMPARE_MAX_FILE_BYTES, follow_user_link=not rel)
            # A member swapped or resized after the shape pass is not compared.
            if result.status != "read" or result.data is None or len(result.data) != size:
                self.failed = True
                break
            self.budget.bytes_left -= len(result.data)
            self.budget.hashed_bytes += len(result.data)
            self.hashes.append(hashlib.sha256(result.data).hexdigest())
        return None if self.failed else self.hashes[index]


def _same_bytes(left: _CopyHashes, right: _CopyHashes) -> bool | None:
    """True or False on equal shapes, stopping at the first differing file; None if unread."""
    for index in range(len(left.shape)):
        mine = left.hash_at(index)
        theirs = right.hash_at(index) if mine is not None else None
        if mine is None or theirs is None:
            return None
        if mine != theirs:
            return False
    return True


def compare_copies(items: Iterable[Item], budget: _CompareBudget | None = None) -> list[Item]:
    """Give every copy of a name held more than once a ``content_class``.

    Copies with the same class have the same files; None means not compared.
    The class is a per-run label only (never a digest; nothing is written).
    """
    items = list(items)
    budget = budget or _CompareBudget()
    groups: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for i, item in enumerate(items):
        for j, loc in enumerate(item.locations):
            # A location refused for crossing a symlink (any ancestor, checked before any
            # probe) is never walked or hashed here either (Copilot on #6950).
            if loc.entry is None and not not_followed(loc.evidence):
                groups.setdefault((item.kind, item.name), []).append((i, j))
    classes: dict[tuple[int, int], int | None] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        _classify(items, members, classes, budget)
    if not classes:
        return items
    out: list[Item] = []
    for i, item in enumerate(items):
        if not any((i, j) in classes for j in range(len(item.locations))):
            out.append(item)
            continue
        locations = tuple(
            replace(loc, content_class=classes[(i, j)]) if (i, j) in classes else loc
            for j, loc in enumerate(item.locations)
        )
        out.append(replace(item, locations=locations))
    return out


def _classify(
    items: list[Item],
    members: list[tuple[int, int]],
    classes: dict[tuple[int, int], int | None],
    budget: _CompareBudget,
) -> None:
    by_real: dict[str, int | None] = {}
    reps: list[tuple[tuple[tuple[str, int], ...], _CopyHashes, int]] = []
    for key in members:
        path = items[key[0]].locations[key[1]].path
        if not _followable(path):
            classes[key] = None
            continue
        real = os.path.realpath(path)
        if real in by_real:
            classes[key] = by_real[real]
            continue
        shape = _copy_shape(path)
        label: int | None = None
        if shape is not None:
            hashes = _CopyHashes(path, shape, budget)
            for rep_shape, rep_hashes, rep_class in reps:
                if rep_shape != shape:
                    continue
                same = _same_bytes(hashes, rep_hashes)
                if same is None:
                    label = -1
                    break
                if same:
                    label = rep_class
                    break
            if label is None:
                label = len(reps)
                reps.append((shape, hashes, label))
        classes[key] = by_real[real] = None if label in (None, -1) else label


def build(ctx: Mapping[str, Any], *, readers: _Readers | None = None) -> Inventory:
    """Observe the requested scopes and return the joined, selected inventory.

    *ctx* keys: ``cwd`` (None under ``-g``), ``home``, ``scopes``,
    ``scopes_not_read``, ``harnesses`` (the ``-t`` selection or None),
    ``name`` and ``ci``.
    """
    readers = readers if readers is not None else _readers()
    contexts = _scope_contexts(ctx)
    layers = [read_layer(scope_ctx) for scope_ctx in contexts]
    profiles_applied: list[str] = []
    # Personal profiles apply only to a team project, so a folder without
    # apm.yml has none (and `apm list` keeps its import budget there).
    # CI never reads personal state (#5757): a CI run lists no personal copies.
    if (
        "project" in (ctx.get("scopes") or ())
        and not ctx.get("ci")
        and _has_manifest(ctx.get("cwd"))
    ):
        from .overlay_layer import read_overlay_layer
        from .personal_layer import read_personal_layer

        personal, profiles_applied = read_personal_layer(ctx["cwd"])
        if personal is not None:
            layers.append(personal)
        # A personal harness's files come from this clone's overlay receipt,
        # never from the lock (#6608).
        overlay = read_overlay_layer(ctx["cwd"])
        if overlay is not None:
            layers.append(overlay)
    detected = detect(ctx, layers, readers)
    chosen = list(ctx.get("harnesses") or ()) or None
    scan_ctx = {**ctx, "harnesses": chosen or list(detected), "detected": list(detected)}
    scan = _scan(readers, scan_ctx)
    items = join(layers, scan, readers, scan_ctx=scan_ctx, detected=detected)
    name = ctx.get("name")
    items = select(items, harnesses=chosen, name=name)
    single = chosen[0] if chosen and len(chosen) == 1 else None
    if single is not None:
        items = apply_order(items, single, readers, scan_ctx)
    items = compare_copies(items)
    cwd = ctx.get("cwd")
    has_manifest = _has_manifest(cwd)
    context: dict[str, Any] = {
        "roots": {
            "project": os.path.abspath(cwd) if cwd else None,
            "user": os.path.abspath(ctx.get("home") or os.path.expanduser("~")),
        },
        "scopes": list(ctx.get("scopes") or ()),
        "scopes_not_read": list(ctx.get("scopes_not_read") or ()),
        "harnesses": list(detected),
        "skipped": sorted(scan.skipped),
        "target": single,
        "name": name,
        "profiles_applied": profiles_applied,
        "has_manifest": has_manifest,
        "ancestor_manifest": None if has_manifest else _ancestor_manifest(cwd),
        "order_rules": {
            harness: rules for harness, rules in scan.order_rules.items() if harness in detected
        },
    }
    coverage = tuple(cell for layer in layers for cell in layer.coverage) + scan.coverage
    return Inventory(
        context=context,
        items=tuple(sorted(items, key=_sort_key)),
        coverage=coverage,
        not_visible=scan.not_visible,
    )


__all__ = ["NativeScan", "apply_order", "build", "detect", "join", "matches_name", "select"]
