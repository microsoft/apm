"""The seed-replay rows and verdicts (scripts/seed_replay.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "seed_replay.py"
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


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "seeds.json"
    path.write_text(json.dumps({"seeds": rows}), encoding="utf-8")
    return path


def test_the_committed_seed_rows_load() -> None:
    module = _module()
    seeds = module.load_seeds(module.DEFAULT_SEEDS)
    assert len({seed.id for seed in seeds}) == len(seeds)


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        ({**_ROW, "pre_fix": ""}, "misses pre_fix"),
        ({**_ROW, "cells": ["tests/x.py"]}, "pytest node ids"),
        ({**_ROW, "cells": []}, "needs its law/oracle cells"),
        ({**_ROW, "status": "maybe"}, "is not blocking"),
        ({**_ROW, "status": "dry-run"}, "carrier: legacy"),
        ({**_ROW, "status": "reference-only", "cells": []}, "names why it cannot be replayed"),
        ({**_ROW, "fires": ""}, "declares the check that must fire"),
        ({**_ROW, "overlay": "both"}, "overlay 'both'"),
        ({**_ROW, "overlay": "tests"}, "planted defect"),
    ],
)
def test_a_malformed_row_is_refused(tmp_path: Path, row: dict, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        _module().load_seeds(_write(tmp_path, [row]))


def test_duplicate_seed_ids_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate seed ids: s1"):
        _module().load_seeds(_write(tmp_path, [_ROW, _ROW]))


def test_the_child_environment_drops_every_git_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/etc/elsewhere")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "someone")
    env = _module().scrubbed_env(tmp_path)
    assert not [name for name in env if name.startswith("GIT_")]
    assert env["HOME"] == str(tmp_path)


def test_a_row_waiting_for_a_sha_is_owed_and_never_replayed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Row 23 names its cell before its fix exists: --include-pending must list it as
    owed, not abort the whole replay on a fetch of 'TBD'."""
    module = _module()
    row = {**_ROW, "status": "pending-law:C", "fix": "TBD"}
    (seed,) = module.load_seeds(_write(tmp_path, [row]))
    assert module.select([seed], None, include_pending=True) == []
    assert capsys.readouterr().out == "s1: OWED (fix TBD)\n"
