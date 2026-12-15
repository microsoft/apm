"""The ``apm outdated --format json`` report (schema version 1).

A projection of the rows ``apm outdated`` already computes; it never
re-checks a dependency or parses rendered text.
"""

from __future__ import annotations

from ..core.json_envelope import (
    dependency_key_field,
    error_entry,
    report,
    safe_text,
)
from ..utils.credential_rendering import display_ref
from .outdated_row import OutdatedRow

COMMAND = "outdated"
SCHEMA_VERSION = 1

COMPARED = frozenset({"up-to-date", "outdated"})
FAILED = frozenset({"origin-conflict", "access-denied"})
# Every status a package entry can carry, in summary order.
STATUSES = (
    "outdated",
    "up-to-date",
    "unknown",
    "not-comparable",
    "skipped",
    "origin-conflict",
    "access-denied",
)
_PLACEHOLDERS = frozenset({"", "-", "(none)"})


def _value(text: str | None) -> str | None:
    """A displayed Current/Wanted/Latest cell, or null when it holds no value."""
    if text is None or text in _PLACEHOLDERS:
        return None
    return safe_text(display_ref(text))


def _locked(dep) -> dict:
    """The exact lockfile pin: a version is never conflated with a ref or SHA."""
    ref = display_ref(dep.resolved_ref)
    return {
        "version": safe_text(dep.version) if dep.version else None,
        "ref": safe_text(ref) if ref else None,
        "commit": safe_text(dep.resolved_commit) if dep.resolved_commit else None,
    }


def _known(dep, row: OutdatedRow | None = None) -> tuple:
    """The path-valued fields a row's prose may embed, replaced whole before it is shown."""
    return (
        row.package if row else None,
        dep.get_unique_key(),
        getattr(dep, "local_path", None),
        _replacement_path(dep),
    )


def _replacement_path(dep) -> str | None:
    """The local path a replaced dependency's bytes come from (``replacement: <path>``)."""
    if getattr(dep, "replacement", None) is None or not getattr(dep, "is_local_source", False):
        return None
    return dep.to_dependency_ref().local_path


def _checked_entry(dep, row: OutdatedRow) -> dict:
    return {
        "package": dependency_key_field(row.package),
        "lock_key": dependency_key_field(dep.get_unique_key()),
        "status": row.status,
        "basis": row.basis or None,
        "current": _value(row.current),
        "wanted": _value(row.wanted),
        "latest": _value(row.latest),
        "locked": _locked(dep),
        "source": safe_text(row.source, known=_known(dep, row)) or None,
        "outside_constraint": row.outside_constraint,
        "replacement": dep.replacement is not None,
        "available_tags": [safe_text(tag) for tag in row.extra_tags],
        "reason": safe_text(row.error, known=_known(dep, row)) if row.error else None,
    }


def _skipped_entry(dep, reason: str) -> dict:
    key = dependency_key_field(dep.get_unique_key())
    return {
        "package": key,
        "lock_key": key,
        "status": "skipped",
        "basis": None,
        "current": None,
        "wanted": None,
        "latest": None,
        "locked": _locked(dep),
        "source": None,
        "outside_constraint": False,
        "replacement": dep.replacement is not None,
        "available_tags": [],
        "reason": reason,
    }


def build_outdated_report(
    *,
    scope: str,
    locked: list,
    skipped: list[tuple[object, str]],
    checked: list[tuple[object, OutdatedRow]],
) -> tuple[dict, int]:
    """Return the JSON document and the exit code text mode would use.

    Exit 1 only when a marketplace row failed closed (origin conflict or
    denied access); unknown, skipped and not-comparable entries exit 0 and
    are reported as incomplete coverage instead.
    """
    entries = [_checked_entry(dep, row) for dep, row in checked]
    entries += [_skipped_entry(dep, reason) for dep, reason in skipped]
    counts = {status: 0 for status in STATUSES}
    for entry in entries:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    compared = sum(counts[status] for status in COMPARED)
    coverage = {
        "locked": len(locked),
        "compared": compared,
        "not_compared": len(locked) - compared,
        "complete": compared == len(locked),
    }
    errors = [
        error_entry(
            row.status,
            safe_text(row.error or f"{row.package}: {row.status}", known=_known(dep, row)),
            package=dependency_key_field(row.package),
        )
        for dep, row in checked
        if row.status in FAILED
    ]
    exit_code = 1 if errors else 0
    data = {
        "scope": scope,
        "coverage": coverage,
        "summary": counts,
        "packages": entries,
    }
    doc = report(COMMAND, ok=not errors, data=data, errors=errors, schema_version=SCHEMA_VERSION)
    return doc, exit_code
