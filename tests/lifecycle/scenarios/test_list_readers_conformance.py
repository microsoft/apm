"""apm list reader witnesses, parametrized only from the contract (#5754, #5746).

PROMISE: HC-LIST-03 -- each location names the target among its harnesses iff
the target's reader record lists that path, and a path shared by several
targets is one location (source: docs/src/content/docs/reference/cli/list.md;
tests/lifecycle/harness_contract.py, HC-LIST block).

The reader-dependent HC-LIST cells: 03 (harness projection), 04 (hand-placed
skills are unrecorded), 05 (config coverage: absent, then unreadable), 09
(not-visible channels per OS), 10 (ORDER under one target) and 15 (a target
with no documented source). Targets come from ``harness_contract.applicable``;
paths, channels and ORDER rules come from ``lens.readers.READERS`` resolved for
the cell's world, so a new reader record is covered with no edit here.

Oracles are parsed structures only (rule S137): ``Evidence(json_equal=...)``
over the real-path keyed views in ``tests/lifecycle/list_oracle.py`` and exact
``[!]`` lines through ``rows_equal``. Expected values come from the reader
records and the files a witness plants, never from list output. The Scene adds
exit 0, ASCII output and a byte-identical durable tree to every check.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.lens.readers import harnesses_for
from apm_cli.lens.readers.records import READERS, ReaderSource
from apm_cli.lens.readers.sources import Root, ScanContext, platform_name, repo_root, resolve
from tests.lifecycle import harness_contract
from tests.lifecycle.harness_ratchet import load_ratchet
from tests.lifecycle.oracles import Evidence
from tests.lifecycle.scenarios._list_kit import (
    Scene,
    _installed,
    as_git_checkout,
    drop_declared_targets,
)
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-list.read_only", "P-LAW-list.json_contract", "P-INV-I1"),
]

FOREIGN = "hc-foreign"
SAME = "hc-same-name"
_MALFORMED = {"json": "{broken", "jsonc": "{broken", "toml": "[[[\n", "yaml": "a: [\n"}
_REASON = {
    "json": "invalid JSON",
    "jsonc": "invalid JSONC",
    "toml": "invalid TOML",
    "yaml": "invalid YAML",
}


def _hc(promise_id: str, scope: str | None = None) -> list:
    """(target, scope) params of *promise_id*: required cells, or every applicable one."""
    required = load_ratchet().required
    discover = os.environ.get("HC_DISCOVER") == "1"
    return [
        pytest.param(target, cell_scope, id=f"{target}-{cell_scope}")
        for target, cell_scope in harness_contract.applicable(promise_id, scope=scope)
        if discover or harness_contract.cell_id(promise_id, target, cell_scope) in required
    ]


def _real(path: Path | str) -> str:
    return os.path.realpath(path)


def _ctx(scene: Scene) -> ScanContext:
    """The reader context of the CLI run: cwd (project scope only), HOME and env."""
    project = scene.scope == harness_contract.PROJECT
    return ScanContext.from_ctx(
        {
            "cwd": _real(scene.world.project) if project else None,
            "home": _real(scene.world.home),
            "env": scene.world.env,
            "platform": sys.platform,
            "harnesses": [scene.target],
        }
    )


def _sources(target: str, scope: str, kinds: frozenset[str]) -> list[ReaderSource]:
    return [s for s in READERS[target].sources if s.scope == scope and s.kind in kinds]


def _roots(
    scene: Scene, ctx: ScanContext, kinds: frozenset[str], scope: str | None = None
) -> list[tuple[ReaderSource, Root]]:
    """The cell's documented roots of *kinds*: one per physical path, cwd first."""
    scope = scope or scene.scope
    repo = repo_root(ctx.cwd) if ctx.cwd else None
    found: dict[str, tuple[ReaderSource, Root]] = {}
    for source in _sources(scene.target, scope, kinds):
        roots = resolve(source, ctx, repo=repo) or []
        if roots:
            found.setdefault(_real(roots[0].path), (source, roots[0]))
    return list(found.values())


def _plant_skill(root: Root, name: str) -> str:
    folder = Path(root.path) / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: hc\n---\n", "utf-8")
    return _real(folder)


def _plant_foreign(scene: Scene, ctx: ScanContext) -> dict[str, str]:
    """A distinct hand-placed skill in each documented skills root: realpath -> name."""
    planted = {}
    for index, (_, root) in enumerate(_roots(scene, ctx, frozenset({"skills"}))):
        name = f"{FOREIGN}-{index}"
        planted[_plant_skill(root, name)] = name
    return planted


def _unresolved(scene: Scene) -> dict[str, str]:
    """Skills sources a local scan cannot place (a configured workspace): unsupported."""
    return {
        source.path_template: "unsupported"
        for source in _sources(scene.target, scene.scope, frozenset({"skills"}))
        if source.anchor == "workspace"
    }


def _no_root_evidence(scene: Scene) -> dict:
    unresolved = _unresolved(scene)
    assert unresolved, f"[{scene.target}/{scene.scope}] no documented skills root resolves"
    return {**_coverage_at(scene.target, unresolved), "@foreign_paths": {}}


# -- HC-LIST-03 / HC-LIST-04 (read-only; one world per cell, QL C3) -------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-03"))
def test_hc_list_03(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    ctx = _ctx(scene)
    planted = _plant_foreign(scene, ctx)
    if not planted:
        before, result = scene.list_json()
        scene.check_witness(
            "HC-LIST-03", before, result, Evidence(json_equal=_no_root_evidence(scene))
        )
        return
    expected = {path: harnesses_for(path, scope, ctx) for path in planted}
    # A shared directory record (not a harness) is never named among the harnesses.
    named = READERS[target].is_harness
    assert all((target in names) == named for names in expected.values()), expected
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-03", before, result, Evidence(json_equal={"@foreign_harnesses": expected})
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-04"))
def test_hc_list_04(lifecycle_world: World, target, scope) -> None:
    """Declared world: a personal harness's paths come from the overlay receipt (#6608)."""
    as_git_checkout(lifecycle_world, target, scope)
    scene = _installed(lifecycle_world, target, scope)
    planted = _plant_foreign(scene, _ctx(scene))
    if not planted:
        before, result = scene.list_json()
        scene.check_witness(
            "HC-LIST-04", before, result, Evidence(json_equal=_no_root_evidence(scene))
        )
        return
    expected = {
        path: ("skill", name, "unrecorded", "none", "found") for path, name in planted.items()
    }
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-04",
        before,
        result,
        Evidence(json_equal={"@foreign_paths": expected, "@apm_paths": scene.expected_paths()}),
    )


@pytest.mark.home_harnesses  # with no targets: key, the harness is detected at home
@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-04", scope=harness_contract.PROJECT))
def test_hc_list_04_with_no_declared_targets(lifecycle_world: World, target, scope) -> None:
    """Negative control (#6608, rule (e)): no ``targets:`` key, the old row verbatim."""
    drop_declared_targets(lifecycle_world)
    scene = _installed(lifecycle_world, target, scope)
    planted = _plant_foreign(scene, _ctx(scene))
    if not planted:
        before, result = scene.list_json()
        scene.check_witness(
            "HC-LIST-04", before, result, Evidence(json_equal=_no_root_evidence(scene))
        )
        return
    expected = {
        path: ("skill", name, "unrecorded", "none", "found") for path, name in planted.items()
    }
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-04",
        before,
        result,
        Evidence(json_equal={"@foreign_paths": expected, "@apm_paths": scene.expected_paths()}),
    )


# -- HC-LIST-05 (mutating; its own world) ----------------------------------------


def _config_status(source: ReaderSource, root: Root) -> str:
    if not os.path.lexists(root.path):
        return "absent"
    return "trust-unknown" if source.trust_gate else "read"


def _coverage_at(target: str, statuses: dict[str, str]) -> dict[str, dict[str, str]]:
    arg = json.dumps({"harness": target, "sources": sorted(statuses)})
    return {f"@coverage_at:{arg}": statuses}


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-05"))
def test_hc_list_05(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    config = _roots(scene, _ctx(scene), frozenset({"settings", "mcp"}))
    statuses = {root.where: _config_status(source, root) for source, root in config}
    before, result = scene.list_json()
    scene.check_witness(
        "HC-LIST-05", before, result, Evidence(json_equal=_coverage_at(target, statuses))
    )

    broken = next(((s, r) for s, r in config if statuses[r.where] == "absent"), None)
    assert broken is not None, f"[{target}/{scope}] every documented config file exists"
    source, root = broken
    Path(root.path).parent.mkdir(parents=True, exist_ok=True)
    Path(root.path).write_text(_MALFORMED[source.format], encoding="utf-8")
    statuses[root.where] = "unreadable"
    before, result = scene.list_json()
    json_equal = {**_coverage_at(target, statuses), "@apm_paths": scene.expected_paths()}
    scene.check_witness("HC-LIST-05", before, result, Evidence(json_equal=json_equal))

    notice = f"[!] Could not read {root.where} ({_REASON[source.format]}); its items are not listed"
    before = scene.snapshot()
    text = scene.apm("list")
    scene.check_witness("HC-LIST-05", before, text, Evidence(rows_equal={"notices": [notice]}))


# -- HC-LIST-09 (read-only) -------------------------------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-09"))
def test_hc_list_09(lifecycle_world: World, target, scope) -> None:
    # Reader data, not a deploy: nothing is installed. The harness is selected
    # with -t, so targets with no detection signal (or no file locator) are covered.
    scene = Scene(lifecycle_world, target, scope, lifecycle_world.project)
    running = platform_name()
    expected = frozenset(
        (channel.channel, tuple(channel.os))
        for channel in READERS[target].unobservable
        if running in channel.os
    )
    before, result = scene.list_json("-t", target)
    view = f"@not_visible_for:{json.dumps(target)}"
    scene.check_witness("HC-LIST-09", before, result, Evidence(json_equal={view: expected}))


# -- HC-LIST-10 (read-only; ORDER under a single -t) ---------------------------


def _expected_order(target: str, tiers: dict[str, str | None]) -> dict[str, tuple]:
    """The documented ORDER of the planted copies (report 3.2), from the rule row only."""
    rule = next((r for r in READERS[target].order_rules if r.kind == "skill"), None)
    if len(tiers) < 2:
        return {path: (None, None) for path in tiers}
    if rule is None or rule.rule == "unknown" or (rule.rule == "ranked" and not rule.ranking):
        return {path: ("unknown", None) for path in tiers}
    if rule.rule == "coexist":
        return {path: ("coexist", None) for path in tiers}
    positions = {
        path: rule.ranking.index(tier) if tier in rule.ranking else None
        for path, tier in tiers.items()
    }
    values = list(positions.values())
    if None in values:
        return {path: ("unknown", None) for path in tiers}
    # Copies sharing a tier are tied (the rule's tie word); every other copy is
    # ranked by its tier among the distinct observed tiers (1 = higher).
    tied = {pos for pos in values if values.count(pos) > 1}
    distinct = sorted(set(values))
    expected = {}
    for path, pos in positions.items():
        if pos in tied:
            expected[path] = (rule.ties, None)
        else:
            rank = distinct.index(pos) + 1
            expected[path] = ("higher" if rank == 1 else "lower", rank)
    return expected


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-10"))
def test_hc_list_10(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    ctx = _ctx(scene)
    scopes = [scope] if scope == harness_contract.USER else [scope, harness_contract.USER]
    tiers: dict[str, str | None] = {}
    for copy_scope in scopes:
        for source, root in _roots(scene, ctx, frozenset({"skills"}), scope=copy_scope):
            # The tier is the planted row's own data, never the reader's tier_of().
            tiers[_plant_skill(root, SAME)] = source.order_tier
    assert tiers, f"[{target}/{scope}] no documented skills root resolves"
    expected = _expected_order(target, tiers)
    before, result = scene.list_json("-t", target)
    view = f"@foreign_order_for:{json.dumps(target)}"
    scene.check_witness("HC-LIST-10", before, result, Evidence(json_equal={view: expected}))


# -- HC-LIST-15 (read-only; a target with no documented source) -----------------


def _undocumented_plant(scene: Scene, ctx: ScanContext) -> str | None:
    """A file beside the first recorded path, when no reader record documents that folder."""
    recorded = [rel for rel in scene.recorded() if "://" not in rel]
    if not recorded:
        return None
    folder = (scene.deploy_root / recorded[0]).parent
    if harnesses_for(_real(folder), scene.scope, ctx) or not folder.is_dir():
        return None
    planted = folder / f"{FOREIGN}.md"
    planted.write_text("hc\n", encoding="utf-8")
    return _real(planted)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-15"))
def test_hc_list_15(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    assert KNOWN_TARGETS[target] and not _sources(
        target, scope, frozenset(s.kind for s in READERS[target].sources)
    )
    ctx = _ctx(scene)
    planted = _undocumented_plant(scene, ctx)
    json_equal = {
        "@apm_paths": scene.expected_paths(),
        "@apm_targets": {path: (target,) for path in scene.expected_paths()},
        "context.skipped": [target],
    }
    if planted is not None:
        json_equal["@foreign_paths"] = {}
    before, result = scene.list_json()
    scene.check_witness("HC-LIST-15", before, result, Evidence(json_equal=json_equal))
