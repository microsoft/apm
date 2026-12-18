"""The repeat no-op bench cell is scheduled only where it can replay, and converges once."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.benchmarks import journeys

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def _fixture(*roots: str) -> journeys.Fixture:
    return journeys.Fixture(name="f", template=Path("."), roots=roots)


def test_a_multi_root_fixture_never_schedules_the_replay_cell() -> None:
    wanted = ["install-noop", "install-noop-replay"]

    single = journeys._journeys_for(_fixture("."), 0, True, wanted, [])
    monorepo = journeys._journeys_for(_fixture("a", "b"), 0, True, wanted, [])

    assert single == wanted
    assert monorepo == ["install-noop"]


class _Ctx(journeys.Context):
    """The real ``checked`` over a scripted ``run``: (returncode, trace) per call."""

    def __init__(self, *results: tuple[int, str]) -> None:
        self.is_installed = False
        self.runs = 0
        self.results = list(results) or [(0, "recorded")] + [(0, "hit")] * 9

    def installed(self) -> None:
        self.is_installed = True

    def roots(self):
        return [Path(".")]

    def run(self, _argv, _root):
        code, outcome = self.results[self.runs]
        self.runs += 1
        trace = f"{journeys._REPLAY_LINE}{outcome}\n" if outcome else ""
        return SimpleNamespace(returncode=code, stdout="", stderr=trace + "boom\n")


def test_the_replay_setup_converges_once_per_journey() -> None:
    ctx = _Ctx()

    journeys._setup_replay(ctx)
    after_first = ctx.runs
    journeys._setup_replay(ctx)
    journeys._setup_replay(ctx)

    assert after_first == 2
    assert ctx.runs == after_first


@pytest.mark.parametrize("failing", [0, 1], ids=["first-no-op", "converging-no-op"])
def test_a_failed_warm_up_install_fails_the_cell(failing: int) -> None:
    """A nonzero warm-up never reads as an older CLI without the record."""
    results = [(0, "recorded"), (0, "hit")]
    results[failing] = (1, "")
    ctx = _Ctx(*results)

    with pytest.raises(RuntimeError, match=r"failed \(1\)"):
        journeys._setup_replay(ctx)


def test_the_frozen_noop_journey_reinstalls_an_installed_project_frozen() -> None:
    """install-frozen-noop: install #2 with --frozen (#4770), on every fixture."""
    journey = journeys.JOURNEYS["install-frozen-noop"]
    ctx = SimpleNamespace(roots=lambda: [Path(".")], project=Path("."))

    assert "install-frozen-noop" in journeys.ALL_JOURNEYS
    assert journey.setup is journeys.Context.installed
    assert journey.env == journeys._REPLAY_TRACE
    assert [argv for argv, _cwd in journey.steps(ctx)] == [["install", "--frozen"]]
    assert journeys._journeys_for(_fixture("a", "b"), 0, True, [journey.name], []) == [journey.name]


def test_setup_refuses_a_blank_trace_once_the_cli_recorded() -> None:
    """A CLI that printed record diagnostics converges only on a hit."""
    ctx = _Ctx((0, "recorded"), (0, ""), (0, ""), (0, ""))

    with pytest.raises(RuntimeError, match="did not converge"):
        journeys._setup_replay(ctx)


def test_a_cli_without_the_record_converges_on_a_blank_trace() -> None:
    ctx = _Ctx((0, ""), (0, ""))

    journeys._setup_replay(ctx)

    assert ctx.runs == 2
    assert ctx.replay_supported is False


@pytest.mark.parametrize(
    ("replay", "missed"),
    [
        ("hit", False),
        ("miss (expired), recorded", True),
        ("recorded", True),
        ("", True),
    ],
)
def test_a_timed_replay_that_reproves_fails_the_cell(replay: str, missed: bool) -> None:
    """Only all-hit timed samples count toward valid runs and CPU p50."""
    journey = journeys.JOURNEYS["install-noop-replay"]
    ctx = _Ctx()
    ctx.replay_supported = True
    sample = SimpleNamespace(replay=replay)

    assert bool(journeys._replay_miss(ctx, journey, sample)) is missed
    ctx.replay_supported = False
    assert journeys._replay_miss(ctx, journey, sample) == ""


def test_setup_and_timed_runs_hand_apm_one_pythonpath_under_counts(tmp_path: Path) -> None:
    """A Python apm's verdict record binds env:PYTHONPATH: the untimed setup run that
    records it and the timed run that must replay it see one PYTHONPATH, the counter
    hook's directory included (release perf pypi lane, build-release 50363613551)."""
    seen = tmp_path / "seen.txt"
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import os, sys\n"
        f"with open({str(seen)!r}, 'a') as f: f.write(os.environ.get('PYTHONPATH', '') + '\\n')\n",
        encoding="utf-8",
    )
    ctx = journeys.Context(
        fixture=_fixture("."),
        world=SimpleNamespace(env={"PATH": os.environ.get("PATH", "")}),
        apm=[sys.executable, str(probe)],
        work=tmp_path,
        spawn_log=tmp_path / "spawns.jsonl",
    )

    setup = ctx.run(["install"], tmp_path)
    timed = ctx.timed_run(["install"], tmp_path)

    assert setup.returncode == 0 and timed[0] == 0, (setup.stderr, timed[1])
    recorded, replayed = seen.read_text(encoding="utf-8").splitlines()
    assert recorded == replayed, (recorded, replayed)
    assert str(journeys.SPAWN_COUNTER_DIR) in replayed.split(os.pathsep), replayed
