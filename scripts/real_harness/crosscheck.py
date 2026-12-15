"""Cross-check ``apm list -f json`` against what a real harness reports (#5751).

``apm list`` reads files and never asks a harness. This oracle compares its
claims with what Claude Code and Copilot CLI report, in the real-harness deploy
worlds, on the fields both sides can state. Comparable fields:

``path``
    The file or folder an item is read from. apm list: the location ``path``
    of an item for that harness. Claude Code (loaded, ``claude -p`` ``init``
    event): a plugin's ``path``; an MCP server's ``source`` names its config
    file (``project`` -> ``<project>/.mcp.json``; ``user``, ``local`` ->
    ``~/.claude.json``). Copilot CLI (configured, list commands): a skill's
    ``path``, an MCP server's and an instruction's ``sourcePath``. Equal after
    resolving symlinks.
``version``
    apm list: the item's locked package ``version``. Claude Code: a plugin's
    ``version`` (loaded). Copilot CLI: a plugin's ``version`` (configured).
``digest``
    The content digest of the item's files, compared only once the paths
    agree and only for a ``hash`` or ``walk`` content check. apm list states
    ``content: matches`` or ``modified`` against the lockfile; the lockfile
    records each file's sha256. The harness side is the sha256 of the bytes at
    the path the harness names. Both are folded into one digest over the
    sorted (relative path, sha256) pairs. A mismatch is apm list saying
    ``matches`` while the bytes differ from the lock, or ``modified`` while
    they equal it.

Always a failure, never an abstention: a harness path that resolves outside
the world's deploy root (the project, or the user home at user scope), or
that passes through a symlink, which the lockfile never records. The digest
is then never taken from bytes the harness did not read in place.

Never a mismatch (the comparison abstains, with its reason):

* an apm list location whose content is ``unverifiable`` or ``not-checked``,
  or whose ``present`` is not ``yes`` (unknown to apm list);
* a field one side does not state (Claude lists skills by name only; apm list
  states no version for a harness-registered plugin);
* a harness item apm list does not report, and an apm list item the harness
  does not report: completeness is out of scope;
* any runtime-only fact (connection status, enabled flags).

Abstentions are listed per field in the report and never count as a
comparison: a world where no field was compared fails the lane.

Basis: Claude reports come from a session (``loaded``). Copilot list commands
only say what is configured; they are compared with basis ``configured`` and
can never credit a load (:func:`loaded_items` returns only ``loaded`` rows).

Seeded controls: for every field with an agreeing comparison, the oracle
re-runs that comparison with the apm list side changed (another path, another
version, the opposite content claim) and must report a mismatch naming the item
and both values. A control that stays green fails the lane.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

FIELDS = ("path", "version", "digest")
_LOCK_HASH = re.compile(r"^\s+(\S+): sha256:([0-9a-f]{64})\s*$", re.M)
_ABSTAIN_CONTENT = ("unverifiable", "not-checked")


@dataclass(frozen=True)
class Claim:
    """One apm list location of an item for one harness."""

    kind: str
    name: str
    scope: str
    path: str
    present: str
    content: str
    content_check: str | None
    version: str | None


@dataclass(frozen=True)
class Report:
    """One item a harness reports, with the basis of the report."""

    kind: str
    name: str
    basis: str
    path: str | None = None
    version: str | None = None


def claims(listing: dict, harness: str) -> list[Claim]:
    """The apm list locations that name *harness* among their targets."""
    found = []
    for item in listing.get("items") or []:
        version = ((item.get("source") or {}).get("locked") or {}).get("version")
        for location in item.get("locations") or []:
            if harness not in (location.get("targets") or []):
                continue
            evidence = location.get("evidence") or {}
            found.append(
                Claim(
                    kind=item["kind"],
                    name=item["name"],
                    scope=item.get("scope", ""),
                    path=location["path"],
                    present=evidence.get("present", "unknown"),
                    content=evidence.get("content", "not-checked"),
                    content_check=evidence.get("content_check"),
                    version=version,
                )
            )
    return found


def claude_reports(init: dict | None, project: Path, home: Path) -> list[Report]:
    """What a Claude Code session loaded, from its ``init`` event."""
    if not init:
        return []
    config = {"project": project / ".mcp.json", "user": home / ".claude.json"}
    config["local"] = config["user"]
    reports = [
        Report("plugin", p["name"], "loaded", p.get("path"), p.get("version"))
        for p in init.get("plugins") or []
        if p.get("path") and p.get("path") != "builtin"
    ]
    for server in init.get("mcp_servers") or []:
        path = config.get(server.get("source", ""))
        if path is not None and server.get("status") == "connected":
            reports.append(Report("mcp", server["name"], "loaded", str(path)))
    reports.extend(Report("skill", name, "loaded") for name in init.get("skills") or [])
    return reports


def copilot_reports(lists: dict[str, object], project: Path) -> list[Report]:
    """What Copilot CLI list commands say is configured (never loaded)."""
    reports = [
        Report("skill", s["name"], "configured", s.get("path"))
        for s in lists.get("skill") or []
        if isinstance(s, dict) and s.get("name")
    ]
    servers = (lists.get("mcp") or {}).get("mcpServers") or {}
    reports.extend(
        Report("mcp", name, "configured", server.get("sourcePath"))
        for name, server in servers.items()
        if isinstance(server, dict)
    )
    for entry in lists.get("instruction") or []:
        source = entry.get("sourcePath") or ""
        label = entry.get("label") or Path(source).name
        name = label.removesuffix(".md").removesuffix(".instructions")
        path = source if os.path.isabs(source) else str(project / source)
        reports.append(Report("instruction", name, "configured", path if source else None))
    reports.extend(
        Report("plugin", p["name"], "configured", None, p.get("version"))
        for p in lists.get("plugin") or []
        if isinstance(p, dict) and p.get("name")
    )
    return reports


def lock_hashes(lock_text: str) -> dict[str, str]:
    """The lockfile's recorded sha256 per deployed file (root-relative path)."""
    return dict(_LOCK_HASH.findall(lock_text))


def _fold(pairs: dict[str, str]) -> str:
    text = "\n".join(f"{rel}\0{digest}" for rel, digest in sorted(pairs.items()))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def disk_digest(path: Path) -> str | None:
    """The folded digest of the files at *path* (a file or a folder)."""
    if path.is_file():
        return _fold({path.name: hashlib.sha256(path.read_bytes()).hexdigest()})
    if not path.is_dir():
        return None
    files = sorted(f for f in path.rglob("*") if f.is_file())
    return _fold(
        {f.relative_to(path).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    )


def lock_digest(path: Path, root: Path, recorded: dict[str, str]) -> str | None:
    """The folded digest the lock records for the files at *path*, or None."""
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    if rel in recorded:
        return _fold({Path(rel).name: recorded[rel]})
    prefix = rel + "/"
    pairs = {key[len(prefix) :]: value for key, value in recorded.items() if key.startswith(prefix)}
    return _fold(pairs) if pairs else None


def _same_path(left: str, right: str) -> bool:
    return os.path.realpath(left) == os.path.realpath(right)


def compare(claim: Claim, report: Report, root: Path, recorded: dict[str, str]) -> list[dict]:
    """One row per field: agree, mismatch (both values) or abstain (reason)."""

    def row(field: str, verdict: str, apm: object = None, harness: object = None, why: str = ""):
        return {
            "item": f"{claim.kind} {claim.name} ({claim.scope})",
            "field": field,
            "basis": report.basis,
            "verdict": verdict,
            "apm_list": apm,
            "harness": harness,
            "reason": why,
        }

    if claim.present != "yes" or claim.content in _ABSTAIN_CONTENT:
        why = f"apm list reports present={claim.present}, content={claim.content}"
        return [row(field, "abstain", why=why) for field in FIELDS]
    rows = []
    if report.path is None:
        rows.append(row("path", "abstain", claim.path, why="the harness states no path"))
    elif _same_path(claim.path, report.path):
        rows.append(row("path", "agree", claim.path, report.path))
    else:
        rows.append(row("path", "mismatch", claim.path, report.path))
    if claim.version is None or report.version is None:
        side = "apm list" if claim.version is None else "the harness"
        rows.append(row("version", "abstain", claim.version, report.version, f"{side} states none"))
    else:
        verdict = "agree" if claim.version == report.version else "mismatch"
        rows.append(row("version", verdict, claim.version, report.version))
    rows.append(_digest_row(claim, report, root, recorded, row, rows[0]["verdict"]))
    return rows


def escapes(path: Path, root: Path) -> str | None:
    """Why the bytes at *path* are not read in place under *root*, or None."""
    real_root = Path(os.path.realpath(root))
    real = Path(os.path.realpath(path))
    if real != real_root and real_root not in real.parents:
        return f"{path} resolves outside the deploy root {root} (to {real})"
    current = Path(os.path.abspath(root))
    for part in Path(os.path.abspath(path)).relative_to(current).parts:
        current = current / part
        if current.is_symlink():
            return f"{path} passes through a symlink the lock does not record ({current})"
    if real.is_dir():
        linked = next((f for f in sorted(real.rglob("*")) if f.is_symlink()), None)
        if linked is not None:
            return f"{path} holds a symlink the lock does not record ({linked})"
    return None


def _digest_row(claim, report, root, recorded, row, path_verdict: str) -> dict:
    if path_verdict != "agree":
        return row("digest", "abstain", why="the paths do not agree")
    try:
        escape = escapes(Path(report.path), root)
    except ValueError:
        escape = f"{report.path} is not under the deploy root {root}"
    if escape:
        return row("digest", "mismatch", f"read in place under {root}", report.path, escape)
    if claim.content_check not in ("hash", "walk") or claim.content not in ("matches", "modified"):
        return row("digest", "abstain", why=f"content check {claim.content_check} states no bytes")
    locked = lock_digest(Path(claim.path), root, recorded)
    actual = disk_digest(Path(report.path))
    if locked is None or actual is None:
        return row("digest", "abstain", why="the lock or the harness path holds no files")
    claimed = f"{claim.content} (lock {locked})"
    agrees = (claim.content == "matches") == (locked == actual)
    return row("digest", "agree" if agrees else "mismatch", claimed, actual)


def crosscheck(
    listing: dict, harness: str, reports: list[Report], root: Path, recorded: dict[str, str]
) -> dict:
    """Every comparison, the mismatches and one seeded control per comparable field."""
    by_key: dict[tuple[str, str], list[Claim]] = {}
    for claim in claims(listing, harness):
        by_key.setdefault((claim.kind, claim.name), []).append(claim)
    rows: list[dict] = []
    pairs: list[tuple[Claim, Report]] = []
    for report in reports:
        candidates = by_key.get((report.kind, report.name), [])
        if not candidates:
            continue
        same = [c for c in candidates if report.path and _same_path(c.path, report.path)]
        claim = (same or candidates)[0]
        pairs.append((claim, report))
        rows.extend(compare(claim, report, root, recorded))
    controls = [
        _control(field, pairs, root, recorded)
        for field in FIELDS
        if any(r["field"] == field and r["verdict"] == "agree" for r in rows)
    ]
    abstained: dict[str, list[str]] = {field: [] for field in FIELDS}
    for r in rows:
        if r["verdict"] == "abstain":
            abstained[r["field"]].append(f"{r['item']}: {r['reason']}")
    return {
        "harness": harness,
        "comparisons": rows,
        "compared": sum(r["verdict"] != "abstain" for r in rows),
        "abstained": abstained,
        "mismatches": [r for r in rows if r["verdict"] == "mismatch"],
        "controls": controls,
    }


def loaded_items(result: dict) -> set[str]:
    """Items a session reported loaded with no disagreement; configured rows never count."""
    rows = [r for r in result.get("comparisons", []) if r["basis"] == "loaded"]
    bad = {r["item"] for r in rows if r["verdict"] == "mismatch"}
    return {r["item"] for r in rows if r["verdict"] == "agree"} - bad


_SEEDS = {
    "path": lambda c: replace(c, path=c.path + ".seeded"),
    "version": lambda c: replace(c, version=f"{c.version}-seeded"),
    "digest": lambda c: replace(c, content="modified" if c.content == "matches" else "matches"),
}


def _control(field: str, pairs, root: Path, recorded: dict[str, str]) -> dict:
    """Seed a disagreement on *field* in the first agreeing pair; it must go red."""
    for claim, report in pairs:
        agreed = {r["field"]: r["verdict"] for r in compare(claim, report, root, recorded)}
        if agreed.get(field) != "agree":
            continue
        seeded = {r["field"]: r for r in compare(_SEEDS[field](claim), report, root, recorded)}
        hit = seeded[field]
        return {
            "field": field,
            "item": hit["item"],
            "red": hit["verdict"] == "mismatch",
            "detail": describe(hit),
        }
    return {"field": field, "item": None, "red": False, "detail": "no agreeing pair to seed"}


def describe(row: dict) -> str:
    """The failure line: the item, the field and both values."""
    reason = f" ({row['reason']})" if row.get("reason") else ""
    return (
        f"{row['item']} {row['field']}: apm list says {row['apm_list']}, "
        f"the harness ({row['basis']}) says {row['harness']}{reason}"
    )


def problems(result: dict, world: str) -> list[str]:
    """Why a world's cross-check fails the lane (empty when it passes)."""
    found = [f"{world}: {describe(row)}" for row in result.get("mismatches", [])]
    if not result.get("compared"):
        found.append(f"{world}: no field was comparable, so the cross-check proved nothing")
    found.extend(
        f"{world}: seeded {c['field']} disagreement stayed green ({c['detail']})"
        for c in result.get("controls", [])
        if not c["red"]
    )
    return found


def load_json(text: str) -> object:
    """Parse a list command's JSON output, or None."""
    try:
        return json.loads(text)
    except ValueError:
        return None
