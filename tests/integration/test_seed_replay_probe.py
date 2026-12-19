"""Seed-replay mutation cells: planted bad rows run real pytest under the probe
(scripts/seed_replay_probe.py), and the runner refuses each one."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "seed_replay.py"
_ROW = {
    "id": "s1",
    "summary": "a defect",
    "seed_class": "data-loss",
    "law": "A",
    "status": "blocking",
    "pre_fix": "a" * 40,
    "fix": "b" * 40,
    "oracle_ref": "c" * 40,
    "cells": ["tests/x.py::test_y"],
    "fires": "law A",
}


def _module():
    spec = importlib.util.spec_from_file_location("seed_replay", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def _cell_run(tmp_path: Path, module, body: str, conftest: str = "") -> tuple:
    """Run one planted cell under the real probe plugin: its record, and the pytest
    process itself (its exit code is what the runner judges first)."""
    tmp_path = tmp_path / f"run{len(list(tmp_path.iterdir()))}"
    tmp_path.mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    promise\n", "ascii")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_cell.py").write_text(textwrap.dedent(body), "ascii")
    (tmp_path / "conftest.py").write_text(textwrap.dedent(conftest), "ascii")
    report = tmp_path / "report.json"
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            module.PROBE.stem,
            _CELL[0],
        ],
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(module.PROBE.parent),
            "PYTHONDONTWRITEBYTECODE": "1",
            "SEED_REPLAY_REPORT": str(report),
            "SEED_REPLAY_BLOCK": module._BLOCKED,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    data = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else None
    return module.Run.from_report(done.returncode, data), done


_FIRES_A = """
import pytest

@pytest.mark.promise("P-LAW-a")
def test_cell():
    assert 1 == 2, "law A broke"
"""
_FIRES_B = _FIRES_A.replace("law A", "law B")
_CELL = ("tests/test_cell.py::test_cell",)


def test_the_declared_check_firing_is_red_and_recorded(tmp_path: Path) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    run, done = _cell_run(tmp_path, module, _FIRES_A)
    assert done.returncode == 1, done.stdout
    leg = module.red_leg(seed, "pre", "a", run)
    assert (leg.ok, leg.why) == (True, "RED")
    assert leg.fired["nodeid"] == _CELL[0] and leg.fired["when"] == "call"
    assert leg.fired["markers"] == ["promise('P-LAW-a')"]
    assert leg.fired["test_line"].endswith('assert 1 == 2, "law A broke"')


@pytest.mark.parametrize(
    ("body", "why", "rc"),
    [
        (_FIRES_B, "WRONG CHECK ('law A' did not fire)", 1),
        ("def test_cell(:\n    pass\n", "NO RED (collection or usage error, rc 4)", 4),
        (
            "import pytest\n@pytest.fixture\ndef broken():\n    raise OSError('law A')\n"
            "def test_cell(broken):\n    pass\n",
            "NO RED (failed outside a cell's call)",
            1,
        ),
        ("def test_cell():\n    pass\n", "MISSED (green)", 0),
        (
            "def lookup_state():\n    raise KeyError('state')\n\n"
            "def test_cell():\n    assert lookup_state(), 'law A'\n",
            "NOT RED (KeyError raised before any check)",
            1,
        ),
        (
            "def test_cell():\n    raise KeyError('law A')\n",
            "NOT RED (KeyError raised before any check)",
            1,
        ),
        (
            "def test_cell():\n    assert 1 == 2, 'another check'  # law A\n",
            "WRONG CHECK ('law A' did not fire)",
            1,
        ),
    ],
    ids=[
        "wrong-law",
        "collection-error",
        "setup-error",
        "green-before-fix",
        "error-before-the-check",
        "law-text-in-a-non-assertion",
        "law-text-only-in-the-assertion-source",
    ],
)
def test_a_planted_bad_red_is_refused(tmp_path: Path, body: str, why: str, rc: int) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    run, done = _cell_run(tmp_path, module, body)
    assert done.returncode == rc, done.stdout
    leg = module.red_leg(seed, "pre", "a", run)
    assert (leg.ok, leg.why) == (False, why)
    outcome = module.Outcome(seed, (leg, module.Leg("post", "b", True, "GREEN")))
    assert outcome.verdict == f"REFUSED at pre: {why}"


def test_a_planted_red_at_the_fix_is_refused(tmp_path: Path) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    run, done = _cell_run(tmp_path, module, _FIRES_A)
    assert done.returncode == 1, done.stdout
    leg = module.green_leg(seed, "post", "b", run)
    assert (leg.ok, leg.why) == (False, "BROKEN (red, rc 1)")
    outcome = module.Outcome(seed, (module.Leg("pre", "a", True, "RED"), leg))
    assert outcome.verdict == "REFUSED at post: BROKEN (red, rc 1)"


def test_an_old_oracle_that_already_fires_gives_no_false_credit(tmp_path: Path) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL, "overlay": "tests", "plant": "p.patch"})
    run, done = _cell_run(tmp_path, module, _FIRES_A)
    assert done.returncode == 1, done.stdout
    fired = module.false_credit_leg(seed, "old", "a", run)
    assert (fired.ok, fired.why) == (False, "NO FALSE CREDIT (the old oracle already fires)")
    run, done = _cell_run(tmp_path, module, _FIRES_B)
    assert done.returncode == 1, done.stdout
    silent = module.false_credit_leg(seed, "old", "a", run)
    assert (silent.ok, silent.why) == (True, "FALSE CREDIT (declared check silent)")


_CRASHING_RECEIPTS = """
class _Receipts:
    def pytest_runtestloop(self, session):
        raise KeyError("HC-DEPLOY-01.commands|claude|project")


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("lifecycle-receipts"):
        config.pluginmanager.register(_Receipts(), "lifecycle-receipts")
"""


def test_the_receipts_session_plugin_never_preempts_the_cell(tmp_path: Path) -> None:
    """An oracle tree's receipts plugin that cannot read an older src's catalog
    crashes the session (rc 3) before any cell; the probe blocks it by name."""
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    run, done = _cell_run(tmp_path, module, "def test_cell():\n    pass\n", _CRASHING_RECEIPTS)
    assert done.returncode == 0, done.stdout
    leg = module.green_leg(seed, "post", "b", run)
    assert (leg.ok, leg.why) == (True, "GREEN")


_SCAFFOLD = """
CHECKED = [0]


def test_cell():
    assert [] == [], "the old oracle saw no mismatch"
    assert CHECKED[0] > 0, "the fresh virtual package was never compared"
"""


def _old_leg(tmp_path: Path, old_has) -> tuple:
    module = _module()
    row = {**_ROW, "cells": _CELL, "overlay": "tests", "plant": "p.patch", "fires": "law A"}
    run, done = _cell_run(tmp_path, module, _SCAFFOLD)
    return module.false_credit_leg(module.Seed(**row), "old", "a", run, old_has), done


def test_a_new_cell_scaffolding_guard_is_recorded_by_name_and_accepted(tmp_path: Path) -> None:
    """QL condition 1: the old leg's other failing guard is named, never dropped; a
    guard the old oracle lacks (row 17's CHECKED) is scaffolding of the new cell."""
    leg, done = _old_leg(tmp_path, lambda path, statement: False)
    assert done.returncode == 1, done.stdout
    assert (leg.ok, leg.why) == (True, "FALSE CREDIT (declared check silent)")
    (named,) = leg.guards
    assert named["nodeid"] == _CELL[0] and named["kind"] == "new-cell scaffolding"
    assert named["where"] == "tests/test_cell.py:7"
    assert named["statement"].startswith("assert CHECKED[0] > 0")
    assert named["message"] == "AssertionError: the fresh virtual package was never compared"


def test_an_old_oracle_guard_firing_on_the_plant_is_missed(tmp_path: Path) -> None:
    """QL condition 2: a failing guard the old oracle already had means the old
    oracle caught the plant: no false credit, verdict MISSED."""
    asked = []
    leg, done = _old_leg(tmp_path, lambda path, statement: asked.append(path) or True)
    assert done.returncode == 1, done.stdout
    assert (leg.ok, leg.why) == (
        False,
        "MISSED (an old-oracle guard fired on the plant: tests/test_cell.py:7)",
    )
    assert asked == ["tests/test_cell.py"]
    assert leg.guards[0]["kind"] == "old-oracle guard"


def test_the_old_tree_lookup_reads_the_statement_at_the_ref() -> None:
    has = _module().old_tree_has("HEAD")
    with open(SCRIPT, encoding="utf-8") as handle:
        on_disk = {line.strip() for line in handle}
    assert "from __future__ import annotations" in on_disk
    assert has("scripts/seed_replay.py", "from __future__ import annotations")
    assert not has("scripts/seed_replay.py", "assert CHECKED[0] > before")
    assert not has("scripts/no_such_file.py", "from __future__ import annotations")


_PARAMETRIZED = """
import pytest


@pytest.mark.parametrize("case", ["null", "empty"])
def test_cell(case):
    assert case == "{green}", "law A broke"
"""


def test_a_cell_named_without_params_is_judged_on_its_parametrized_cases(tmp_path: Path) -> None:
    """A row may name a parametrized test without ``[...]``: pytest reports each case
    under its own node id, and those cases are the cell (dry-07, dry-08)."""
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    red_run, red = _cell_run(tmp_path, module, _PARAMETRIZED.replace("{green}", "never"))
    assert red.returncode == 1, red.stdout
    leg = module.red_leg(seed, "pre", "a", red_run)
    assert (leg.ok, leg.why, leg.fired["nodeid"]) == (True, "RED", _CELL[0] + "[null]")
    body = _PARAMETRIZED.replace('assert case == "{green}"', "assert case")
    green_run, green = _cell_run(tmp_path, module, body)
    assert green.returncode == 0, green.stdout
    assert module.green_leg(seed, "post", "b", green_run).why == "GREEN"
