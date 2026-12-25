"""The ``apm deps list --format json`` report (schema version 1).

A projection of the package rows ``_resolve_scope_deps`` already builds for
the text table: no second inventory, and no installed-path or manifest data
beyond the allowlisted fields below.
"""

from __future__ import annotations

from ...core.json_envelope import report, safe_text
from ._inventory import NOTE_UNRECORDED, McpResult, TargetEvidence, TargetsResult

COMMAND = "deps list"
SCHEMA_VERSION = 1

PRIMITIVE_KINDS = ("prompts", "instructions", "agents", "skills", "hooks")


def _targets(result: TargetsResult | None) -> dict:
    """Recorded deployment targets with their evidence; never inferred."""
    if result is None:
        return {
            "evidence": TargetEvidence.UNAVAILABLE.value,
            "names": [],
            "notes": [NOTE_UNRECORDED],
        }
    return {
        "evidence": result.evidence.value,
        "names": [safe_text(name) for name in result.targets],
        "notes": [safe_text(note) for note in result.notes],
    }


def _mcp_servers(result: McpResult | None) -> int | None:
    return None if result is None else result.count


def package_entry(pkg: dict) -> dict:
    """One installed package; ``version`` is null when the manifest has none."""
    version = pkg.get("version")
    primitives = pkg.get("primitives") or {}
    insecure = bool(pkg.get("is_insecure"))
    return {
        "name": safe_text(pkg["name"]),
        "version": None if version in (None, "", "unknown") else safe_text(version),
        "source": safe_text(pkg.get("source")),
        "orphaned": bool(pkg.get("is_orphaned")),
        "insecure": insecure,
        "insecure_via": safe_text(pkg.get("insecure_via")) if insecure else None,
        "primitives": {kind: int(primitives.get(kind, 0)) for kind in PRIMITIVE_KINDS},
        "mcp_servers": _mcp_servers(pkg.get("mcps")),
        "targets": _targets(pkg.get("recorded_targets")),
    }


def scope_entry(
    scope: str,
    packages: list[dict] | None,
    orphaned: list[str] | None,
    uninspected: list[str],
) -> dict:
    """One scope's inventory; ``installed`` is false when ``apm_modules`` is absent."""
    return {
        "scope": scope,
        "installed": packages is not None,
        "packages": [package_entry(pkg) for pkg in packages or []],
        "orphaned": [safe_text(name) for name in orphaned or []],
        "uninspected": [safe_text(name) for name in uninspected],
    }


def build_deps_list_report(scopes: list[dict], *, insecure_only: bool) -> dict:
    complete = all(not scope["uninspected"] for scope in scopes)
    data = {
        "filters": {"insecure": insecure_only},
        "complete": complete,
        "scopes": scopes,
    }
    return report(COMMAND, ok=True, data=data, schema_version=SCHEMA_VERSION)
