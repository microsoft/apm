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

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import verdict
from .apm_layers import ApmLayer, ScopeContext, read_layer
from .model import (
    APM_LAYERS,
    CoverageCell,
    HarnessRef,
    Inventory,
    Item,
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
    detected: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()


@dataclass
class _Readers:
    """The reader package surface, resolved once per build."""

    scan: Any = None
    harnesses_for: Any = None
    records: Mapping[str, Any] = field(default_factory=dict)


def _readers() -> _Readers:
    try:
        from . import readers as package  # type: ignore[attr-defined]
    except ImportError:
        return _Readers()
    records: Mapping[str, Any] = {}
    try:
        from .readers.records import READERS  # type: ignore[import-not-found]

        records = READERS
    except ImportError:
        pass
    return _Readers(
        scan=getattr(package, "scan", None),
        harnesses_for=getattr(package, "harnesses_for", None),
        records=records,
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
            return os.path.join(*([".."] * depth), _MANIFEST)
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


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == root or path.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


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
    path: str, scope: Scope, readers: _Readers, detected: frozenset[str]
) -> tuple[HarnessRef, ...]:
    if readers.harnesses_for is None:
        return ()
    try:
        names = readers.harnesses_for(path, scope) or ()
    except Exception:
        return ()
    return tuple(HarnessRef(harness=name, detected=name in detected) for name in sorted(names))


def _with_harnesses(item: Item, readers: _Readers, detected: frozenset[str]) -> Item:
    locations = tuple(
        replace(location, harnesses=_harness_refs(location.path, item.scope, readers, detected))
        for location in item.locations
    )
    return replace(item, locations=locations)


def join(
    layers: Sequence[ApmLayer],
    scan: NativeScan,
    readers: _Readers | None = None,
) -> tuple[list[Item], frozenset[str]]:
    """Join APM and native items; return ``(items, detected harnesses)``."""
    readers = readers or _Readers()
    apm_targets = {
        target
        for layer in layers
        for item in layer.items
        for location in item.locations
        for target in location.targets
    }
    detected = frozenset(scan.detected) | frozenset(
        target for target in apm_targets if target in readers.records or not readers.records
    )
    apm_paths = sorted(
        {location.path for layer in layers for item in layer.items for location in item.locations},
        key=len,
    )
    unreadable = {layer.scope for layer in layers if layer.lock == "unreadable"}
    items: list[Item] = [
        _with_harnesses(item, readers, detected) for layer in layers for item in layer.items
    ]
    seen: set[tuple[str, str | None]] = set()
    for native in scan.items:
        if native.source.layer in APM_LAYERS:
            continue  # only the ledger makes an APM claim
        kept = []
        for location in native.locations:
            key = (location.path, location.entry)
            if key in seen or (location.entry is None and _under(location.path, apm_paths)):
                continue
            seen.add(key)
            kept.append(location)
        if not kept:
            continue
        item = replace(native, locations=tuple(kept), state="found")
        if native.scope in unreadable:
            item = _not_checked(item)
        items.append(item)
    return items, detected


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


def _select_targets(item: Item, targets: frozenset[str]) -> Item | None:
    kept = tuple(
        location
        for location in item.locations
        if targets.intersection(ref.harness for ref in location.harnesses)
        or targets.intersection(location.targets)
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


def select(items: Iterable[Item], *, targets: Sequence[str] | None, name: str | None) -> list[Item]:
    """Apply ``--target`` and NAME before anything is summarised."""
    selected: list[Item] = []
    wanted = frozenset(targets or ())
    for item in items:
        if name is not None and not matches_name(item, name):
            continue
        if wanted:
            narrowed = _select_targets(item, wanted)
            if narrowed is None:
                continue
            item = narrowed
        selected.append(item)
    return selected


# -- ORDER under one target ------------------------------------------------------


def _rules_for(readers: _Readers, harness: str) -> dict[str, Any]:
    record = readers.records.get(harness)
    rules = getattr(record, "order_rules", None) or ()
    return {getattr(rule, "kind", None): rule for rule in rules}


def _expand_root(template: str, scope_roots: Mapping[str, str]) -> str | None:
    if template.startswith("~"):
        home = scope_roots.get("user")
        return os.path.normpath(home + template[1:]) if home else None
    if os.path.isabs(template):
        return os.path.normpath(template)
    project = scope_roots.get("project")
    return os.path.normpath(os.path.join(project, template)) if project else None


def _rank(path: str, ranking: Sequence[str], scope_roots: Mapping[str, str]) -> int | None:
    for index, template in enumerate(ranking):
        root = _expand_root(template, scope_roots)
        if root is not None and _under(path, [root]):
            return index
    return None


def apply_order(
    items: Sequence[Item],
    target: str,
    readers: _Readers,
    scope_roots: Mapping[str, str],
) -> list[Item]:
    """Annotate same-name copies with the target's documented ORDER.

    ORDER reports the documented order of the observed copies, never what a
    session picked: a missing copy is never ranked, and no rule, a tie rule
    or a copy outside every ranked root gives ``unknown``.
    """
    rules = _rules_for(readers, target)
    copies: dict[tuple[str, str], list[int]] = {}
    for index, item in enumerate(items):
        copies.setdefault((item.kind, item.name.casefold()), []).append(index)
    result = list(items)
    for (kind, _name), indexes in copies.items():
        if len(indexes) < 2:
            continue
        rule = rules.get(kind)
        ranking = tuple(getattr(rule, "ranking", None) or ())
        ties = getattr(rule, "ties", None) if rule is not None else None
        url = getattr(rule, "doc_url", None) if rule is not None else None
        ranks: dict[int, int | None] = {}
        for index in indexes:
            item = items[index]
            present = [loc for loc in item.locations if loc.evidence.present != "no"]
            positions = [_rank(loc.path, ranking, scope_roots) for loc in present]
            known = [position for position in positions if position is not None]
            ranks[index] = (
                min(known) if present and len(known) == len(positions) and ranking else None
            )
        ranked = sorted({rank for rank in ranks.values() if rank is not None})
        all_ranked = all(rank is not None for rank in ranks.values())
        distinct = len(ranked) == len([r for r in ranks.values() if r is not None])
        for index in indexes:
            item = items[index]
            missing = all(loc.evidence.present == "no" for loc in item.locations)
            if missing:
                order, order_rank = None, None
            elif ties == "coexist":
                order, order_rank = "coexist", None
            elif rule is None or ties not in {"first"} or not all_ranked or not distinct:
                order, order_rank = "unknown", None
            else:
                order_rank = ranked.index(ranks[index]) + 1
                order = "higher" if order_rank == 1 else "lower"
            result[index] = _with_order(item, target, order, order_rank, url)
    return result


def _with_order(
    item: Item, target: str, order: str | None, order_rank: int | None, url: str | None
) -> Item:
    locations = []
    for location in item.locations:
        refs = tuple(
            replace(ref, order=order, order_rank=order_rank, rule_url=url)
            if ref.harness == target
            else ref
            for ref in location.harnesses
        )
        locations.append(replace(location, harnesses=refs))
    return replace(item, locations=tuple(locations))


def _order_rules_context(readers: _Readers, harnesses: Iterable[str]) -> dict[str, Any]:
    context: dict[str, Any] = {}
    for harness in harnesses:
        rules = {
            kind: {"url": getattr(rule, "doc_url", None), "text": getattr(rule, "text", None)}
            for kind, rule in _rules_for(readers, harness).items()
            if kind
        }
        if rules:
            context[harness] = rules
    return context


# -- build -----------------------------------------------------------------------


def _scan(readers: _Readers, ctx: Mapping[str, Any]) -> NativeScan:
    if readers.scan is None:
        return NativeScan()
    result = readers.scan(dict(ctx))
    return NativeScan(
        items=tuple(getattr(result, "items", ()) or ()),
        coverage=tuple(getattr(result, "coverage", ()) or ()),
        not_visible=tuple(getattr(result, "not_visible", ()) or ()),
        detected=tuple(getattr(result, "detected", ()) or ()),
        skipped=tuple(getattr(result, "skipped", ()) or ()),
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


def build(ctx: Mapping[str, Any], *, readers: _Readers | None = None) -> Inventory:
    """Observe the requested scopes and return the joined, selected inventory."""
    readers = readers if readers is not None else _readers()
    contexts = _scope_contexts(ctx)
    layers = [read_layer(scope_ctx) for scope_ctx in contexts]
    scan = _scan(readers, ctx)
    items, detected = join(layers, scan, readers)
    targets = list(ctx.get("targets") or ()) or None
    name = ctx.get("name")
    items = select(items, targets=targets, name=name)
    single = targets[0] if targets and len(targets) == 1 else None
    scope_roots = {scope_ctx.scope: str(scope_ctx.deploy_root) for scope_ctx in contexts}
    if single is not None:
        items = apply_order(items, single, readers, scope_roots)
    harnesses = tuple(sorted(detected))
    cwd = ctx.get("cwd")
    context: dict[str, Any] = {
        "roots": {
            "project": os.path.abspath(cwd) if cwd else None,
            "user": os.path.abspath(ctx.get("home") or os.path.expanduser("~")),
        },
        "scopes": list(ctx.get("scopes") or ()),
        "scopes_not_read": list(ctx.get("scopes_not_read") or ()),
        "harnesses": list(harnesses),
        "skipped": sorted(scan.skipped),
        "target": single,
        "name": name,
        "profiles_applied": [],
        "has_manifest": _has_manifest(cwd),
        "ancestor_manifest": _ancestor_manifest(cwd) if not _has_manifest(cwd) else None,
        "order_rules": _order_rules_context(readers, harnesses),
    }
    coverage = tuple(cell for layer in layers for cell in layer.coverage) + scan.coverage
    return Inventory(
        context=context,
        items=tuple(sorted(items, key=_sort_key)),
        coverage=coverage,
        not_visible=scan.not_visible,
    )


__all__ = ["NativeScan", "apply_order", "build", "join", "matches_name", "select"]
