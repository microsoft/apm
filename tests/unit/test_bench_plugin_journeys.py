"""The #5838 bench journeys compare like with like: the deployed-output oracle.

Base and new each install the same local plugins from their own work dir; the
bench only counts the CPU gap when both deployed the same tree and wrote the
same user-scope lockfile, every sample, on every runner.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.benchmarks import ci_bench, journeys
from tests.utils.apm_launcher import apm_command

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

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

    assert "0.41.0" in (tmp_path / "n.yaml").read_text(encoding="utf-8")
    assert base == new
    assert other != base
    assert journeys.lockfile_digest(tmp_path / "absent.yaml", base_root) == "missing"


def _claude_world(side: Path, note: str) -> tuple[Path, Path]:
    """A Claude deploy that names its own home and user marketplace (req-na-007)."""
    home, apm_home = side / "home", side / "home" / ".apm"
    token = "apm-u-" + hashlib.sha256(str(apm_home.resolve()).encode()).hexdigest()[:8]
    settings = {"extraKnownMarketplaces": {token: {"path": str(home / ".agents" / "plugins")}}}
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (home / ".claude" / "note.txt").write_text(note, encoding="utf-8")
    apm_home.mkdir()
    (apm_home / "apm.lock.yaml").write_text(
        f"marketplace:\n  name: {token}\n  path: {home.as_posix()}/.agents/plugins\n",
        encoding="utf-8",
    )
    return home, apm_home


def test_the_claude_oracle_ignores_where_each_side_runs_but_not_one_byte(tmp_path) -> None:
    digests = []
    for side, note in (("base", "ok"), ("new", "ok"), ("new-1-byte", "oK")):
        home, apm_home = _claude_world(tmp_path / side, note)
        paths = journeys.side_paths(home, apm_home)
        digests.append(
            (
                journeys.tree_digest(home / ".claude", paths),
                journeys.lockfile_digest(apm_home / "apm.lock.yaml", tmp_path / "plugins", paths),
            )
        )
    raw = [journeys.tree_digest(tmp_path / side / "home" / ".claude") for side in ("base", "new")]

    assert raw[0] != raw[1], "the two sides name different paths"
    assert digests[0] == digests[1]
    assert digests[2][0] != digests[0][0], "one other byte still trips the oracle"
    assert digests[2][1] == digests[0][1]


def test_the_tree_digest_changes_with_one_deployed_byte(tmp_path) -> None:
    skill = tmp_path / "skills" / "np00-s0"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# a \u2014 b\n", encoding="utf-8")

    before = journeys.tree_digest(tmp_path / "skills")
    (skill / "SKILL.md").write_text("# a \u2014 c\n", encoding="utf-8")
    after = journeys.tree_digest(tmp_path / "skills")

    assert (skill / "SKILL.md").read_text(encoding="utf-8") == "# a \u2014 c\n"
    assert before[1] == after[1] == 1
    assert before[0] != after[0]


_ENGINE = [*apm_command(instrumented=True)]  # this tree's build, asked like a bench side


def _ctx(root: Path) -> SimpleNamespace:
    home = root / "home"
    world = SimpleNamespace(isolated=SimpleNamespace(home=home), apm_home=home / ".apm")
    return SimpleNamespace(world=world, work=root / "work", apm=_ENGINE)


@pytest.mark.parametrize("count", [0, journeys._PRE_SKILLS, journeys._SKILLS_AFTER - 1])
def test_too_few_deployed_skills_set_the_plugin_oracle_mismatch(tmp_path, count) -> None:
    ctx = _ctx(tmp_path)
    skills = journeys._skills_dir(ctx)
    skills.mkdir(parents=True)
    for index in range(count):
        (skills / f"s{index:02d}").mkdir()
        (skills / f"s{index:02d}" / "SKILL.md").write_text("# s\n", encoding="utf-8")

    oracle = journeys._plugin_oracle(ctx)

    assert len(list(skills.glob("*/SKILL.md"))) == count
    assert oracle["skills"] == count
    assert oracle["mismatch"] == f"deployed {count} skills, expected {journeys._SKILLS_AFTER}"


def test_an_empty_copy_sets_the_copy_oracle_mismatch(tmp_path) -> None:
    ctx = _ctx(tmp_path)
    dest = journeys._copy_dest(ctx)
    dest.mkdir(parents=True)

    oracle = journeys._copy_oracle(ctx)

    assert not any(dest.iterdir())
    assert oracle["files"] == 0
    assert oracle["mismatch"] == f"copied 0 files, expected {journeys.NEW_FILES}"


def _shard(root: Path, side: str, journey: str, cpu: float, deployed: str, shard: int = 1) -> None:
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
    path = root / f"shard-{shard}" / "runs" / f"{side}-00" / f"journeys-{journey}.json"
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


def test_the_report_fails_when_runners_deployed_different_trees(tmp_path, capsys) -> None:
    """Base and new agree per runner, but two runners deployed different trees."""
    for side in ci_bench.SIDES:
        _shard(tmp_path, side, "install-g-14-plugins", 3.0, "d1", shard=1)
        _shard(tmp_path, side, "install-g-14-plugins", 3.0, "d2", shard=2)

    rc = ci_bench.main(["report", str(tmp_path), "--shards", "2", "--pairs", "1"])
    out = capsys.readouterr().out

    assert rc == 1
    assert "| d1, d2 | d1, d2 |" in out
    assert out.rstrip().endswith("| NO |")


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
        # Never the host's XDG_CONFIG_HOME: skills must land under this world's home.
        self.env = {k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}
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
    ctx = journeys.Context(fixture, _World(root / side), _ENGINE, root / side / "work")
    ctx.work.mkdir(parents=True)
    args = argparse.Namespace(runs=1, max_load=1e9, load_wait_min=0, profile=False, out=root)
    record = journeys.measure(ctx, _deploying(count, body), args)
    path = root / "shard-1" / "runs" / f"{side}-00" / "journeys-x.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"results": [record]}), encoding="utf-8")
    return record


@pytest.mark.parametrize(
    ("env", "traced"), [(journeys._REPLAY_TRACE, True), ((), False)], ids=["traced", "untraced"]
)
def test_measure_marks_only_a_traced_journeys_record(tmp_path, env, traced) -> None:
    fixture = journeys.Fixture(name="tree-10", template=tmp_path, roots=(".",))
    ctx = journeys.Context(fixture, _World(tmp_path / "side"), _ENGINE, tmp_path / "side" / "work")
    ctx.work.mkdir(parents=True)
    args = argparse.Namespace(runs=1, max_load=1e9, load_wait_min=0, profile=False, out=tmp_path)
    journey = dataclasses.replace(_deploying(journeys._SKILLS_AFTER, "# good\n"), env=env)

    record = journeys.measure(ctx, journey, args)

    deployed = list(journeys._skills_dir(ctx).iterdir())
    assert len(deployed) == journeys._SKILLS_AFTER  # the timed step ran
    assert record.get("traced", False) is traced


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


class _SetupCtx(journeys.Context):
    """The real replay setup over scripted commands: (how, paths) per command."""

    def __init__(self, root: Path, timed_code: int = 0, env: dict | None = None) -> None:
        self.work = root
        home = root / "home"
        self.world = SimpleNamespace(
            isolated=SimpleNamespace(home=home), apm_home=home / ".apm", env=env or {}
        )
        self.calls: list[tuple[str, int]] = []
        self.timed_code = timed_code
        self.apm = _ENGINE

    def fresh_user_state(self) -> None:
        (self.work / "home").mkdir(parents=True, exist_ok=True)

    def checked(self, argv, _cwd):
        self.calls.append(("checked", len(argv) - 4))

    def timed_run(self, argv, _cwd):
        self.calls.append(("timed", len(argv) - 4))
        self.recorded_home = _home_state(self.work / "home")  # what the recording run saw
        home = self.work / "home"
        newest = max((p.stat().st_mtime for p in home.rglob("*")), default=0.0)
        self.settled_s = time.time() - newest  # how long the last setup write had settled
        return self.timed_code, self.timed_tail, 0.0, 0

    timed_tail = "boom"


def _home_state(home: Path) -> tuple[int, bool]:
    """(session turns logged, whether a new top-level home entry exists)."""
    session = home / ".claude" / "projects" / "p" / "session.jsonl"
    turns = session.read_text(encoding="utf-8").count("turn") if session.is_file() else 0
    return turns, (home / ".lesshst").exists()


def test_the_replay_setup_records_under_the_timed_runs_environment(tmp_path) -> None:
    ctx = _SetupCtx(tmp_path)

    journeys._setup_plugins_replay(ctx)

    assert (tmp_path / "home" / ".config" / "opencode").is_dir()
    assert ctx.calls == [("checked", 9), ("checked", 14), ("timed", 23)]


@pytest.mark.parametrize(
    ("tail", "recording"),
    [
        ("[i] verdict record: no record (home not private)\n", "no record (home not private)"),
        ("[i] verdict record: recorded (2677 paths)\n", "recorded (2677 paths)"),
        ("no trace\n", "untraced"),
    ],
)
def test_the_replay_setup_keeps_its_recording_runs_outcome(tmp_path, tail, recording) -> None:
    ctx = _SetupCtx(tmp_path)
    ctx.timed_tail = tail

    journeys._setup_plugins_replay(ctx)

    assert (tmp_path / "home" / ".config" / "opencode").is_dir()
    assert ctx.recording == recording


@pytest.mark.parametrize(
    "setup",
    [
        journeys._setup_plugins_replay,
        lambda ctx: journeys._setup_plugins_replay_churned(ctx, journeys._home_churn),
    ],
    ids=["replay", "churned"],
)
def test_the_recording_run_starts_after_every_setup_write_settled(tmp_path, setup) -> None:
    ctx = _SetupCtx(tmp_path)

    setup(ctx)

    assert (tmp_path / "home" / ".config" / "opencode").is_dir()
    assert ctx.settled_s > 2.0  # past the record's 2 s racy grain


@pytest.mark.parametrize(
    ("xdg", "root"),
    [
        ("xdg-config", "xdg-config/opencode"),
        ("", "home/.config/opencode"),
        (None, "home/.config/opencode"),
    ],
    ids=["xdg-set", "xdg-blank", "xdg-unset"],
)
def test_the_plugin_setup_and_oracle_follow_opencodes_user_root(tmp_path, xdg, root) -> None:
    env = {} if xdg is None else {"XDG_CONFIG_HOME": str(tmp_path / xdg) if xdg else ""}
    ctx = _SetupCtx(tmp_path, env=env)

    journeys._setup_plugins(ctx)

    assert (tmp_path / root).is_dir()  # the setup made OpenCode's user root
    # Skills deploy to the shared ~/.agents/skills whatever XDG says (#5831).
    assert journeys._skills_dir(ctx) == tmp_path / "home" / ".agents" / "skills"


def _stub_build(root: Path, deploy_root: str | None) -> tuple[list[str], Path]:
    """A stand-in apm build whose own code maps OpenCode skills under *deploy_root*."""
    integration = root / "stub" / "apm_cli" / "integration"
    integration.mkdir(parents=True)
    (root / "stub" / "apm_cli" / "__init__.py").write_text("", encoding="utf-8")
    (integration / "__init__.py").write_text("", encoding="utf-8")
    (integration / "targets.py").write_text(
        "from types import SimpleNamespace as N\n"
        f"_USER = N(primitives={{'skills': N(deploy_root={deploy_root!r}, subdir='skills')}})\n"
        "_PROJECT = N(primitives={'skills': N(deploy_root='.agents', subdir='skills')})\n"
        "KNOWN_TARGETS = {'opencode': N(for_scope=lambda user_scope=False: "
        "_USER if user_scope else _PROJECT)}\n",
        encoding="utf-8",
    )
    return [*apm_command(instrumented=True)], root / "stub"


@pytest.mark.parametrize(
    ("deploy_root", "deployed_under", "fails"),
    [
        (".agents", ".agents", False),
        (".agents", ".config/opencode", True),
        (None, ".config/opencode", False),
        (None, ".agents", True),
    ],
    ids=[
        "shared-build-own-root",
        "shared-build-wrong-root",
        "pre-5831-own-root",
        "pre-5831-wrong-root",
    ],
)
def test_each_build_is_judged_by_the_skills_root_its_own_code_resolves(
    tmp_path, monkeypatch, deploy_root, deployed_under, fails
) -> None:
    """#5831 moved user-scope OpenCode skills, so base and new may deploy to different
    roots: each side's oracle counts the root ITS code resolves, and all 66 must be there."""
    apm, stub = _stub_build(tmp_path, deploy_root)
    monkeypatch.setenv("PYTHONPATH", str(stub))
    ctx = _ctx(tmp_path)
    ctx.apm = apm
    skills = tmp_path / "home" / deployed_under / "skills"
    for index in range(journeys._SKILLS_AFTER):
        (skills / f"s{index:02d}").mkdir(parents=True)
        (skills / f"s{index:02d}" / "SKILL.md").write_text("# s\n", encoding="utf-8")

    oracle = journeys._plugin_oracle(ctx)

    assert (skills / "s00" / "SKILL.md").is_file()  # the deployment is on disk either way
    assert ("mismatch" in oracle) is fails
    assert oracle["skills"] == (0 if fails else journeys._SKILLS_AFTER)


def test_a_build_the_harness_cannot_ask_fails_closed(tmp_path) -> None:
    """No interpreter beside the apm: never judge it by the harness's own code."""
    binary = tmp_path / "bin" / "apm"
    binary.parent.mkdir()
    binary.write_text("", encoding="utf-8")
    ctx = _ctx(tmp_path)
    ctx.apm = [str(binary)]

    with pytest.raises(RuntimeError, match="cannot ask the apm build"):
        journeys._plugin_oracle(ctx)
    assert not (tmp_path / "home" / ".agents").exists()


def test_a_failed_recording_run_fails_the_replay_setup(tmp_path) -> None:
    with pytest.raises(RuntimeError, match=r"failed \(1\)"):
        journeys._setup_plugins_replay(_SetupCtx(tmp_path, timed_code=1))


def _traced(
    root: Path, side: str, shard: int, replay: str, *, traced: bool = True, recording: str = ""
) -> None:
    record = {
        **({"traced": True} if traced else {}),
        "fixture": "tree-10",
        "journey": "install-g-23-plugins-replay",
        "rtt_ms": 0.0,
        "cpu_p50_s": 1.0,
        "error": "",
        "traffic": {},
        "samples": [{"replay": replay, **({"recording": recording} if recording else {})}],
    }
    path = root / f"shard-{shard}" / "runs" / f"{side}-00" / "journeys-r.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"results": [record]}), encoding="utf-8")


def test_the_report_counts_fast_path_outcomes_per_side(tmp_path, capsys) -> None:
    for shard, outcome in ((1, "hit"), (2, "hit"), (3, "miss (inputs changed: env), recorded")):
        _traced(tmp_path, "base", shard, "")
        _traced(tmp_path, "new", shard, outcome)

    rc = ci_bench.main(["report", str(tmp_path), "--shards", "3", "--pairs", "1"])
    out = capsys.readouterr().out

    assert rc == 0
    assert out.rstrip().endswith(
        "| tree-10 | install-g-23-plugins-replay | untraced: 3/3 samples "
        "| hit: 2; miss (inputs changed: env), recorded: 1 |"
    )


def test_a_traced_journey_that_never_engaged_reports_untraced(tmp_path, capsys) -> None:
    for side in ci_bench.SIDES:
        _traced(tmp_path, side, 1, "")

    rc = ci_bench.main(["report", str(tmp_path), "--shards", "1", "--pairs", "1"])
    out = capsys.readouterr().out

    assert rc == 0
    assert out.rstrip().endswith(
        "| tree-10 | install-g-23-plugins-replay | untraced: 1/1 samples | untraced: 1/1 samples |"
    )


def test_the_report_names_why_the_recording_run_wrote_no_record(tmp_path, capsys) -> None:
    for shard in (1, 2):
        _traced(tmp_path, "base", shard, "", recording="untraced")
        _traced(
            tmp_path, "new", shard, "miss (no record)", recording="no record (home not private)"
        )

    rc = ci_bench.main(["report", str(tmp_path), "--shards", "2", "--pairs", "1"])
    out = capsys.readouterr().out

    assert rc == 0
    assert out.rstrip().endswith(
        "| tree-10 | install-g-23-plugins-replay "
        "| recording run: untraced: 2; untraced: 2/2 samples "
        "| miss (no record): 2; recording run: no record (home not private): 2 |"
    )


def test_a_report_without_fast_path_traces_has_no_engagement_table(tmp_path, capsys) -> None:
    for side in ci_bench.SIDES:
        _traced(tmp_path, side, 1, "", traced=False)

    ci_bench.main(["report", str(tmp_path), "--shards", "1", "--pairs", "1"])
    out = capsys.readouterr().out

    assert "engagement" not in out


def test_the_churned_replay_setup_changes_the_home_after_recording(tmp_path) -> None:
    ctx = _SetupCtx(tmp_path)

    journeys._setup_plugins_replay_churned(ctx, journeys._home_churn)

    home = tmp_path / "home"
    assert ctx.calls == [("checked", 9), ("checked", 14), ("timed", 23)]
    assert (home / ".claude.json").read_text(encoding="utf-8") == '{"numStartups": 2}'
    session = home / ".claude" / "projects" / "p" / "session.jsonl"
    assert session.read_text(encoding="utf-8").count("turn") == 2
    assert (home / ".lesshst").is_file()


def test_the_churned_replay_records_before_the_churn_and_times_after_it(tmp_path) -> None:
    ctx = _SetupCtx(tmp_path)

    journeys._setup_plugins_replay_churned(ctx, journeys._home_churn)

    home = tmp_path / "home"
    session = home / ".claude" / "projects" / "p" / "session.jsonl"
    assert ctx.recorded_home == (1, False)  # the recording run saw the pre-churn home
    assert session.read_text(encoding="utf-8").count("turn") == 2  # the timed run: turn 2
    assert (home / ".lesshst").exists()  # and the new home entry
