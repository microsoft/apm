"""The bench harness hands a Python apm one env across setup and timed runs (#7114)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.benchmarks import journeys

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]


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
        fixture=journeys.Fixture(name="f", template=Path("."), roots=(".",)),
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
