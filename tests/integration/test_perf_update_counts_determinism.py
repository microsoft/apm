"""The ``update`` journey's git and HTTP counts are identical on every run (#6839).

A count budget measures intended work only. ``apm update`` resolves refs through
an in-process listing that runs ``git ls-remote`` instead on any fallback, one
more ``git.ls-remote`` and ``http.connects`` each. A host transport variable the
world inherited forced that fallback, and a transient one moved a CI row. Here
five fresh worlds give the same counts, no fallback is taken, and a forced one is
recorded with its reason.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
from tests.fixtures.perf.count_budgets import POOLED_CONNECTS, compare, flatten, load_budgets
from tests.fixtures.perf.counters import run_counted

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.xdist_group("perf-count-budgets"),
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(sys.platform != "linux", reason="budgets are measured on Linux"),
]


def _update_counts(apm: list[str], runs: int, env_extra: dict[str, str] | None = None):
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir=os.path.realpath("/tmp")))
    tree = build_tree(TREE_RECIPES["tree-10"], work / "tree")
    seen = []
    try:
        with serve_offline(tree, work / "world") as world:
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
            for i in range(runs):
                project = work / f"project-{i}"
                world.clear_cache()
                shutil.copytree(tree.project, project)
                for args in (["install"], ["outdated"]):
                    result, _ = run_counted(
                        [*apm, *args], cwd=project, env=env, log=work / "s.jsonl"
                    )
                    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
                world.reset_traffic()
                result, counts = run_counted(
                    [*apm, "update", "-y"],
                    cwd=project,
                    env={**env, **(env_extra or {})},
                    log=work / "u.jsonl",
                )
                flat = flatten(counts, world.traffic().as_dict())
                network = {k: v for k, v in flat.items() if k.startswith(("git.", "http."))}
                seen.append((result, network, counts.get("fallbacks", {})))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return seen


def test_update_gives_identical_network_counts_on_five_fresh_worlds(apm_engine_command) -> None:
    """QL cell: [update] five times in a row, identical work counts (git.* and
    http.requests), no fallback, and connections within the row's budget."""
    seen = _update_counts(list(apm_engine_command), runs=5)

    assert [result.returncode for result, _, _ in seen] == [0] * 5, seen[-1][0].stderr[-2000:]
    # http.connects is pool scheduling, not work (CI 68725bbf: 3 or 2 across runs):
    # the budget comparator judges it on its band; the work must be identical.
    work = [{k: v for k, v in network.items() if k != POOLED_CONNECTS} for _, network, _ in seen]
    differing = [
        {
            k: (work[0].get(k), run.get(k))
            for k in sorted({*work[0], *run})
            if work[0].get(k) != run.get(k)
        }
        for run in work
    ]
    fallbacks = [fallbacks for _, _, fallbacks in seen]
    assert differing == [{}] * 5, {"differing (run 1 vs run n)": differing, "fallbacks": fallbacks}
    assert fallbacks == [{}] * 5, fallbacks
    rows = load_budgets()["update"]
    connects = [
        [line for line in compare("update", network, rows)[0] if POOLED_CONNECTS in line]
        for _, network, _ in seen
    ]
    assert connects == [[]] * 5, connects
    assert work[0].get("git.ls-remote", 0) == 0, work[0]


def test_a_forced_ref_listing_fallback_is_recorded_with_its_reason(apm_engine_command) -> None:
    """Negative control: the recorder is live. A variable that changes git's request
    sends each listing to git, and the run names that reason."""
    [(result, network, fallbacks)] = _update_counts(
        list(apm_engine_command), runs=1, env_extra={"GIT_HTTP_USER_AGENT": "apm-perf-probe"}
    )

    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert network.get("git.ls-remote", 0) > 0, network
    reasons = {reason.split(": ", 1)[1] for reason in fallbacks}
    assert reasons == {"GIT_HTTP_USER_AGENT is set"}, fallbacks


def test_an_inherited_transport_variable_never_reaches_the_world(
    apm_engine_command, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Guard for the strip: every variable that sends the ref listing to git, set in
    the parent, is absent from the world, and update takes no fallback."""
    from apm_cli.deps.anonymous_ref_listing import _FALLBACK_ENV
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

    for name in _FALLBACK_ENV:
        monkeypatch.setenv(name, "apm-inherited-probe")

    world_env = IsolatedApmEnvironment.create(
        tmp_path / "iso", base_env=os.environ
    ).subprocess_env()
    assert sorted(name for name in _FALLBACK_ENV if name in world_env) == []

    [(result, network, fallbacks)] = _update_counts(list(apm_engine_command), runs=1)

    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert fallbacks == {}, fallbacks
    assert network.get("git.ls-remote", 0) == 0, network
