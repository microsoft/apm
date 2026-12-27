"""Prune never deletes what a surviving manifest still declares, on generated graphs (#4989).

PROMISE: P-OWN-orphan-package-selection -- ``apm prune`` removes a local
package only when no surviving manifest declares it; every row it keeps
without a surviving declaration is named (source: #4989 scope record).
CELL: OP=prune SRC=local PRIM=skill SCOPE=project LOCK=consistent
GRAPH=generated: small random DAGs of local packages with symlink aliases,
respelled paths and shared descendants; one declared root is dropped and one
surviving manifest loses an edge before prune.

The oracle is a plain breadth-first walk over the generator's own record of
the surviving manifests; it never calls prune's reachability owner. Seeds
are fixed, plus one random seed per run that is printed with any failure.
"""

from __future__ import annotations

import os
import random
import re
import shlex
import shutil
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.models.apm_package import clear_apm_yml_cache
from apm_cli.utils.yaml_io import dump_yaml, load_yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-OWN-orphan-package-selection", "P-INV-I7"),
]

# 1057546234: a survivor left reachable only through dev keeps its dev flag (#5776).
# 628739199: a promoted survivor whose parent prune keeps becomes the nearest
# parent of a row recorded elsewhere; prune draws that row under it (#6327, #6435).
# 262487527: prune redraws a survivor under a promoted parent it re-keys direct;
# its depth must follow that parent (#6421).
# 90305835: apm.yml promotes p4; install records p6 under it, spelled
# ../../vendor/p6, so prune must draw p6 there too, not keep ../p6 (#6435).
# 1423614487: prune keeps alias p2 (its resolved_by parent stays, record v4) and
# redraws p3 under it; install --no-frozen re-records p2 and p3 follows it.
# 651496803: apm.yml promotes p3, whose child p4 install draws under it through
# the alias ../p4-link; prune blocks that promotion and keeps p3's row (#7801).
# 1124: the same for p2, promoted from under p0, whose child p3 install draws
# under it through ../p3-link; prune keeps p2's transitive row (#7801).
_FIXED_SEEDS = (
    *range(200),
    1057546234,
    628739199,
    262487527,
    90305835,
    1423614487,
    651496803,
    1124,
)
_CHUNK = 25
_CHUNKS = len(_FIXED_SEEDS) // _CHUNK
_PATCH_UPDATES = "apm_cli.commands._helpers.check_for_updates"


@dataclass
class _Graph:
    """The generator's own record: names, spelled edges and declared roots."""

    names: list[str]
    edges: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    roots: list[str] = field(default_factory=list)
    aliased: set[str] = field(default_factory=set)
    dev_roots: set[str] = field(default_factory=set)
    motif: tuple[str, str] | None = None


def _spell(rng: random.Random, graph: _Graph, target: str) -> str:
    style = rng.choice(("plain", "alias", "respelled"))
    if style == "alias":
        graph.aliased.add(target)
        return f"../{target}-link"
    if style == "respelled":
        return f"../../vendor/{target}"
    return f"../{target}"


def _generate(seed: int) -> _Graph:
    rng = random.Random(seed)  # noqa: S311 -- reproducible test graphs
    names = [f"p{index}" for index in range(rng.randint(4, 8))]
    graph = _Graph(names=names, edges={name: [] for name in names})
    tops: set[str] = set()
    if len(names) >= 6 and rng.random() < 0.5:
        # A kept parent chain whose top later drops it: d -> e -> {f, h} and
        # a -> z -> f through an alias, so f's recorded parent chain stays.
        d, a, e, z, f, h = (names[index] for index in sorted(rng.sample(range(len(names)), 6)))
        for parent, child, spelled in (
            (d, e, f"../{e}"),
            (e, f, f"../{f}"),
            (e, h, f"../{h}"),
            (a, z, f"../{z}"),
            (z, f, f"../{f}-link"),
        ):
            graph.edges[parent].append((child, spelled))
        graph.aliased.add(f)
        graph.motif = (d, e)
        tops = {d, a}
    for low, parent in enumerate(names):
        for child in names[low + 1 :]:
            planted = {planted for planted, _ in graph.edges[parent]}
            if child not in tops and child not in planted and rng.random() < 0.35:
                graph.edges[parent].append((child, _spell(rng, graph, child)))
    # A shared descendant: one package declared by two earlier packages.
    shared = rng.choice([name for name in names[2:] if name not in tops])
    for parent in rng.sample(names[: names.index(shared)], 2):
        if shared not in {child for child, _ in graph.edges[parent]}:
            graph.edges[parent].append((shared, _spell(rng, graph, shared)))
    children = {child for edges in graph.edges.values() for child, _ in edges}
    graph.roots = [name for name in names if name not in children]
    if len(graph.roots) < 2:
        graph.roots.append(rng.choice([name for name in names if name not in graph.roots]))
    # Production and dev roots mix; a separate stream keeps each seed's graph shape.
    dev = random.Random(seed ^ 0xDE7)  # noqa: S311 -- reproducible test graphs
    graph.dev_roots = {root for root in graph.roots if dev.random() < 0.5}
    return graph


def _write_package(vendor: Path, graph: _Graph, name: str) -> None:
    manifest: dict = {"name": name, "version": "1.0.0"}
    if graph.edges[name]:
        manifest["dependencies"] = {"apm": [spelled for _, spelled in graph.edges[name]]}
    (vendor / name).mkdir(parents=True, exist_ok=True)
    dump_yaml(manifest, vendor / name / "apm.yml")
    skill = vendor / name / ".apm" / "skills" / f"{name}-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}\n",
        encoding="utf-8",
    )


def _write_project(project: Path, graph: _Graph) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {
                "apm": [f"./vendor/{root}" for root in graph.roots if root not in graph.dev_roots]
            },
            "devDependencies": {
                "apm": [f"./vendor/{root}" for root in graph.roots if root in graph.dev_roots]
            },
        },
        project / "apm.yml",
    )
    clear_apm_yml_cache()


def _needed(graph: _Graph, kept: frozenset[str] = frozenset()) -> set[str]:
    """Plain BFS over the surviving manifests: every package still declared.

    Surviving manifests are the declared roots' and those of packages prune
    keeps and names (a kept package's manifest still declares its children).
    """
    seen = {*graph.roots, *kept}
    queue = sorted(seen)
    while queue:
        for child, _ in graph.edges[queue.pop(0)]:
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return seen


def _run(project: Path, *args: str):
    os.chdir(project)
    with patch(_PATCH_UPDATES, return_value=None):
        return CliRunner().invoke(cli, list(args))


def _rows(project: Path) -> list[dict]:
    lock = load_yaml(project / "apm.lock.yaml") or {}
    return list(lock.get("dependencies") or [])


def _deployed_bytes(project: Path, names) -> dict[str, bytes | None]:
    """Each package's deployed skill bytes, None when it is not deployed."""
    files = {name: project / ".claude" / "skills" / f"{name}-skill" / "SKILL.md" for name in names}
    return {name: path.read_bytes() if path.is_file() else None for name, path in files.items()}


_GRAPH_FIELDS = (
    "depth",
    "is_dev",
    "resolved_by",
    "declaring_parent",
    "local_path",
    "anchored_local_path",
)


def _graph_rows(project: Path) -> dict[str, dict]:
    """Each package's lock graph metadata by name, the part prune repairs (#5126)."""
    return _graph_rows_of(load_yaml(project / "apm.lock.yaml"))


def _graph_rows_of(lock: dict | None) -> dict[str, dict]:
    return {
        row.get("name"): {"repo_url": row["repo_url"], **{f: row.get(f) for f in _GRAPH_FIELDS}}
        for row in (lock or {}).get("dependencies") or []
    }


def _full_rows(lock: dict | None, edited: str | None) -> dict[str, dict]:
    """Every field of each dependency row by name, but the edited manifest's content
    hash (install's to record after prune edits that manifest)."""
    return {
        row.get("name"): {
            k: v for k, v in row.items() if not (k == "content_hash" and row.get("name") == edited)
        }
        for row in (lock or {}).get("dependencies") or []
    }


def _descendants(graph: _Graph, name: str) -> set[str]:
    seen: set[str] = set()
    queue = [name]
    while queue:
        for child, _ in graph.edges[queue.pop()]:
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return seen


# The lock identity and parent fields install re-records for a survivor whose
# recorded parent prune keeps (#5435 record v4); every other field is compared.
_IDENTITY_FIELDS = (
    "repo_url",
    "depth",
    "resolved_by",
    "declaring_parent",
    "local_path",
    "anchored_local_path",
)


def _masked(row: dict | None, fields) -> dict | None:
    return None if row is None else {k: v for k, v in row.items() if k not in fields}


def _drift(before: dict, after: dict, names, masked=None) -> list[str]:
    """Each named package whose graph metadata a fresh resolve changed.

    *masked* maps a name to the fields left out of its comparison.
    """
    masked = masked or {}
    return [
        f"{name}: {before.get(name)} -> {after.get(name)}"
        for name in sorted(names)
        if _masked(before.get(name), masked.get(name, ()))
        != _masked(after.get(name), masked.get(name, ()))
    ]


def _depth_breaks(rows: list[dict]) -> list[str]:
    """Rows whose depth is not one below their recorded parent's (#6421).

    A direct row counts as depth 1. The parent is the row ``declaring_parent``
    names, else the row ``resolved_by`` names when exactly one row has that
    identity; an ambiguous or self-matching parent is not checked, as prune
    leaves such a row's depth as recorded.
    """
    by_key = {_row_key(row): row for row in rows}
    shared = Counter(row["repo_url"] for row in rows)
    by_url = {row["repo_url"]: row for row in rows if shared[row["repo_url"]] == 1}
    broken = []
    for row in rows:
        parent = by_key.get(row.get("declaring_parent")) if row.get("declaring_parent") else None
        if parent is None and row.get("resolved_by"):
            parent = by_url.get(row["resolved_by"])
        if parent is None or parent is row:
            continue
        expected = (parent.get("depth") or 1) + 1
        if (row.get("depth") or 1) != expected:
            recorded = row.get("declaring_parent") or row.get("resolved_by")
            broken.append(
                f"{row.get('name')} at depth {row.get('depth')} under {recorded} "
                f"(depth {parent.get('depth') or 1}), expected {expected}"
            )
    return broken


def _kept_declared(seed, project: Path, rows, needed, exit_code: int, output: str) -> str | None:
    """The first broken promise after prune: a declared package lost, or an unnamed keep."""
    for name in sorted(needed):
        if not any(row.get("name") == name for row in rows):
            return f"seed {seed}: lock row of declared {name} deleted; {output}"
        if not (project / ".claude" / "skills" / f"{name}-skill" / "SKILL.md").is_file():
            return f"seed {seed}: deployed skill of declared {name} deleted; {output}"
    if exit_code != 0:
        return f"seed {seed}: prune exited {exit_code}; {output}"
    unnamed = [row["repo_url"] for row in rows if row.get("name") not in needed]
    return f"seed {seed}: {unnamed[0]} kept without a name; {output}" if unnamed else None


@dataclass(frozen=True)
class _Exempt:
    """Rows the convergence oracle skips, each for a stated reason."""

    rows: frozenset[str]  # named fail-closed keeps; a hand-dropped root (#3668)
    # Promoted or alias-spelled survivors: prune re-keys them as install does
    # (#5435); compared like every other row, and alone by the companion cell.
    rekeyed: frozenset[str]
    # Rows beneath a kept row: install moves their parent, depth and dev
    # status (or drops them) when it drops the row above.
    beneath: frozenset[str]
    # Of those, the alias-spelled survivors whose recorded parent prune kept:
    # install re-records their identity (and that of rows recorded under them)
    # on the next resolve, outside the #5435 trigger (record v4). Only their
    # identity and parent fields are skipped. A promoted survivor is never one:
    # prune promotes it and draws its rows under it itself (#6435).
    parent_kept: frozenset[str] = frozenset()
    # Rows whose own recorded parent prune removed: inside the trigger, never masked.
    parent_lost: frozenset[str] = frozenset()
    unchanged: bool = False  # prune left the lockfile bytes as they were
    # The survivor the edited apm.yml declares directly, if any.
    promoted: frozenset[str] = frozenset()
    # Of those, a promotion prune blocks fail-closed (#7801): install would draw
    # a child under it through an alias, and prune left both rows as they were.
    # Its row alone skips the comparison; the frozen refusal is asserted instead.
    blocked: frozenset[str] = frozenset()


def _identity(rows: dict, name: str) -> tuple:
    """A package's lock identity: its repo_url and whether it is recorded direct."""
    row = rows.get(name) or {}
    return row.get("repo_url"), row.get("resolved_by") is None


def _recorded_under(rows: dict, exempt: _Exempt) -> set[str]:
    """Rows the pruned lock records beneath an exempt row, through resolved_by.

    While prune keeps a row fail-closed it repairs no parent, so a row still
    recorded under it moves when install drops that row.
    """
    by_url = {row["repo_url"]: name for name, row in rows.items()}
    under = set(exempt.rows)
    grew = True
    while grew:
        grew = False
        for name, row in rows.items():
            if name not in under and by_url.get(row.get("resolved_by")) in under:
                under.add(name)
                grew = True
    return under


def _rekey_verdict(seed: int, settled: dict, after: dict, names: set[str]) -> str:
    """The companion's verdict on the #5435 rows *names*.

    Only a changed lock identity is the #5435 re-key: a new repo_url, a move
    between a direct and a transitive record (a promotion), or a row recorded
    under such a row. Any other change on these rows is reported unsigned.
    """
    rekeyed_all = {
        name
        for name in set(settled) | set(after)
        if _identity(settled, name) != _identity(after, name)
    }
    rekeyed_urls = {settled[name]["repo_url"] for name in rekeyed_all if name in settled}
    moved = [
        name
        for name in sorted(names)
        if name in rekeyed_all or (settled.get(name) or {}).get("resolved_by") in rekeyed_urls
    ]
    drift = _drift(settled, after, names - set(moved))
    if drift:
        return f"seed {seed}: install --no-frozen after prune changed {drift}"
    return f"seed {seed}: install re-keyed {moved}" if moved else "converged"


def _row_key(row: dict) -> str:
    """A local row's unique key, the one children name in ``declaring_parent``."""
    anchored = row.get("anchored_local_path")
    return f"local:{anchored}" if anchored else row.get("local_path")


def _follower_drift(settled: dict, after: dict, follows_kept: dict[str, str]) -> list[str]:
    """Each follower whose resolved_by is not its kept parent's identity after install.

    *follows_kept* maps a row prune redrew under a parent_kept survivor to that
    survivor; install may re-record the survivor, and the row then names it by
    its new repo_url, never by any other. An unchanged resolved_by is checked too:
    a parent re-keyed under an unmoved follower leaves the follower stale.
    """
    return [
        f"{name}: resolved_by {settled[name]['resolved_by']} -> {got}, "
        f"not {parent}'s {after.get(parent, {}).get('repo_url')}"
        for name, parent in sorted(follows_kept.items())
        if name in after
        and (got := after[name].get("resolved_by")) != (after.get(parent) or {}).get("repo_url")
    ]


def _fresh_install(project: Path, name: str):
    """A fresh install of *project*'s manifests in a copy named *name*: (result, lock bytes)."""
    fresh = project.parent / name
    shutil.copytree(project, fresh, symlinks=True)
    shutil.rmtree(fresh / "apm_modules", ignore_errors=True)
    (fresh / "apm.lock.yaml").unlink()
    clear_apm_yml_cache()
    installed = _run(fresh, "install")
    os.chdir(project)
    lock = fresh / "apm.lock.yaml"
    return installed, lock.read_bytes() if lock.is_file() else None


def _blocked_promotions(
    graph: _Graph, promoted, pre_prune: dict, pruned: dict, project: Path
) -> frozenset[str]:
    """Promotions prune blocked on an alias-drawn child, recognised narrowly (#7801).

    The promoted survivor declares a child through an alias, prune left the
    survivor's transitive row and that child's row, every field, as they were,
    the child was recorded under another parent (one already under the
    survivor never blocks it), and a fresh install of the pruned project
    records the survivor direct and draws that child under it through the
    alias: no other surviving parent wins the child. Any other promotion
    prune leaves alone is compared like every row.
    """
    candidates = {
        name: [
            child
            for child, spelled in graph.edges[name]
            if spelled == f"../{child}-link"
            and pruned.get(child) is not None
            and pruned.get(child) == pre_prune.get(child)
            and pruned[child].get("resolved_by") != row.get("repo_url")
        ]
        for name in promoted
        if (row := pruned.get(name)) is not None
        and row == pre_prune.get(name)
        and row.get("resolved_by") is not None
    }
    if not any(candidates.values()):
        return frozenset()
    installed, lock = _fresh_install(project, "drawn")
    fresh = _graph_rows_of(yaml.safe_load(lock)) if installed.exit_code == 0 and lock else {}
    return frozenset(
        name
        for name, children in candidates.items()
        if (fresh.get(name) or {"resolved_by": "missing"})["resolved_by"] is None
        and any(
            (fresh.get(child) or {}).get("declaring_parent") == f"./vendor/{name}"
            and (fresh.get(child) or {}).get("local_path") == f"../{child}-link"
            for child in children
        )
    )


def _frozen_refusal(seed: int, project: Path, blocked) -> tuple[str | None, list[str]]:
    """``(failure, remedy args)``: the honest frozen refusal of a blocked promotion.

    ``install --frozen`` must exit 1 naming exactly the blocked packages, leave
    the lock byte-same, and print one remedy, returned to be run as printed.
    """
    lock = (project / "apm.lock.yaml").read_bytes()
    clear_apm_yml_cache()
    frozen = _run(project, "install", "--frozen")
    named = re.findall(r"^\s+- (.+)$", frozen.output, re.MULTILINE)
    expected = [
        f"./vendor/{name} is declared in apm.yml but missing from apm.lock.yaml"
        for name in sorted(blocked)
    ]
    remedies = re.findall(r"Run '(apm [^']+)'", frozen.output)
    if frozen.exit_code != 1 or named != expected or len(remedies) != 1:
        return f"seed {seed}: install --frozen after a blocked promotion: {frozen.output}", []
    if (project / "apm.lock.yaml").read_bytes() != lock:
        return f"seed {seed}: install --frozen rewrote the lock it refused", []
    return None, shlex.split(remedies[0])[1:]


def _fresh_lock_drift(seed: int, project: Path) -> str | None:
    """The converged lock must be byte for byte the one a fresh install writes."""
    installed, lock = _fresh_install(project, "fresh")
    if installed.exit_code != 0 or lock != (project / "apm.lock.yaml").read_bytes():
        return f"seed {seed}: the converged lock is not a fresh install's: {installed.output}"
    return None


def _converges(seed: int, project: Path, exempt: _Exempt, *, rekeyed: bool, tally: dict) -> str:
    """A fresh resolve of the pruned project records the same graph (#5126).

    Every row but the exempt ones is compared; the edited manifest's new
    content hash is install's to record, not prune's. With *rekeyed* only the
    #5435 rows are compared, each failure naming the re-key. *tally* counts
    the rows seen and the rows compared; a graph that compared none is
    "vacuous", never "converged".
    """
    settled = _graph_rows(project)
    tally["lock_before"] = load_yaml(project / "apm.lock.yaml")
    if exempt.unchanged:
        # Prune removed nothing and wrote no lock: the rows are the last
        # install's, not prune's to repair (#5126 repairs after a removal).
        return "unchanged"
    tally["rows"] = tally.get("rows", 0) + len(settled)
    pruned_bytes = (project / "apm.lock.yaml").read_bytes()
    remedy = ["install", "--no-frozen"]
    if exempt.blocked:
        refused, remedy = _frozen_refusal(seed, project, exempt.blocked)
        if refused is not None:
            return refused
        tally["blocked"] = tally.get("blocked", 0) + len(exempt.blocked)
    clear_apm_yml_cache()
    resolved = _run(project, *remedy)
    after = _graph_rows(project)
    tally["lock_bytes"] = (pruned_bytes, (project / "apm.lock.yaml").read_bytes())
    tally["lock_after"] = load_yaml(project / "apm.lock.yaml")
    if resolved.exit_code != 0:
        return f"seed {seed}: install --no-frozen after prune failed: {resolved.output[:500]}"
    kept_by_url = {
        settled[name]["repo_url"]: name for name in exempt.parent_kept if name in settled
    }
    # A row re-parented under a survivor install re-records moves only with it.
    follows_kept = {
        name: kept_by_url[url]
        for name in exempt.parent_lost
        if (url := (settled.get(name) or {}).get("resolved_by")) in kept_by_url
    }
    in_trigger = (
        (set(exempt.rekeyed - exempt.parent_kept) | set(exempt.parent_lost & exempt.rekeyed))
        - set(follows_kept)
        - exempt.blocked
    )
    if rekeyed:
        tally["compared"] = tally.get("compared", 0) + len(in_trigger)
        return _rekey_verdict(seed, settled, after, in_trigger)
    skipped = exempt.rows | exempt.beneath | _recorded_under(settled, exempt) | exempt.blocked
    names = (set(settled) | set(after)) - skipped
    tally["compared"] = tally.get("compared", 0) + len(names)
    kept_rows = _Exempt(exempt.parent_kept, frozenset(), frozenset())
    under_kept = _recorded_under(settled, kept_rows)
    masked = {name: _IDENTITY_FIELDS for name in under_kept - exempt.parent_lost}
    # A row whose own parent prune removed is re-parented under a survivor install
    # re-records: only that parent's spelling of it (declaring_parent) and its
    # name for that parent (resolved_by, now the parent's re-recorded repo_url) move.
    masked.update({name: ("declaring_parent", "resolved_by") for name in follows_kept})
    drift = _drift(settled, after, names, masked) + _follower_drift(settled, after, follows_kept)
    if drift:
        return f"seed {seed}: install --no-frozen after prune changed {drift}"
    if exempt.blocked and (fresh := _fresh_lock_drift(seed, project)):
        return fresh
    return "converged" if names else "vacuous"


def _check_seed(
    seed: int,
    root: Path,
    *,
    rekeyed: bool = False,
    tally: dict | None = None,
    until_prune: bool = False,
) -> tuple[str | None, bool | None]:
    """``(verdict, dropped root removed)``.

    The verdict is "converged" when prune kept every declared package and a
    fresh resolve records the same graph for every row the oracle does not
    exempt (with *rekeyed*: for the #5435 rows only) and compared at least one,
    "vacuous" when it compared none, "unchanged" when prune left the lock
    as it was, "skipped" when install refused the graph, else the failure
    with its seed first. *tally* accumulates the rows seen and compared.
    With *until_prune* it returns "pruned" once *tally* holds the prune lock.
    The second value is None when a fail-closed rule is meant to keep the
    dropped root (the planted chain, a promoted survivor, or a root another
    survivor declares), else whether prune removed it.
    """
    graph = _generate(seed)
    rng = random.Random(seed ^ 0x5EED)  # noqa: S311 -- reproducible test graphs
    project = root / "proj"
    vendor = project / "vendor"
    for name in graph.names:
        _write_package(vendor, graph, name)
    for name in sorted(graph.aliased):
        (vendor / f"{name}-link").symlink_to(name, target_is_directory=True)
    (project / ".claude").mkdir()
    _write_project(project, graph)
    installed = _run(project, "install")
    if installed.exit_code != 0:
        return "skipped", None  # install's own limits on this graph are not prune's promise
    dropped = graph.motif[0] if graph.motif else rng.choice(graph.roots)
    graph.roots.remove(dropped)
    _write_project(project, graph)
    # One manifest loses an edge: the planted top its chain edge, else any.
    edited_manifest = None
    if graph.motif:
        top, child = graph.motif
        graph.edges[top] = [edge for edge in graph.edges[top] if edge[0] != child]
        _write_package(vendor, graph, top)
        edited_manifest = top
    elif edited := [name for name in graph.names if graph.edges[name]]:
        parent = rng.choice(edited)
        graph.edges[parent].pop(rng.randrange(len(graph.edges[parent])))
        _write_package(vendor, graph, parent)
        edited_manifest = parent
    # Sometimes apm.yml now declares a transitive survivor directly.
    promotable = sorted(_needed(graph) - set(graph.roots))
    promoted = rng.choice(promotable) if promotable and rng.random() < 0.3 else None
    if promoted:
        graph.roots.append(promoted)
        _write_project(project, graph)
    clear_apm_yml_cache()

    lock_before = (project / "apm.lock.yaml").read_bytes()
    pre_prune = _graph_rows(project)
    pruned = _run(project, "prune")

    output = " ".join(pruned.output.split())
    if tally is not None:
        tally["prune_output"], tally["prune_exit"] = output, pruned.exit_code
        tally["prune_lock"] = (lock_before, (project / "apm.lock.yaml").read_bytes())
        if until_prune:
            return "pruned", None
    rows = _rows(project)
    named = frozenset(row.get("name") for row in rows if f"Retained {row['repo_url']}:" in output)
    needed = _needed(graph, named)
    removed = (
        None
        if graph.motif or promoted or dropped in _needed(graph)
        else not any(row.get("name") == dropped for row in rows)
    )
    verdict = _kept_declared(seed, project, rows, needed, pruned.exit_code, output)
    if verdict is not None:
        return verdict, removed
    # A fail-closed keep is named; a hand-dropped root another package still
    # declares stays direct until install records it (#3668). A promoted or
    # alias-spelled survivor is re-keyed by prune as install does (#5435). Every
    # other row is compared on every field.
    rows = frozenset(named | ({dropped} if dropped in needed else set()))
    rekeyed_rows = frozenset(({promoted} if promoted else set()) | (graph.aliased & needed))
    beneath = set().union(*(_descendants(graph, name) for name in rows))
    kept_urls = {row["repo_url"] for row in _rows(project)}
    # A promoted survivor is prune's to re-key even when its parent stays (#6435).
    parent_kept = frozenset(
        name
        for name in rekeyed_rows - {promoted}
        if (pre_prune.get(name) or {}).get("resolved_by") in kept_urls
    )
    parent_lost = frozenset(
        name
        for name, row in pre_prune.items()
        if row.get("resolved_by") is not None and row["resolved_by"] not in kept_urls
    )
    promoted_rows = frozenset({promoted} if promoted else ())
    exempt = _Exempt(
        rows=rows,
        rekeyed=rekeyed_rows,
        parent_kept=parent_kept,
        parent_lost=parent_lost,
        promoted=promoted_rows,
        blocked=_blocked_promotions(
            graph,
            promoted_rows,
            {row.get("name"): row for row in yaml.safe_load(lock_before)["dependencies"]},
            {row.get("name"): row for row in _rows(project)},
            project,
        ),
        beneath=frozenset(beneath - rows),
        unchanged=lock_before == (project / "apm.lock.yaml").read_bytes(),
    )
    tally = {} if tally is None else tally
    tally["edited"], tally["exempt"] = edited_manifest, exempt
    # Every local row prune writes sits one below its declaring parent (#6421).
    if depth_breaks := _depth_breaks(_rows(project)):
        return f"seed {seed}: prune recorded {depth_breaks}", removed
    return _converges(seed, project, exempt, rekeyed=rekeyed, tally=tally), removed


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("chunk", range(_CHUNKS))
def test_prune_never_deletes_a_declared_package_on_generated_graphs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    """One chunk of the fixed seeds; the last chunk adds one random seed, printed."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    # The last chunk also takes the pinned seeds past the even chunks.
    end = (chunk + 1) * _CHUNK if chunk < _CHUNKS - 1 else None
    seeds = list(_FIXED_SEEDS[chunk * _CHUNK : end])
    if chunk == _CHUNKS - 1:
        run_seed = random.SystemRandom().randrange(1_000_000, 2**31)
        print(f"generated-graph run seed: {run_seed}")
        seeds.append(run_seed)
    failures = []
    skipped = removed = eligible = converged = 0
    tally: dict = {}
    for seed in seeds:
        root = tmp_path / f"s{seed}"
        root.mkdir()
        verdict, dropped_removed = _check_seed(seed, root, tally=tally)
        if verdict == "skipped":
            skipped += 1
            continue
        if dropped_removed is not None:
            eligible += 1
            removed += dropped_removed
        if verdict == "converged":
            converged += 1
        elif verdict not in (None, "unchanged", "vacuous"):
            failures.append(verdict[:1500])
    monkeypatch.chdir(tmp_path)
    print(
        f"seeds: {len(seeds)}, install refused: {skipped}, "
        f"root removed: {removed}/{eligible}, converged: {converged}, "
        f"rows compared: {tally.get('compared', 0)}/{tally.get('rows', 0)}"
    )

    assert not failures, f"{len(failures)} failing seed(s):\n" + "\n".join(failures)
    # Most graphs must reach prune, or the cell proves nothing.
    assert skipped <= len(seeds) // 4, skipped
    # Keeping and naming everything would satisfy the oracle: where no
    # fail-closed rule keeps it, prune must remove the dropped root in at
    # least half of those graphs, and those graphs are not a token few.
    assert eligible >= len(seeds) // 5, eligible
    assert removed * 2 >= eligible, (removed, eligible)
    # The convergence oracle must hold on most graphs, each comparing at least
    # one row, and must compare a real share of all rows, not a token few.
    assert converged * 2 >= len(seeds), converged
    assert tally.get("compared", 0) * 5 >= tally.get("rows", 0) * 2, tally


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_converges_on_graphs_install_rekeys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Promoted and alias-spelled survivors (#5435): a fresh resolve keeps prune's record.

    Any other failure is reported without the signature, so it fails the cell.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    rekeyed, other = [], []
    tally: dict = {}
    for seed in _FIXED_SEEDS[:_CHUNK]:
        root = tmp_path / f"s{seed}"
        root.mkdir()
        verdict, _ = _check_seed(seed, root, rekeyed=True, tally=tally)
        if verdict in (None, "converged", "skipped", "unchanged", "vacuous"):
            continue
        (rekeyed if "install re-keyed" in verdict else other).append(verdict[:500])
    monkeypatch.chdir(tmp_path)

    assert not other, "\n".join(other)
    assert not rekeyed, "\n".join(rekeyed)
    # The cell compares real re-keys: survivors whose recorded parent prune removed.
    assert tally.get("compared", 0) > 0, tally


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("seed", [13, 73, 99])
def test_prune_fails_closed_where_tied_parents_would_respell_a_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Fixed seeds where prune removes a re-keyed survivor's old parent (#5435 v4).

    The survivor's child is declared by several equally-near parents, one of
    which spells it through a link, so install would re-spell the child too.
    Prune cannot prove that re-key (#4989's ambiguity rule), so it blocks the
    survivor's re-key and fails closed: it keeps the removed parent, names it
    with the survivor's own reason (its link spelling), and writes no lock bytes.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    tally: dict = {}

    verdict, _ = _check_seed(seed, tmp_path, tally=tally)

    monkeypatch.chdir(tmp_path)
    output = tally["prune_output"]
    before, after = tally["prune_lock"]
    assert verdict == "unchanged", verdict
    assert before == after
    assert tally["prune_exit"] == 0, output
    assert "Retained _local/p0:" in output, output
    assert (
        "_local/p2 still resolves through it, and the package that still needs "
        "_local/p2 declares it as _local/p2-link"
    ) in output, output


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize(
    ("seed", "removed"),
    [
        pytest.param(58, set(), id="58-blocked-chain-keeps-p0"),
        pytest.param(133, {"_local/p3"}, id="133-tie-keeps-p0"),
    ],
)
def test_prune_never_rekeys_a_survivor_whose_recorded_parent_it_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, removed: set[str]
) -> None:
    """Prune re-keys a survivor only when it removes the parent the row records (#5435 v4).

    In both seeds the dropped root p0 stays, named, for another child: in 58
    p3's re-key is blocked, in 133 p4 has tied parents. p0's other alias
    children (p5, p6-link) are re-key candidates, but their recorded parent
    stays, so every surviving row keeps its bytes and no new identity appears.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    tally: dict = {}

    _check_seed(seed, tmp_path, tally=tally)

    monkeypatch.chdir(tmp_path)
    output = tally["prune_output"]
    lock_path = tmp_path / "lock.yaml"
    rows = []
    for raw in tally["prune_lock"]:
        lock_path.write_bytes(raw)
        rows.append({row["repo_url"]: row for row in load_yaml(lock_path)["dependencies"]})
    before, after = rows
    assert tally["prune_exit"] == 0, output
    assert "Retained _local/p0:" in output, output
    assert set(before) - set(after) == removed, output
    assert set(after) <= set(before), sorted(set(after) - set(before))
    assert {key: before[key] for key in after} == after


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_then_install_keeps_the_diamond_parent_of_seed_398718870(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5386: p4 is declared by p2 and p3 at one depth; the dropped root p0 met p2 first.

    After prune, install met p3 first (p1 declares it first) and recorded p3 as
    p4's declaring_parent while resolved_by stayed p2.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    tally: dict = {}
    verdict, _ = _check_seed(398718870, tmp_path, tally=tally)
    monkeypatch.chdir(tmp_path)

    assert verdict == "converged", verdict
    # The whole lockfile, not only the graph fields: only the content hash of the
    # package whose manifest the scenario edited may change on the final install.
    before, after = tally["lock_before"], tally["lock_after"]
    for lock in (before, after):
        for row in lock["dependencies"]:
            if row.get("name") == tally["edited"]:
                row.pop("content_hash", None)
    assert after == before


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_records_depth_under_the_promoted_parent_of_seed_262487527(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6421: apm.yml promotes p2, whose recorded parent p0 prune removes.

    Prune re-keys p2 direct and re-records p5 under it (resolved_by _local/p2,
    declaring_parent ./vendor/p2), so p5 sits at depth 2, not the depth 3 it
    had under p2's old transitive record; install then records the same graph.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    tally: dict = {}
    verdict, _ = _check_seed(262487527, tmp_path, tally=tally)
    monkeypatch.chdir(tmp_path)

    pruned = _graph_rows_of(yaml.safe_load(tally["prune_lock"][1]))
    assert pruned["p2"]["resolved_by"] is None, pruned["p2"]
    assert (pruned["p5"]["resolved_by"], pruned["p5"]["depth"]) == ("_local/p2", 2), pruned["p5"]
    assert verdict == "converged", verdict
    # A reinstall after prune leaves the lockfile byte-identical.
    assert tally["lock_bytes"][1] == tally["lock_bytes"][0]


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_records_the_nearest_parent_install_records_for_seed_946094771(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6875: p2 and p3 both survive and declare p6, recorded under p2.

    Prune drops p0, p3's recorded parent, and apm.yml promotes p3 to depth 1, so p3
    becomes p6's nearest parent. Prune draws p6 under it at depth 2, as install
    --no-frozen records it, though p6's recorded parent p2 survives. One graph, one
    recorded parent.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    tally: dict = {}
    verdict, _ = _check_seed(946094771, tmp_path, tally=tally)
    monkeypatch.chdir(tmp_path)

    pruned = _graph_rows_of(yaml.safe_load(tally["prune_lock"][1]))
    assert (pruned["p6"]["resolved_by"], pruned["p6"]["depth"]) == ("_local/p3", 2), pruned["p6"]
    assert verdict == "converged", verdict
    # A reinstall after prune leaves the lockfile byte-identical.
    assert tally["lock_bytes"][1] == tally["lock_bytes"][0]


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize(("seed", "gone"), [(7, {"p1"}), (37, {"p0"})])
def test_prune_promotes_a_declared_survivor_whose_recorded_parent_it_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, gone: set[str]
) -> None:
    """#6435: apm.yml declares a transitive survivor directly and prune keeps its
    recorded parent. Prune records it direct itself, as the next install would,
    so ``install --no-frozen`` after prune leaves apm.lock.yaml byte-identical.
    Negative control: the package apm.yml no longer needs is still pruned."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    tally: dict = {}
    verdict, _ = _check_seed(seed, tmp_path, tally=tally)
    monkeypatch.chdir(tmp_path)

    (survivor,) = tally["exempt"].promoted
    locked, pruned = (_graph_rows_of(yaml.safe_load(lock)) for lock in tally["prune_lock"])
    assert set(locked) - set(pruned) == gone, sorted(set(locked) - set(pruned))
    assert not any((tmp_path / "proj" / "apm_modules" / "_local" / name).exists() for name in gone)
    row = pruned[survivor]
    assert (row["resolved_by"], row["declaring_parent"], row["depth"] or 1) == (None, None, 1), row
    assert verdict == "converged", verdict
    # The whole lockfile but the edited manifest's new content hash (install's to record).
    before, after = tally["lock_before"], tally["lock_after"]
    for lock in (before, after):
        for entry in lock["dependencies"]:
            if entry.get("name") == tally["edited"]:
                entry.pop("content_hash", None)
    assert after == before


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_row_prune_redraws_under_a_kept_alias_follows_it_when_install_re_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seed 1423614487: prune drops p1, which spelled p2 as ../p2-link; p2's
    recorded parent p0 stays, so p2 keeps its alias row (#5435 v4, parent_kept).
    Prune redraws p3, whose parent p1 went, under that row. The pruned lock is
    stable: install --frozen and audit --ci change nothing. The first
    install --no-frozen re-records p2 and p3's resolved_by follows it; a second
    one is byte-identical. Negative control: every other row keeps its bytes."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    frozen_root, converged_root = tmp_path / "frozen", tmp_path / "converged"
    frozen_root.mkdir()
    converged_root.mkdir()

    frozen_tally: dict = {}
    _check_seed(1423614487, frozen_root, tally=frozen_tally, until_prune=True)
    project = frozen_root / "proj"
    pruned_bytes = (project / "apm.lock.yaml").read_bytes()
    frozen = _run(project, "install", "--frozen")
    audited = _run(project, "audit", "--ci")
    frozen_after = (project / "apm.lock.yaml").read_bytes()

    tally: dict = {}
    verdict, _ = _check_seed(1423614487, converged_root, tally=tally)
    project = converged_root / "proj"
    first = (project / "apm.lock.yaml").read_bytes()
    clear_apm_yml_cache()
    again = _run(project, "install", "--no-frozen")
    second = (project / "apm.lock.yaml").read_bytes()
    monkeypatch.chdir(tmp_path)

    assert frozen.exit_code == 0, frozen.output
    assert frozen_after == pruned_bytes
    assert audited.exit_code == 0, audited.output
    pruned, after = (_graph_rows_of(tally[key]) for key in ("lock_before", "lock_after"))
    assert pruned["p2"]["repo_url"] == "_local/p2-link", pruned["p2"]
    assert pruned["p3"]["resolved_by"] == pruned["p2"]["repo_url"], pruned["p3"]
    assert after["p2"]["repo_url"] == "_local/p2", after["p2"]
    assert after["p3"]["resolved_by"] == after["p2"]["repo_url"], after["p3"]
    # Negative control: every field of every row keeps its value, but the identity
    # fields install re-records for p2 and p3's name for p2 (asserted above).
    moved = {"p2": {"repo_url", "local_path", "declaring_parent"}, "p3": {"resolved_by"}}
    before_rows, after_rows = (
        {
            name: {k: v for k, v in row.items() if k not in moved.get(name, ())}
            for name, row in _full_rows(tally[key], tally["edited"]).items()
        }
        for key in ("lock_before", "lock_after")
    )
    assert after_rows == before_rows
    assert verdict == "converged", verdict
    assert again.exit_code == 0, again.output
    assert second == first


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_prune_rewrites_a_removed_declaring_parent_as_install_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7048 (req-mf-016 (h), writer): seed 1423614487 prunes p1, the first package that
    declared p2. The pruned lock names p2's surviving declarer, ./vendor/p0 (what install
    records), so every declaring_parent names a row of the lock and each local anchor
    stays recomputable; install --frozen then passes and leaves the lock unchanged."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    _check_seed(1423614487, tmp_path, tally={}, until_prune=True)
    project = tmp_path / "proj"
    pruned = (project / "apm.lock.yaml").read_bytes()
    rows = {row["name"]: row for row in _rows(project)}

    frozen = _run(project, "install", "--frozen")
    monkeypatch.chdir(tmp_path)

    keys = {row.get("local_path") for row in rows.values()} | {
        f"local:{row['anchored_local_path']}"
        for row in rows.values()
        if row.get("anchored_local_path")
    }
    dangling = {
        name: row["declaring_parent"]
        for name, row in rows.items()
        if row.get("declaring_parent") and row["declaring_parent"] not in keys
    }
    assert dangling == {}, dangling
    assert rows["p2"]["declaring_parent"] == "./vendor/p0", rows["p2"]
    # req-mf-016 (h): the recorded parent's directory plus local_path is the anchor.
    root = project.resolve()
    dirs = {
        f"local:{row['anchored_local_path']}"
        if row.get("anchored_local_path")
        else row["local_path"]: root / (row.get("anchored_local_path") or row["local_path"])
        for row in rows.values()
    }
    recomputed = {
        name: (
            (dirs[row["declaring_parent"]] if row.get("declaring_parent") else root)
            / row["local_path"]
        ).resolve()
        for name, row in rows.items()
        if row.get("anchored_local_path")
    }
    assert recomputed == {
        name: (root / row["anchored_local_path"]).resolve()
        for name, row in rows.items()
        if row.get("anchored_local_path")
    }
    assert frozen.exit_code == 0, frozen.output
    assert (project / "apm.lock.yaml").read_bytes() == pruned
    # A fresh resolve re-spells only the alias identity prune keeps on purpose (the
    # #5386 blocker: re-keying would move the copy); every other byte is unchanged.
    resolved = _run(project, "install", "--no-frozen")
    monkeypatch.chdir(tmp_path)
    assert resolved.exit_code == 0, resolved.output
    after = (project / "apm.lock.yaml").read_bytes()
    fresh = {row["name"]: row for row in _rows(project)}
    changed = {
        (name, field)
        for name in rows.keys() | fresh.keys()
        for field in (rows.get(name) or {}).keys() | (fresh.get(name) or {}).keys()
        if (rows.get(name) or {}).get(field) != (fresh.get(name) or {}).get(field)
    }
    assert changed == {("p2", "repo_url"), ("p2", "local_path"), ("p3", "resolved_by")}
    respelled = pruned
    for line, fresh_line in (
        (b"- repo_url: _local/p2-link\n", b"- repo_url: _local/p2\n"),
        (b"  local_path: ../p2-link\n", b"  local_path: ../p2\n"),
        (b"  resolved_by: _local/p2-link\n", b"  resolved_by: _local/p2\n"),
    ):
        assert respelled.count(line) == 1, line
        respelled = respelled.replace(line, fresh_line)
    assert after == respelled


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize(
    ("roots", "q_spelling"),
    [(["k", "p", "q"], "../c"), (["k", "q", "p"], "../../vendor/c")],
    ids=["p-walked-first", "q-walked-first-respelled"],
)
def test_prune_draws_a_tied_child_by_the_promoted_survivors_new_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, roots: list[str], q_spelling: str
) -> None:
    """#6435: q and the promoted p both declare c at depth 1. Under p's old key
    (``local:vendor/p``) q ranks first; under the key apm.yml gives it
    (``./vendor/p``) p does, so install records c under p, and prune must too,
    also when q is walked first and spells c through another path to it."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    project = tmp_path / "proj"
    (project / ".claude").mkdir(parents=True)
    graph = _Graph(
        names=["c", "d", "k", "p", "q"],
        edges={
            "c": [],
            "d": [],
            "k": [("p", "../p")],
            "p": [("c", "../c")],
            "q": [("c", q_spelling)],
        },
        roots=["d", "k", "q"],
    )
    for name in graph.names:
        _write_package(project / "vendor", graph, name)
    _write_project(project, graph)
    installed = _run(project, "install")
    assert installed.exit_code == 0, installed.output
    assert _graph_rows(project)["c"]["resolved_by"] == "_local/q"
    graph.roots = roots  # drop d, declare p directly
    _write_project(project, graph)

    pruned = _run(project, "prune")
    lock = (project / "apm.lock.yaml").read_bytes()
    rows = _graph_rows(project)
    clear_apm_yml_cache()
    resolved = _run(project, "install", "--no-frozen")
    monkeypatch.chdir(tmp_path)

    assert pruned.exit_code == 0, pruned.output
    assert "d" not in rows  # negative control: the undeclared root still goes
    assert rows["p"]["resolved_by"] is None, rows["p"]
    assert (rows["c"]["resolved_by"], rows["c"]["declaring_parent"]) == (
        "_local/p",
        "./vendor/p",
    ), rows["c"]
    assert resolved.exit_code == 0, resolved.output
    assert (project / "apm.lock.yaml").read_bytes() == lock


_DEPTH_PASS = "apm_cli.commands.prune._depths_from_recorded_parents"
# Fixed seeds whose prune main wrote with a depth inconsistent with its parent (#6421).
# 0, 22, 93, 161 and 180 were promoted survivors' rows: prune promotes those now (#6435).
_MAIN_WRONG_SEEDS = (175,)


def _row_blocks(lock_bytes: bytes) -> tuple[list[bytes], dict[str, list[bytes]]]:
    """``(lines outside the dependency rows, each row's lines by name)``.

    Rows are ordered by depth, so they are compared by name, not position.
    """
    blocks: dict[str, list[bytes]] = {}
    outside: list[bytes] = []
    current: list[bytes] | None = None
    in_deps = False
    for line in lock_bytes.splitlines():
        if not line.startswith((b" ", b"-")):
            in_deps, current = line.startswith(b"dependencies:"), None
            outside.append(line)
            continue
        if in_deps and line.startswith(b"- "):
            current = []
            blocks[f"#{len(blocks)}"] = current
        if in_deps and current is not None:
            current.append(line)
        else:
            outside.append(line)
    named = {}
    for lines in blocks.values():
        name = next(
            (
                ln.split(b":", 1)[1].strip().decode()
                for ln in lines
                if ln.strip().startswith(b"name:")
            ),
            None,
        )
        named[name] = lines
    return outside, named


def _depth_only_diff(seed: int, main_lock: bytes, fixed_lock: bytes) -> str | None:
    """Why *fixed_lock* differs from *main_lock* beyond a corrected depth, or None (#6421).

    Outside the dependency rows the bytes match; each row's lines match except
    its ``depth`` value, which may move only on a row main wrote inconsistently
    with its declaring parent or on a row recorded beneath one. Rows are ordered
    by depth, so a corrected row may also change position.
    """
    (main_outside, main_rows), (fixed_outside, fixed_rows) = (
        _row_blocks(main_lock),
        _row_blocks(fixed_lock),
    )
    if main_outside != fixed_outside:
        return f"seed {seed}: prune changed lock lines outside the dependency rows"
    if set(main_rows) != set(fixed_rows):
        return f"seed {seed}: prune wrote rows {sorted(fixed_rows)}, main {sorted(main_rows)}"
    moved = set()
    for name, lines in main_rows.items():
        other = fixed_rows[name]
        if len(lines) != len(other):
            return f"seed {seed}: prune changed the lines of {name}"
        changed = [(x, y) for x, y in zip(lines, other, strict=True) if x != y]
        if any(
            not (x.strip().startswith(b"depth:") and y.strip().startswith(b"depth:"))
            for x, y in changed
        ):
            return f"seed {seed}: prune changed more than {name}'s depth: {changed[:2]}"
        if changed:
            moved.add(name)
    main_dicts = _rows_of(main_lock)
    wrong = {line.split(" at depth", 1)[0] for line in _depth_breaks(main_dicts)}
    by_key = {_row_key(row): row.get("name") for row in main_dicts}
    beneath = set(wrong)
    grew = True
    while grew:
        grew = False
        for row in main_dicts:
            if (
                row.get("name") not in beneath
                and by_key.get(row.get("declaring_parent")) in beneath
            ):
                beneath.add(row.get("name"))
                grew = True
    if not wrong <= moved or not moved <= beneath:
        return f"seed {seed}: prune moved the depth of {sorted(moved)}; main was wrong on {sorted(wrong)}"
    return None


def _rows_of(lock_bytes: bytes) -> list[dict]:
    return list((yaml.safe_load(lock_bytes) or {}).get("dependencies") or [])


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("chunk", range(200 // _CHUNK))
def test_prune_changes_only_the_depth_main_wrote_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    """#6421: on the 200 fixed seeds, prune's lock differs from main's only in wrong depths.

    Main's prune is this prune without the depth pass, so a row main already
    wrote consistently comes out byte-identical. Valid only while the sole
    ``src`` difference from main is ``_depths_from_recorded_parents`` and its call.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    failures, compared, corrected = [], 0, set()
    for seed in range(chunk * _CHUNK, (chunk + 1) * _CHUNK):
        locks = []
        for label, depth_pass in (("main", False), ("fixed", True)):
            root = tmp_path / f"{label}-{seed}"
            root.mkdir()
            tally: dict = {}
            with monkeypatch.context() as patched:
                if not depth_pass:
                    patched.setattr(_DEPTH_PASS, lambda lockfile: None)
                # Only the prune lock is compared: no convergence re-install.
                verdict, _ = _check_seed(seed, root, tally=tally, until_prune=True)
            locks.append(None if verdict == "skipped" else tally["prune_lock"][1])
        monkeypatch.chdir(tmp_path)
        if None in locks:
            continue
        compared += 1
        if broken := _depth_only_diff(seed, *locks):
            failures.append(broken)
        elif locks[0] != locks[1]:
            corrected.add(seed)

    assert not failures, "\n".join(failures)
    assert compared * 4 >= _CHUNK * 3, compared
    # Non-vacuous: the seeds main got wrong reached prune and had a depth corrected.
    expected = {seed for seed in _MAIN_WRONG_SEEDS if seed // _CHUNK == chunk}
    assert expected <= corrected, (sorted(expected), sorted(corrected))


def _diamond(project: Path, order: tuple[str, str]) -> None:
    """Root declares a; a declares both *order* parents; each declares d."""
    vendor = project / "vendor"
    graph = _Graph(
        names=["a", "b", "c", "d"],
        edges={"a": [(name, f"../{name}") for name in order], "b": [], "c": [], "d": []},
        roots=["a"],
    )
    graph.edges["b"] = [("d", "../d")]
    graph.edges["c"] = [("d", "../../vendor/d")]
    for name in graph.names:
        _write_package(vendor, graph, name)
    _write_project(project, graph)


@pytest.mark.parametrize("order", [("b", "c"), ("c", "b")], ids=["b-first", "c-first"])
def test_a_diamond_records_one_parent_whatever_the_manifest_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str]
) -> None:
    """#5386: d is declared by b and c at one depth: its row names b for both fields.

    resolved_by, declaring_parent and local_path come from one edge, the
    nearest declaring parent with the lowest key, so no lock row depends on
    which parent a's manifest lists first, and a re-install keeps every row.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    project = tmp_path / "proj"
    (project / ".claude").mkdir(parents=True)
    _diamond(project, order)

    installed = _run(project, "install")
    first = _rows(project)
    _diamond(project, tuple(reversed(order)))
    clear_apm_yml_cache()
    reinstalled = _run(project, "install", "--no-frozen")
    second = _rows(project)
    monkeypatch.chdir(tmp_path)
    # a's manifest was rewritten: its content hash is the one row field to change.
    for rows in (first, second):
        next(row for row in rows if row.get("name") == "a").pop("content_hash")

    assert installed.exit_code == 0, installed.output
    assert reinstalled.exit_code == 0, reinstalled.output
    d = _graph_rows(project)["d"]
    assert (d["resolved_by"], d["declaring_parent"], d["local_path"]) == (
        "_local/b",
        "local:vendor/b",
        "../d",
    ), d
    assert second == first


@pytest.mark.parametrize("alias", [None, "d-copy"], ids=["plain", "alias-on-c"])
def test_prune_reparents_a_three_parent_survivor_as_install_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias: str | None
) -> None:
    """#5386: a, c and b each declare d; dropping a leaves c (met first) and b (lowest key).

    Plain: prune re-parents d under the parent install records, so install
    leaves the lockfile unchanged. alias-on-c: c's edge carries an alias the
    locked row does not, so the next install would record c's alias; prune
    keeps a's chain fail-closed and names it, writing no lock change.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    project = tmp_path / "proj"
    (project / ".claude").mkdir(parents=True)
    c_edge = "../d" if alias is None else {"path": "../d", "alias": alias}
    graph = _Graph(
        names=["a", "c", "b", "d"],
        edges={"a": [("d", "../d")], "c": [("d", c_edge)], "b": [("d", "../d")], "d": []},
        roots=["a", "c", "b"],
    )
    for name in graph.names:
        _write_package(project / "vendor", graph, name)
    _write_project(project, graph)
    installed = _run(project, "install")
    before = (project / "apm.lock.yaml").read_bytes()
    graph.roots.remove("a")
    _write_project(project, graph)

    pruned = _run(project, "prune")
    lock = (project / "apm.lock.yaml").read_bytes()
    output = " ".join(pruned.output.split())
    if alias is not None:
        monkeypatch.chdir(tmp_path)
        assert installed.exit_code == 0, installed.output
        assert pruned.exit_code == 0, pruned.output
        assert "Retained _local/a:" in output, output
        assert lock == before
        return
    clear_apm_yml_cache()
    reinstalled = _run(project, "install", "--no-frozen")
    monkeypatch.chdir(tmp_path)

    assert installed.exit_code == 0, installed.output
    assert pruned.exit_code == 0, pruned.output
    assert reinstalled.exit_code == 0, reinstalled.output
    d = _graph_rows(project)["d"]
    assert d["resolved_by"] == "_local/b", d
    assert d["declaring_parent"] == "./vendor/b", d
    assert (project / "apm.lock.yaml").read_bytes() == lock


def _row(lock: dict, name: str) -> dict:
    return next(row for row in lock["dependencies"] if row.get("name") == name)


def _misdraw_after_prune(before: dict, after: dict) -> None:
    """Prune silently draws p4 under the blocked p3, one below it, and names nothing."""
    _row(after, "p4").update(resolved_by="_local/p3", declaring_parent="./vendor/p3", depth=3)


def _respell_after_prune(before: dict, after: dict) -> None:
    """Prune silently respells p4 through the alias install would use under p3."""
    _row(after, "p4").update(local_path="../p4-link")


def _keep_rows(*names: str):
    """Prune silently leaves *names* as the lock recorded them before it ran."""

    def mutate(before: dict, after: dict) -> None:
        after["dependencies"] = [
            _row(before, row["name"]) if row.get("name") in names else row
            for row in after["dependencies"]
        ]

    return mutate


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize(
    ("seed", "mutate"),
    [
        pytest.param(651496803, None, id="blocked-promotion-refuses-frozen-and-converges"),
        pytest.param(
            651496803, _misdraw_after_prune, id="control-silent-misdraw-of-the-alias-child"
        ),
        pytest.param(
            651496803, _respell_after_prune, id="control-silent-respell-of-the-alias-child"
        ),
        # Seed 654: p3 declares p5 through ../p5-link, but p1 wins p5 on a fresh install.
        pytest.param(654, _keep_rows("p3"), id="control-another-parent-wins-the-alias-child"),
        # Seed 93: p6 is already recorded under p3, so prune promotes p3 and redraws p6.
        pytest.param(93, _keep_rows("p3", "p6"), id="control-the-alias-child-is-already-owned"),
    ],
)
def test_prune_fails_closed_where_a_promotion_draws_a_child_through_an_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, mutate
) -> None:
    """Seed 651496803 (#7801): apm.yml promotes p3, whose child p4 install draws
    under it through ../p4-link. Prune blocks that promotion fail-closed and
    leaves both rows as they were; ``install --frozen`` then refuses, naming
    exactly ./vendor/p3, with the lock byte-same, and its printed remedy writes
    the lock a fresh install writes. A prune that silently rewrote p4's row
    instead, or left a promoted row transitive where another surviving parent
    wins its alias child or that child was already recorded under it, is not a
    blocked promotion, and the oracle fails it.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    module = sys.modules[__name__]
    real_run = module._run

    def run(project: Path, *args: str):
        before = load_yaml(project / "apm.lock.yaml") if args == ("prune",) else None
        result = real_run(project, *args)
        if mutate is not None and before is not None:
            after = load_yaml(project / "apm.lock.yaml")
            mutate(before, after)
            dump_yaml(after, project / "apm.lock.yaml")
        return result

    monkeypatch.setattr(module, "_run", run)
    tally: dict = {}

    verdict, _ = _check_seed(seed, tmp_path, tally=tally)

    monkeypatch.chdir(tmp_path)
    if mutate is not None:
        assert verdict.startswith(f"seed {seed}: "), verdict
        assert tally["exempt"].blocked == frozenset(), tally["exempt"]
        return
    assert verdict == "converged", verdict
    assert tally["exempt"].blocked == {"p3"}, tally["exempt"]
    assert tally["blocked"] == 1, tally
    assert tally["prune_exit"] == 0, tally["prune_output"]
    p3 = _graph_rows_of(tally["lock_after"])["p3"]
    assert p3["resolved_by"] is None, p3
    assert p3["local_path"] == "./vendor/p3", p3


_BLOCKED_PROMOTION_LINE = re.compile(
    r"\[!\] Left (\S+) recorded under its parent in apm\.lock\.yaml: [^\[]* Run '(apm [^']+)'"
)


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize(
    ("seed", "blocked"),
    [
        pytest.param(651496803, "p3", id="651496803-alias-drawn-child"),
        pytest.param(1124, "p2", id="1124-alias-drawn-child"),
        # Prune keeps p2's dropped parent p0 as well, named in its own Retained line.
        pytest.param(1228, "p2", id="1228-recorded-parent-kept-too"),
        # p4's child p5 has tied parents install would rank by p4's new key.
        pytest.param(1279, "p4", id="1279-child-cannot-follow"),
        pytest.param(654, None, id="control-654-promotion-stands"),
        pytest.param(93, None, id="control-93-promotion-stands"),
        # A blocked alias re-key: apm.yml does not declare p2, so its Retained line is all.
        pytest.param(13, None, id="control-13-blocked-alias-rekey"),
    ],
)
def test_prune_names_a_blocked_promotion_once_with_the_step_that_converges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, blocked: str | None
) -> None:
    """A promotion prune blocks is named at prune time, with the step that records it (#7809).

    ``apm prune`` and ``apm prune --dry-run`` both exit 0 and print exactly one
    line naming the package apm.yml now declares and ``apm install --no-frozen``;
    the dry run leaves the lock byte-same. ``install --frozen`` refuses the
    pruned project until that step is run as printed, then passes. A prune that
    blocks no promotion prints no such line.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    module = sys.modules[__name__]
    real_run = module._run
    runs: list[tuple[int, str]] = []

    def run(project: Path, *args: str):
        if args == ("prune",):
            lock = (project / "apm.lock.yaml").read_bytes()
            preview = real_run(project, "prune", "--dry-run")
            runs.append((preview.exit_code, " ".join(preview.output.split())))
            assert (project / "apm.lock.yaml").read_bytes() == lock, preview.output
            clear_apm_yml_cache()
        return real_run(project, *args)

    monkeypatch.setattr(module, "_run", run)
    tally: dict = {}

    _check_seed(seed, tmp_path, tally=tally, until_prune=True)

    project = tmp_path / "proj"
    runs.append((tally["prune_exit"], tally["prune_output"]))
    expected = [(f"./vendor/{blocked}", "apm install --no-frozen")] if blocked else []
    assert len(runs) == 2, runs
    for exit_code, output in runs:
        assert exit_code == 0, output
        assert _BLOCKED_PROMOTION_LINE.findall(output) == expected, output
        assert output.count("--no-frozen") == len(expected), output
        assert output.isascii(), output
    if blocked:
        clear_apm_yml_cache()
        refused = real_run(project, "install", "--frozen")
        assert refused.exit_code == 1, refused.output
        assert f"./vendor/{blocked} is declared in apm.yml" in refused.output, refused.output
        clear_apm_yml_cache()
        step = real_run(project, *shlex.split(expected[0][1])[1:])
        assert step.exit_code == 0, step.output
        clear_apm_yml_cache()
        frozen = real_run(project, "install", "--frozen")
        assert frozen.exit_code == 0, frozen.output
    monkeypatch.chdir(tmp_path)
