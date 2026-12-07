"""Keep the fields this APM does not know across a lockfile rewrite (#4261, #5549).

APM never interprets an unknown key (one :mod:`apm_cli.deps.lockfile_fields`
does not register, including the ``x-`` vendor extensions of req-lk-014), but
a rewrite keeps it, carried only from the destination's own previous lockfile:

* top level: ``x-`` keys always; any other unknown key while the dependency
  graph is unchanged (it may describe the graph it was written for);
* dependency rows: while the row's resolved content fingerprint is unchanged;
* deployment rows: while the row's ``content_hash`` and ``active_owner`` are
  unchanged.

Per-entry ``x-`` keys survive even a stale row (req-lk-014).

Carrying runs before the no-op comparison, so a run that changes nothing
leaves the file byte-identical.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from .lockfile_fields import is_vendor_key, unknown_top_level, vendor_only

__all__ = ["carry_unknown_fields", "unknown_top_level"]

_SELF_KEY = "."
_FINGERPRINT = ("resolved_commit", "resolved_hash", "version", "content_hash", "source_digest")


def _fingerprint(dep: Any) -> tuple[object, ...]:
    return tuple(getattr(dep, name, None) for name in _FINGERPRINT)


def _graph(lock: Any) -> dict[str, tuple[object, ...]]:
    return {key: _fingerprint(dep) for key, dep in lock.dependencies.items() if key != _SELF_KEY}


def carry_unknown_fields(lock: Any, existing: Any) -> None:
    """Carry *existing*'s unknown fields onto *lock*, which is about to replace it."""
    if existing is None:
        return
    _carry_dependency_fields(lock, existing)
    _carry_deployment_extras(lock, existing)
    _carry_top_level(lock, existing, same_graph=_graph(lock) == _graph(existing))


def _carry_dependency_fields(lock: Any, existing: Any) -> None:
    for key, dep in lock.dependencies.items():
        prior = existing.dependencies.get(key)
        if key == _SELF_KEY or prior is None or dep is prior:
            continue
        if _fingerprint(dep) != _fingerprint(prior):
            # Fields describing the old content are stale-derived: drop them,
            # except x- vendor keys, which survive at every level (req-lk-014).
            if dep._unknown_fields in (prior._unknown_fields, {}):
                dep._unknown_fields = vendor_only(prior._unknown_fields)
        elif not dep._unknown_fields and prior._unknown_fields:
            dep._unknown_fields = dict(prior._unknown_fields)


def _carry_deployment_extras(lock: Any, existing: Any) -> None:
    prior_records = existing.deployment_ledger.records
    if not any(record.extra for record in prior_records.values()):
        return
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.deployment_state import DeploymentLedger

    if not lock.deployment_ledger.records:
        # Built now exactly as serialisation would, so the extras survive it.
        lock.deployment_ledger = DeploymentLedgerCodec.from_lockfile(lock)
    records = dict(lock.deployment_ledger.records)
    for key, record in records.items():
        prior = prior_records.get(key)
        if prior is None or not prior.extra:
            continue
        if (prior.content_hash, prior.active_owner) != (record.content_hash, record.active_owner):
            # Fields describing the old content or owner are stale-derived:
            # drop them, except x- vendor keys (req-lk-014).
            if record.extra in (prior.extra, {}):
                records[key] = replace(record, extra=vendor_only(prior.extra))
        elif not record.extra:
            records[key] = replace(record, extra=prior.extra)
    lock.deployment_ledger = DeploymentLedger(records=records)


def _carry_top_level(lock: Any, existing: Any, *, same_graph: bool) -> None:
    for key, value in existing._extensions.items():
        if same_graph or is_vendor_key(key):
            lock._extensions.setdefault(key, value)
        elif key in lock._extensions and lock._extensions[key] == value:
            # Read from the same file, but written for a graph that changed.
            del lock._extensions[key]
