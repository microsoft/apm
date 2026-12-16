"""Native (non-APM) scan of every harness's documented locations.

Public surface (the ``apm list`` interface contract):

* ``READERS`` -- the per-harness reader records (data, ``records.py``);
* ``scan(ctx) -> NativeScan(items, coverage, not_visible, skipped, order_rules)``;
* ``harnesses_for(path, scope, ctx=None) -> tuple[str, ...]``;
* ``tier_of(harness, path, scope, ctx=None) -> str | None`` (for ORDER).

``ctx`` is a mapping (or object) with ``cwd``, ``home`` and ``scopes``, plus
optional ``harnesses`` (the harnesses to read: the ``-t`` selection or the
detected set; omitted means every record, empty means none), ``detected`` (the detected set, for
``HarnessRef.detected``; default ``harnesses``), ``env``, ``platform`` and
``frontmatter``. Every read is bounded and offline; nothing here writes,
spawns, or raises for anything found on disk.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .records import READERS, ReaderRecord, ReaderSource
from .sources import (
    _ENV_PREFIX,
    _WIN_PREFIX,
    Observation,
    Root,
    ScanContext,
    read_source,
    repo_root,
    resolve,
)

__all__ = [
    "READERS",
    "NativeScan",
    "harnesses_for",
    "scan",
    "tier_of",
]

_DIR_FORMATS = frozenset({"skill-dirs", "md-files", "json-files", "record-dirs"})
_TIER = {
    "org-file": "reads",
    "harness-plugin": "reads",
    "self-reported": "self-reported",
    "unrecorded": "reads",
}
_OWNER = {"org-file": "org", "harness-plugin": "you"}


@dataclass(frozen=True)
class NativeScan:
    items: tuple[Any, ...]
    coverage: tuple[Any, ...]
    not_visible: tuple[Any, ...]
    skipped: tuple[str, ...] = ()
    order_rules: Mapping[str, Mapping[str, Mapping[str, str]]] = field(default_factory=dict)


# -- path -> harness index ----------------------------------------------------------


def _context(ctx: Any) -> ScanContext:
    if isinstance(ctx, ScanContext):
        return ctx
    if ctx is None:
        ctx = {"cwd": os.getcwd(), "home": os.path.expanduser("~")}
    return ScanContext.from_ctx(ctx)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _index(scan_ctx: ScanContext, repo: str | None) -> list[tuple[str, str, ReaderSource, str]]:
    """``(harness, scope, source, normalized root)`` for every resolvable source."""
    rows = []
    for record in READERS.values():
        if not record.is_harness:
            continue
        for source in record.sources:
            for root in resolve(source, scan_ctx, repo=repo) or ():
                rows.append((record.target, source.scope, source, _norm(root.path)))
    return rows


_ANCESTOR_LEVELS = 8


def _lookup_table(rows) -> dict[tuple[str, str, bool], list[tuple[str, ReaderSource]]]:
    """``(scope, root, is_dir_format) -> [(harness, source)]`` for O(depth) lookups."""
    table: dict[tuple[str, str, bool], list[tuple[str, ReaderSource]]] = {}
    for harness, scope, source, root in rows:
        table.setdefault((scope, root, source.format in _DIR_FORMATS), []).append((harness, source))
    return table


def _readers(table, path: str, scope: str) -> list[tuple[str, ReaderSource]]:
    target = _norm(path)
    found = list(table.get((scope, target, False), ())) + list(table.get((scope, target, True), ()))
    current = target
    for _ in range(_ANCESTOR_LEVELS):
        parent = os.path.dirname(current)
        if parent == current:
            break
        found.extend(table.get((scope, parent, True), ()))
        current = parent
    return found


_ENV_NAMES = tuple(
    sorted(
        {
            match.group(1)
            for record in READERS.values()
            for source in record.sources
            for match in (
                _ENV_PREFIX.match(source.path_template),
                _WIN_PREFIX.match(source.path_template),
            )
            if match is not None
        }
    )
)
_TABLES: dict[tuple, tuple[str | None, dict]] = {}


def _table_for(scan_ctx: ScanContext) -> tuple[str | None, dict]:
    """The repo root and path lookup table for this context, memoized per process."""
    key = (
        scan_ctx.cwd,
        scan_ctx.home,
        scan_ctx.platform,
        tuple(scan_ctx.env.get(name, "") for name in _ENV_NAMES),
    )
    if key not in _TABLES:
        if len(_TABLES) > 16:
            _TABLES.clear()
        repo = repo_root(scan_ctx.cwd) if scan_ctx.cwd else None
        _TABLES[key] = (repo, _lookup_table(_index(scan_ctx, repo)))
    return _TABLES[key]


def harnesses_for(path: str, scope: str, ctx: Any = None) -> tuple[str, ...]:
    """Harnesses whose reader record documents reading *path* at *scope*, sorted."""
    _, table = _table_for(_context(ctx))
    return tuple(sorted({harness for harness, _ in _readers(table, path, scope)}))


def tier_of(harness: str, path: str, scope: str, ctx: Any = None) -> str | None:
    """The ORDER tier *harness*'s record gives *path* (``None`` if it does not read it)."""
    _, table = _table_for(_context(ctx))
    for name, source in _readers(table, path, scope):
        if name == harness:
            return source.order_tier
    return None


# -- scan ---------------------------------------------------------------------------


def _order_rules(records: list[ReaderRecord]) -> dict[str, dict[str, dict[str, str]]]:
    return {
        record.target: {
            rule.kind: {"url": rule.doc_url, "text": rule.text} for rule in record.order_rules
        }
        for record in records
        if record.order_rules
    }


def _memo_key(source: ReaderSource, root: Root, harness: str) -> tuple:
    per_harness = harness if source.record_kind else None
    return (
        _norm(root.path),
        source.format,
        source.keys,
        source.suffixes,
        source.depth,
        source.scope,
        per_harness,
    )


def scan(ctx: Any) -> NativeScan:
    """Read every documented location of the selected harnesses once; never raises."""
    from apm_cli.lens import model

    scan_ctx = _context(ctx)
    repo, rows = _table_for(scan_ctx)
    chosen = ctx.get("detected") if isinstance(ctx, Mapping) else getattr(ctx, "detected", None)
    detected = set(chosen if chosen is not None else scan_ctx.harnesses)
    records = [READERS[name] for name in scan_ctx.harnesses]
    memo: dict[tuple, Any] = {}
    observations: dict[tuple, Observation] = {}
    coverage = []
    for record in records:
        for source in record.sources:
            if source.scope not in scan_ctx.scopes:
                continue
            roots = resolve(source, scan_ctx, repo=repo)
            if roots is None:
                if source.scope == "project" and source.anchor == "workspace" and scan_ctx.cwd:
                    coverage.append(
                        model.CoverageCell(
                            record.target,
                            source.scope,
                            source.path_template,
                            "unsupported",
                            "configured workspace is not resolved by a local scan",
                            source.doc_url,
                        )
                    )
                continue
            for root in roots:
                key = _memo_key(source, root, record.target)
                if key not in memo:
                    memo[key] = read_source(source, root, record.target, scan_ctx)
                read = memo[key]
                status = read.status
                if source.trust_gate and status == "read":
                    status = "trust-unknown"
                coverage.append(
                    model.CoverageCell(
                        record.target, source.scope, root.where, status, read.reason, source.doc_url
                    )
                )
                for obs in read.observations:
                    observations.setdefault((_norm(obs.path), obs.entry, obs.kind, obs.name), obs)
    joined = _join_plugin_declarations(list(observations.values()))
    items = tuple(_item(model, obs, rows, detected) for obs in joined)
    not_visible = tuple(
        model.NotVisible(record.target, channel.channel, channel.os, channel.doc_url)
        for record in records
        if record.is_harness
        for channel in record.unobservable
        if scan_ctx.platform in channel.os
    )
    skipped = tuple(record.target for record in records if record.is_harness and not record.sources)
    return NativeScan(items, tuple(coverage), not_visible, skipped, _order_rules(records))


_SCOPE_RANK = {"project": 0, "user": 1, "system": 2}


def _join_plugin_declarations(observations: list[Observation]) -> list[Observation]:
    """Fold plugin activation entries into the install records they name.

    A plugin activation entry in a settings file is evidence, not an item: it sets
    ``configured`` and ``evidence_source`` on every install record of the same
    harness with the same plugin id. Another harness's record with that id is a
    different plugin and never folds (#6764). The narrowest scope wins, and within
    a scope the file read last (for example a ``.local`` override). An entry naming
    no installed plugin stays as one plugin item with ``present: no``.
    """
    order = {id(obs): index for index, obs in enumerate(observations)}
    installs: dict[tuple[str | None, str], list[Observation]] = {}
    for obs in observations:
        if obs.kind == "plugin" and not obs.declaration and obs.plugin_id:
            installs.setdefault((obs.harness_record, obs.plugin_id), []).append(obs)
    chosen: dict[tuple[str | None, str], Observation] = {}
    for obs in sorted(
        (obs for obs in observations if obs.declaration),
        key=lambda obs: (_SCOPE_RANK.get(obs.scope, 3), -order[id(obs)]),
    ):
        chosen.setdefault((obs.harness_record, obs.plugin_id or obs.name), obs)
    kept = [obs for obs in observations if not obs.declaration]
    for key, declaration in chosen.items():
        matches = installs.get(key)
        if not matches:
            kept.append(declaration)
            continue
        for install in matches:
            install.configured = declaration.configured
            install.evidence_source = declaration.where
            install.declared_scope = declaration.scope
    return kept


def _item(model: Any, obs: Observation, rows, detected: set[str]) -> Any:
    harnesses = tuple(
        model.HarnessRef(harness, detected=harness in detected)
        for harness in sorted({name for name, _ in _readers(rows, obs.path, obs.scope)})
    )
    source = model.Source(
        layer=obs.layer,
        owner=_OWNER.get(obs.layer, "none"),
        tier=_TIER.get(obs.layer, "reads"),
        package=obs.package,
        plugin_id=obs.plugin_id,
        self_reported=obs.self_reported,
        record_kind=obs.record_kind,
        where=obs.where,
        declared_scope=obs.declared_scope,
    )
    evidence = model.Evidence(
        declared="n/a",
        present=obs.present,
        configured=obs.configured,
        content="not-checked",
        evidence_source=obs.evidence_source,
        reason=obs.reason,
    )
    location = model.Location(obs.path, obs.entry, harnesses, (), evidence)
    return model.Item(
        obs.kind,
        obs.name,
        obs.scope,
        source,
        "found",
        (location,),
        description=obs.description,
        mcp=obs.mcp,
    )
