"""The #5838 bench journeys compare like with like: the deployed-output oracle.

Base and new each install the same local plugins from their own work dir; the
bench only counts the CPU gap when both deployed the same tree and wrote the
same user-scope lockfile, every sample, on every runner.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.benchmarks import ci_bench, journeys

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

_LOCK = (
    "lockfile_version: '4'\napm_version: {version}\ndependencies:\n- local_path: {root}/new/np00\n"
)


def _lock(path: Path, root: Path, version: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_LOCK.format(version=version, root=root.as_posix()), encoding="utf-8")
    return path


def test_the_lockfile_digest_ignores_the_side_work_dir_and_version_stamps(tmp_path) -> None:
    base_root, new_root = tmp_path / "base" / "plugins", tmp_path / "new" / "plugins"

    base = journeys.lockfile_digest(_lock(tmp_path / "b.yaml", base_root, "0.40.2"), base_root)
    new = journeys.lockfile_digest(_lock(tmp_path / "n.yaml", new_root, "0.41.0"), new_root)
    other = journeys.lockfile_digest(_lock(tmp_path / "o.yaml", tmp_path / "x", "0.40.2"), new_root)

    assert base == new
    assert other != base
    assert journeys.lockfile_digest(tmp_path / "absent.yaml", base_root) == "missing"


def test_the_tree_digest_changes_with_one_deployed_byte(tmp_path) -> None:
    skill = tmp_path / "skills" / "np00-s0"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# a \u2014 b\n", encoding="utf-8")

    before = journeys.tree_digest(tmp_path / "skills")
    (skill / "SKILL.md").write_text("# a \u2014 c\n", encoding="utf-8")
    after = journeys.tree_digest(tmp_path / "skills")

    assert before[1] == after[1] == 1
    assert before[0] != after[0]


def test_a_wrong_or_drifting_oracle_fails_the_cell() -> None:
    good = {"deployed": "d1", "lockfile": "l1", "skills": 66, "files": 260}
    first = journeys.Sample(1.0, 0.0, True, {}, 0, oracle=good)
    drifted = journeys.Sample(1.0, 0.0, True, {}, 0, oracle={**good, "deployed": "d2"})
    short = journeys.Sample(1.0, 0.0, True, {}, 0, oracle={**good, "mismatch": "deployed 65"})

    assert journeys._oracle_mismatch(first, []) == ""
    assert "differs between samples" in journeys._oracle_mismatch(drifted, [first])
    assert journeys._oracle_mismatch(short, []) == "oracle: deployed 65"


def test_the_plugin_journeys_run_once_per_bench_run() -> None:
    fixture = journeys.Fixture(name="tree-10", template=Path("."), roots=(".",))
    wanted = list(journeys.PLUGIN_JOURNEYS)

    assert journeys._journeys_for(fixture, 0, True, wanted, []) == wanted
    assert journeys._journeys_for(fixture, 0, False, wanted, wanted) == []


def _shard(root: Path, side: str, journey: str, cpu: float, deployed: str) -> None:
    oracle = {"deployed": deployed, "lockfile": "l1", "skills": 66, "files": 260}
    record = {
        "fixture": "tree-10",
        "journey": journey,
        "rtt_ms": 0.0,
        "cpu_p50_s": cpu,
        "p50_s": cpu,
        "error": "",
        "traffic": {},
        "spawns": {},
        "oracle": oracle,
        "samples": [{"oracle": oracle}],
    }
    path = root / "shard-1" / "runs" / f"{side}-00" / f"journeys-{journey}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"results": [record]}), encoding="utf-8")


def test_the_report_fails_when_base_and_new_deployed_different_trees(tmp_path, capsys) -> None:
    same, diff = tmp_path / "same", tmp_path / "diff"
    for side in ci_bench.SIDES:
        _shard(same, side, "install-g-14-plugins", 3.0, "d1")
        _shard(same, side, "copy-14-plugins", 0.2, "c1")
        _shard(diff, side, "install-g-14-plugins", 3.0, "d1" if side == "base" else "d2")

    equal_rc = ci_bench.main(["report", str(same), "--shards", "1", "--pairs", "1"])
    equal_out = capsys.readouterr().out
    diff_rc = ci_bench.main(["report", str(diff), "--shards", "1", "--pairs", "1"])
    diff_out = capsys.readouterr().out

    assert equal_rc == 0
    assert "| install-g-14-plugins / copy-14-plugins | 15.0x | 15.0x |" in equal_out
    assert diff_rc == 1
    assert "| d1 | d2 |" in diff_out
    assert diff_out.rstrip().endswith("| NO |")


# Oracle negative control: a "new" CLI that deploys different bytes or fewer
# skills must fail its cell, driven through the real measure -> oracle -> report path.
_DEPLOY = (
    "import pathlib, sys\n"
    "skills, home, count, body = pathlib.Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), "
    "sys.argv[4]\n"
    "for i in range(count):\n"
    "    (skills / f's{i:02d}').mkdir(parents=True)\n"
    "    (skills / f's{i:02d}' / 'SKILL.md').write_text(body)\n"
    "pathlib.Path(home, 'apm.lock.yaml').write_text('deps: 1\\n')\n"
)


class _World:
    rtt_ms = 0.0

    def __init__(self, root: Path) -> None:
        self.env = dict(os.environ)
        self.isolated = SimpleNamespace(home=root / "home")
        self.apm_home = root / "home" / ".apm"

    def reset_traffic(self) -> None:
        return None

    def traffic(self) -> dict:
        return {}


def _deploying(count: int, body: str) -> journeys.Journey:
    """A journey whose timed step stands in for an install that deploys *count* skills."""

    def steps(ctx: journeys.Context) -> list:
        argv = [sys.executable, "-c", _DEPLOY, str(journeys._skills_dir(ctx))]
        argv += [str(ctx.world.apm_home), str(count), body]
        return [(journeys.Exec(argv), ctx.work)]

    def setup(ctx: journeys.Context) -> None:
        shutil.rmtree(journeys._home(ctx), ignore_errors=True)
        ctx.world.apm_home.mkdir(parents=True)

    return journeys.Journey("install-g-14-plugins", setup, steps, oracle=journeys._plugin_oracle)


def _measured(root: Path, side: str, count: int, body: str) -> dict:
    fixture = journeys.Fixture(name="tree-10", template=root, roots=(".",))
    ctx = journeys.Context(fixture, _World(root / side), [], root / side / "work")
    ctx.work.mkdir(parents=True)
    args = argparse.Namespace(runs=1, max_load=1e9, load_wait_min=0, profile=False, out=root)
    record = journeys.measure(ctx, _deploying(count, body), args)
    path = root / "shard-1" / "runs" / f"{side}-00" / "journeys-x.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"results": [record]}), encoding="utf-8")
    return record


@pytest.mark.parametrize(
    ("count", "body", "failure"),
    [
        (journeys._SKILLS_AFTER, "# good\n", ""),
        (journeys._SKILLS_AFTER, "# gooD\n", "| NO |"),
        (journeys._SKILLS_AFTER - 1, "# good\n", "oracle: deployed 65 skills, expected 66"),
    ],
    ids=["same-output", "different-bytes", "fewer-skills"],
)
def test_a_new_side_that_deploys_wrong_output_fails_the_oracle_cell(
    tmp_path, capsys, count, body, failure
) -> None:
    base = _measured(tmp_path, "base", journeys._SKILLS_AFTER, "# good\n")
    new = _measured(tmp_path, "new", count, body)

    rc = ci_bench.main(["report", str(tmp_path), "--shards", "1", "--pairs", "1"])
    out = capsys.readouterr().out

    assert base["error"] == ""
    assert base["oracle"]["skills"] == journeys._SKILLS_AFTER
    if not failure:
        assert rc == 0
        assert out.rstrip().endswith("| yes |")
    elif failure.startswith("oracle:"):
        assert new["error"] == failure
        assert rc == 1
    else:
        assert new["error"] == ""
        assert rc == 1
        assert out.rstrip().endswith(failure)
