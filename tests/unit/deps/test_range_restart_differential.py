"""Differential oracle for req-rs-001 restart re-selection (#6797, QL 00:28 ruling).

``reference`` is a direct, deliberately naive reading of the adopted 0.1.101 text
(#6809 815af205, "Traversal", "Literal requirements", "Re-selection"):
- each pass is one FIFO traversal from the roots;
- an identity is selected at its first dequeue from the constraints considered so far,
  or held at its re-selected release;
- after the pass, the first range or literal edge in queue order that excludes its
  identity's selection is the excluding edge; edges at or before it are seen;
- that identity is re-selected, strictly lower, against everything seen in any pass,
  and a new pass starts;
- a literal-selected identity is never re-selected (clause 2);
- a pass with no excluding edge is also checked against every carried constraint.
Hypothesis generates tiny worlds (up to 4 identities, 3 releases each, range and literal
edges) and compares the resolver's outcome (success with its final releases, or
clause 2) with the reference. Every Copilot counterexample from #6803's review rounds
is an explicit example. A mutant of the reference that drops the carried-constraint
check must disagree with the resolver on a seed: the oracle can see that class.

Domain (QL rulings i and ii): generated worlds are ACYCLIC (edges point only to later
identities) and their root edges name DISTINCT identities. Outside it:
- Cycles: the explicit seeds keep self-edges (``_AB``: a@2 requires a ``<2.0.0``),
  and the cycle rule is pinned by
  test_immutable_requirement_conflicts.py::test_a_cycle_in_the_selected_graph_refuses
  and ::test_a_cycle_among_root_declared_identities_refuses_the_install.
- Aliased roots (one identity declared twice at the root):
  test_immutable_requirement_conflicts.py::test_a_cycle_only_in_a_losing_duplicate_no_longer_refuses
  (#6891 removed the losing-duplicate residual), and the root-literal cells in
  tests/lifecycle/scenarios/test_graph_version.py.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from apm_cli.deps.git_semver_resolver import parse_semver, satisfies_range
from tests.unit.deps.test_immutable_requirement_conflicts import _release_graph

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-resolution.highest_release_satisfying_every_range"),
]

_IDS = ("org/a", "org/b", "org/c", "org/d")
_TAGS = ("v1.0.0", "v2.0.0", "v3.0.0")
_SPECS = (">=1.0.0", "<2.0.0", "<3.0.0", ">=2.0.0", "^1.0.0", "^2.0.0", "v1.0.0", "v2.0.0")


def _version(tag: str):
    return parse_semver(tag.lstrip("v"))


def _admits(spec: str, tag: str) -> bool:
    return spec == tag if spec.startswith("v") else satisfies_range(_version(tag), spec)


def reference(roots, releases, *, carried_check: bool = True):
    """``("ok", {identity: tag})``, or a refusal (``"clause2"``) per the 0.1.101 text."""
    considered: dict[str, list[str]] = {}
    forced: dict[str, str] = {}
    for _ in range(64):
        queue = deque(roots)
        selected: dict[str, str] = {}
        by_literal: set[str] = set()
        order: list[tuple[str, str]] = []
        # A selection failure refuses only if no earlier edge excludes a selection:
        # an excluding edge before it restarts the pass first (Copilot differential:83).
        failed: list[tuple[int, str]] = []
        while queue:
            target, spec = queue.popleft()
            order.append((target, spec))
            if target in selected or any(t == target for _, t in failed):
                continue
            if target in forced:
                tag = forced[target]
            elif spec.startswith("v"):
                tag = spec
                by_literal.add(target)
            else:
                now = [*considered.get(target, []), *(s for t, s in order if t == target)]
                admitted = [t for t in releases[target] if all(_admits(s, t) for s in now)]
                if not admitted:
                    failed.append((len(order) - 1, target))
                    continue
                tag = max(admitted, key=_version)
            if tag not in releases[target]:
                failed.append((len(order) - 1, target))
                continue
            selected[target] = tag
            queue.extend(releases[target][tag])
        excluding = next(
            (i for i, (t, s) in enumerate(order) if t in selected and not _admits(s, selected[t])),
            None,
        )
        if failed and (excluding is None or failed[0][0] < excluding):
            return ("clause2", failed[0][1])
        seen = order if excluding is None else order[: excluding + 1]
        for target, spec in seen:
            considered.setdefault(target, []).append(spec)
        if excluding is None and carried_check:
            stale = [t for t in selected if not all(_admits(s, selected[t]) for s in considered[t])]
            if not stale:
                return _acyclic(selected, releases)
            target = stale[0]
        elif excluding is None:
            return _acyclic(selected, releases)
        else:
            target = order[excluding][0]
        if target in by_literal:
            return ("clause2", target)
        lower = [
            t
            for t in releases[target]
            if _version(t) < _version(selected[target])
            and all(_admits(s, t) for s in considered[target])
        ]
        if not lower:
            return ("clause2", target)
        forced[target] = max(lower, key=_version)
    raise AssertionError("the reference did not terminate")


def _acyclic(selected: dict[str, str], releases) -> tuple:
    """APM refuses a final resolution whose releases' edges form a cycle (a rule outside
    req-rs-001 that main applies too: circular dependencies are reported)."""
    edges = {k: {t for t, _ in releases[k][v]} for k, v in selected.items()}
    state: dict[str, int] = {}

    def cyclic(node: str) -> bool:
        state[node] = 1
        for nxt in edges.get(node, ()):
            if state.get(nxt) == 1 or (nxt not in state and cyclic(nxt)):
                return True
        state[node] = 2
        return False

    if any(node not in state and cyclic(node) for node in edges):
        return ("clause2", None)
    return ("ok", selected)


def _resolver(tmp_path: Path, roots, releases):
    deps = {
        (key, tag): [f"{t}#{s}" for t, s in edges]
        for key, tags in releases.items()
        for tag, edges in tags.items()
    }
    graph, _passes, final = _release_graph(tmp_path, [f"{t}#{s}" for t, s in roots], deps)
    if not graph.is_valid():
        return ("clause2", None)
    return ("ok", {k: v for k, v in final.items() if k in releases})


def _same(left, right) -> bool:
    """Both refuse, or both succeed with the same final releases."""
    return left[0] == right[0] and (left[0] != "ok" or left[1] == right[1])


@st.composite
def worlds(draw):
    ids = _IDS[: draw(st.integers(1, len(_IDS)))]
    spec = st.sampled_from(_SPECS)
    # Every identity has every tag: a literal never names a missing tag (that is a
    # download failure the install layer reports, outside this resolver contract).
    # Generated edges point only to later identities: cycles are refused by a rule
    # outside req-rs-001 (the explicit seeds below still carry self-edges).
    releases = {
        key: {
            tag: draw(st.lists(st.tuples(st.sampled_from(ids[i + 1 :]), spec), max_size=2))
            if ids[i + 1 :]
            else []
            for tag in _TAGS
        }
        for i, key in enumerate(ids)
    }
    # A manifest declares each identity once (two root edges to one package would share
    # one install path; the manifest layer owns that case, not this resolver contract).
    roots = draw(
        st.lists(
            st.tuples(st.sampled_from(ids), spec), min_size=1, max_size=3, unique_by=lambda e: e[0]
        )
    )
    return roots, releases


_AB = (
    [("org/a", ">=1.0.0"), ("org/b", ">=1.0.0")],
    {
        "org/a": {"v1.0.0": [("org/b", "<2.0.0")], "v2.0.0": [("org/a", "<2.0.0")]},
        "org/b": {"v1.0.0": [], "v2.0.0": [("org/a", ">=2.0.0")]},
    },
)
_CARRIED_RANGE = (
    [("org/a", ">=1.0.0")],
    {
        "org/a": {
            "v1.0.0": [("org/b", "v2.0.0")],
            "v2.0.0": [("org/b", "<2.0.0"), ("org/a", "<2.0.0")],
        },
        "org/b": {"v1.0.0": [], "v2.0.0": []},
    },
)
_CHAIN = (
    [("org/a", ">=1.0.0"), ("org/b", ">=1.0.0"), ("org/c", ">=1.0.0")],
    {
        "org/a": {"v1.0.0": [], "v2.0.0": [], "v3.0.0": [("org/b", "<3.0.0")]},
        "org/b": {"v1.0.0": [], "v2.0.0": [("org/c", "<2.0.0")], "v3.0.0": []},
        "org/c": {"v1.0.0": [], "v2.0.0": [], "v3.0.0": []},
    },
)
_LITERAL_FIRST = (
    [("org/a", ">=1.0.0"), ("org/b", ">=1.0.0")],
    {
        "org/a": {t: [("org/c", "v1.0.0")] for t in _TAGS},
        "org/b": {t: [("org/c", ">=1.0.0")] for t in _TAGS},
        "org/c": {t: [] for t in _TAGS},
    },
)
# Copilot differential:83: P's ``<2`` on X excludes X@2 before X@2's edge to C, which
# no release satisfies, is weighed: the restart to X@1 installs (no clause 2).
_EXCLUDED_BEFORE_FAILURE = (
    [("org/p", ">=1.0.0"), ("org/x", ">=1.0.0")],
    {
        "org/p": {"v1.0.0": [("org/x", "<2.0.0")]},
        "org/x": {"v1.0.0": [], "v2.0.0": [("org/c", ">=2.0.0")]},
        "org/c": {"v1.0.0": []},
    },
)
_DISCARDED = (
    [("org/b", "<2.0.0"), ("org/a", "^1.0.0")],
    {
        "org/a": {"v1.0.0": [], "v2.0.0": [("org/c", "v1.0.0")]},
        "org/b": {"v1.0.0": [("org/a", "<2.0.0")]},
        "org/c": {"v1.0.0": []},
    },
)


@settings(
    max_examples=120,
    derandomize=True,  # a fixed, reproducible example set: never a flaky gate
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@example(world=_AB)
@example(world=(_AB[0][::-1], _AB[1]))
@example(world=_CARRIED_RANGE)
@example(world=_CHAIN)
@example(world=_DISCARDED)
@example(world=_EXCLUDED_BEFORE_FAILURE)
@example(world=_LITERAL_FIRST)
@example(world=(_LITERAL_FIRST[0][::-1], _LITERAL_FIRST[1]))
@given(world=worlds())
def test_the_resolver_matches_the_adopted_restart_text(tmp_path_factory, world) -> None:
    roots, releases = world
    expected = reference(roots, releases)
    actual = _resolver(tmp_path_factory.mktemp("world"), roots, releases)
    assert _same(actual, expected), (roots, releases, actual, expected)
    shared = tmp_path_factory.getbasetemp()
    assert shared.is_dir()


def test_the_oracle_sees_a_dropped_carried_constraint(tmp_path) -> None:
    """Negative control: a reference mutant that skips the carried-constraint check
    accepts the carried-range seed (Copilot :244), where the text and the resolver
    both fail closed, so the differential would flag that mutant."""
    roots, releases = _CARRIED_RANGE

    mutant = reference(roots, releases, carried_check=False)
    actual = _resolver(tmp_path, roots, releases)

    assert reference(roots, releases)[0] == "clause2"
    assert actual[0] == "clause2"
    assert not _same(actual, mutant), mutant
    assert (tmp_path / "apm_modules").is_dir()


def test_a_restart_drops_the_discarded_passes_pick_annotations() -> None:
    """#6797 (Copilot immutable_requirements:533): a cached parent manifest keeps its
    dependency objects across restarts. Restoring the declared ranges also drops the
    pass's diamond pick (release, tag, commit, constraint, parent) and any same-repository
    child's commit pin, so a final single range never materializes or records a
    discarded release."""
    from apm_cli.deps.immutable_requirements import ImmutableRequirements
    from apm_cli.drift import build_download_ref
    from apm_cli.models.dependency.reference import DependencyReference

    requirements = ImmutableRequirements("consumer")
    edge = DependencyReference.parse("org/b#>=1.0.0")
    edge.range_pick, edge.range_tag, edge.range_sha = "1.0.0", "v1.0.0", "a" * 40
    edge.range_constraint = "<2.0.0"
    edge.range_parent = DependencyReference.parse("org/a#v2.0.0")
    # A same-repository child pinned the discarded release's commit (Copilot :118).
    edge.fetch_commit = "b" * 40
    requirements.pinned("org/b", (edge,), False)

    requirements.restore_declared()

    picked = (edge.range_pick, edge.range_tag, edge.range_sha, edge.fetch_commit)
    assert (*picked, edge.range_constraint, edge.range_parent) == (None,) * 6
    assert edge.reference == ">=1.0.0"
    # The next pass's selection (B@2, no pick) is fetched by its own tag, never the
    # discarded B@1's retained commit.
    edge.reference = "v2.0.0"
    fetched = build_download_ref(edge, None, update_refs=False, ref_changed=False)
    assert fetched.reference == "v2.0.0"
