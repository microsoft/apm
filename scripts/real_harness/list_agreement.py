"""#5751: does ``apm list -f json`` agree with what the real harness reports?

Comparable fields, defined before the check is enabled. Each is compared only
when BOTH sides state it; a value either side leaves unknown (absent, null,
``unknown``, ``unverifiable``, ``not-checked``) is never a mismatch, and facts
only the harness knows at runtime are never compared.

=============  ======================================  =========================================
field          apm list -f json (kind "plugin" item)   harness
=============  ======================================  =========================================
``plugin_id``  ``source.plugin_id`` (name@marketplace)  Claude: init ``plugins[].source``;
                                                        Copilot: ``copilot plugin list`` entry
``path``       a location whose ``path`` is the         Claude: init ``plugins[].path``
               plugin root (not a settings file)        (realpath on both sides)
``version``    ``source.locked.version``                Claude: init ``plugins[].version``;
                                                        Copilot: ``copilot plugin list`` ``(vX)``
``digest``     ``evidence.content_check.digest``        sha256 of the files under the path the
                                                        harness reports (Claude only)
=============  ======================================  =========================================

Claude's init event lists what a session LOADED. Copilot's list commands
report CONFIGURED items, not loaded ones, so a Copilot comparison is labelled
``configured`` and never read as a load. Neither side is checked for
completeness: an item only one side names is not a mismatch.

Today (#5754 JSON) ``apm list`` states only ``plugin_id`` for a native plugin
(``content: not-checked``, no root path, no locked version), so path, version
and digest stay unknown until it reports them; the check then compares them
with no change here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

FIELDS = ("plugin_id", "path", "version", "digest")
UNKNOWN = frozenset({"", "unknown", "unverifiable", "not-checked", "n/a"})
_COPILOT_ENTRY = re.compile(r"(?P<id>[\w.-]+@[\w.-]+) \(v(?P<version>[^)]+)\)")


def known(value: object) -> bool:
    return value is not None and str(value) not in UNKNOWN


def tree_digest(root: Path) -> str | None:
    """sha256 over sorted (relative path, file sha256) pairs; None when *root* is no dir."""
    if not root.is_dir():
        return None
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _real(path: object) -> str | None:
    return os.path.realpath(str(path)) if known(path) else None


def apm_view(doc: dict) -> dict[str, dict]:
    """Per plugin name, the comparable fields ``apm list -f json`` states (None = unknown)."""
    out: dict[str, dict] = {}
    for item in doc.get("items") or []:
        if item.get("kind") != "plugin":
            continue
        source = item.get("source") or {}
        row = {
            "plugin_id": source.get("plugin_id"),
            "version": (source.get("locked") or {}).get("version"),
            "path": None,
            "digest": None,
        }
        for location in item.get("locations") or []:
            path = location.get("path") or ""
            if path.endswith(".json"):
                continue  # a settings entry, not the plugin root
            row["path"] = _real(path)
            check = (location.get("evidence") or {}).get("content_check")
            if isinstance(check, dict):
                row["digest"] = check.get("digest")
        out[item.get("name")] = row
    return out


def claude_view(init: dict | None) -> dict[str, dict]:
    """Per plugin name, what Claude's init event says the session loaded."""
    out: dict[str, dict] = {}
    for plugin in (init or {}).get("plugins") or []:
        path = plugin.get("path")
        if not known(path) or path == "builtin":
            continue
        out[plugin.get("name")] = {
            "plugin_id": plugin.get("source"),
            "path": _real(path),
            "version": plugin.get("version"),
            "digest": tree_digest(Path(path)),
        }
    return out


def copilot_view(plugin_list: str) -> dict[str, dict]:
    """Per plugin name, what ``copilot plugin list`` says is CONFIGURED (never loaded)."""
    out: dict[str, dict] = {}
    for match in _COPILOT_ENTRY.finditer(plugin_list):
        name = match.group("id").split("@", 1)[0]
        out[name] = {"plugin_id": match.group("id"), "version": match.group("version")}
    return out


def compare(apm: dict[str, dict], harness: dict[str, dict], who: str) -> dict:
    """Mismatches on fields both sides state, naming the item and both values."""
    compared, mismatches, unknown = [], [], []
    for name in sorted(set(apm) & set(harness)):
        for field in FIELDS:
            mine, theirs = apm[name].get(field), harness[name].get(field)
            if not (known(mine) and known(theirs)):
                unknown.append(f"{name}.{field}")
                continue
            compared.append(f"{name}.{field}")
            if str(mine) != str(theirs):
                mismatches.append(
                    f"{name}: {field}: apm list says {mine!r}, {who} reports {theirs!r}"
                )
    return {
        "who": who,
        "compared": compared,
        "unknown": unknown,
        "mismatches": mismatches,
        "errors": [],
    }


def agreement(apm_stdout: str, harness: str, evidence: dict) -> dict:
    """The comparison for one cell, from ``apm list -f json`` stdout and the cell's evidence."""
    try:
        doc = json.loads(apm_stdout)
    except ValueError:
        return {"errors": ["apm list -f json printed no JSON document"], "mismatches": []}
    apm = apm_view(doc)
    if harness == "claude":
        init = evidence.get("init") or {}
        return compare(apm, claude_view(init), "claude (loaded)")
    lists = evidence.get("lists") or {}
    return compare(apm, copilot_view(lists.get("plugin_list", "")), "copilot (configured)")
