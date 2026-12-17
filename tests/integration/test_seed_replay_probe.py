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


def _cell_run(tmp_path: Path, module, body: str, conftest: str = "") -> object:
    """Run one planted cell under the real probe plugin and read its record."""
    tmp_path = tmp_path / f"run{len(list(tmp_path.iterdir()))}"
    tmp_path.mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    promise\n", "ascii")
    (tmp_path / "test_cell.py").write_text(textwrap.dedent(body), "ascii")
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
            "test_cell.py::test_cell",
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
    return module.Run.from_report(done.returncode, data)


_FIRES_A = """
import pytest

@pytest.mark.promise("P-LAW-a")
def test_cell():
    assert 1 == 2, "law A broke"
"""
_FIRES_B = _FIRES_A.replace("law A", "law B")
_CELL = ("test_cell.py::test_cell",)


def test_the_declared_check_firing_is_red_and_recorded(tmp_path: Path) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    leg = module.red_leg(seed, "pre", "a", _cell_run(tmp_path, module, _FIRES_A))
    assert (leg.ok, leg.why) == (True, "RED")
    assert leg.fired["nodeid"] == _CELL[0] and leg.fired["when"] == "call"
    assert leg.fired["markers"] == ["promise('P-LAW-a')"]
    assert leg.fired["test_line"].endswith('assert 1 == 2, "law A broke"')


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (_FIRES_B, "WRONG CHECK ('law A' did not fire)"),
        ("def test_cell(:\n    pass\n", "NO RED (collection or usage error, rc 4)"),
        (
            "import pytest\n@pytest.fixture\ndef broken():\n    raise OSError('law A')\n"
            "def test_cell(broken):\n    pass\n",
            "NO RED (failed outside a cell's call)",
        ),
        ("def test_cell():\n    pass\n", "MISSED (green)"),
    ],
    ids=["wrong-law", "collection-error", "setup-error", "green-before-fix"],
)
def test_a_planted_bad_red_is_refused(tmp_path: Path, body: str, why: str) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    run = _cell_run(tmp_path, module, body)
    leg = module.red_leg(seed, "pre", "a", run)
    assert (leg.ok, leg.why) == (False, why)
    outcome = module.Outcome(seed, (leg, module.Leg("post", "b", True, "GREEN")))
    assert outcome.verdict == f"REFUSED at pre: {why}"


def test_a_planted_red_at_the_fix_is_refused(tmp_path: Path) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL})
    run = _cell_run(tmp_path, module, _FIRES_A)
    leg = module.green_leg(seed, "post", "b", run)
    assert (leg.ok, leg.why) == (False, "BROKEN (red, rc 1)")
    outcome = module.Outcome(seed, (module.Leg("pre", "a", True, "RED"), leg))
    assert outcome.verdict == "REFUSED at post: BROKEN (red, rc 1)"


def test_an_old_oracle_that_already_fires_gives_no_false_credit(tmp_path: Path) -> None:
    module = _module()
    seed = module.Seed(**{**_ROW, "cells": _CELL, "overlay": "tests", "plant": "p.patch"})
    fired = module.false_credit_leg(seed, "old", "a", _cell_run(tmp_path, module, _FIRES_A))
    assert (fired.ok, fired.why) == (False, "NO FALSE CREDIT (the old oracle already fires)")
    silent = module.false_credit_leg(seed, "old", "a", _cell_run(tmp_path, module, _FIRES_B))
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
    run = _cell_run(tmp_path, module, "def test_cell():\n    pass\n", _CRASHING_RECEIPTS)
    leg = module.green_leg(seed, "post", "b", run)
    assert (leg.ok, leg.why) == (True, "GREEN")
