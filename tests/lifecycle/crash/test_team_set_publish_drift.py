"""A targets remove whose apm.yml changed under it (#6998, QL ruling R with a fence).

The removal stages apm.yml and publishes it with the lockfile commit. A save made in
between that leaves ``targets:`` alone keeps the save and lands the removal (the edit
cells in test_edit_points.py). A save that changes ``targets:``, or leaves apm.yml
unparseable, refuses: exit 1, the user's bytes as saved, the lockfile unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.lifecycle.crash.edit_points import TEAM_SET_WRITE
from tests.lifecycle.crash.seam import (
    _PREAMBLE,
    _env,
    _run,
    build,
    require_setup,
)
from tests.utils.apm_launcher import apm_command

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_keeps_concurrent_user_edit"),
]


def _remove_under_a_save(tmp_path: Path, save: Callable[[bytes], bytes]):
    """Run the last-harness removal with *save* applied to apm.yml before it publishes."""
    command = apm_command(instrumented=True)
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_PREAMBLE, encoding="utf-8")
    log = tmp_path / "hits.log"
    world = build(tmp_path / "w", "targets-remove")
    manifest = world.project / "apm.yml"
    lock = world.project / "apm.lock.yaml"
    with world.sel.serve() as served:
        env = _env(world, served)
        require_setup(world.setup, [_run(command, world, args, env) for args in world.setup])
        saved = save(manifest.read_bytes())
        source = tmp_path / "saved.yml"
        source.write_bytes(saved)
        locked = lock.read_bytes()
        armed = {
            **env,
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_EDIT_PHASE": f"{TEAM_SET_WRITE}:before",
            "APM_TEST_EDIT_PATH": str(manifest),
            "APM_TEST_EDIT_FROM": str(source),
            "APM_TEST_KILL_LOG": str(log),
        }
        result = _run(command, world, world.command, armed)
    hits = log.read_text(encoding="ascii").splitlines() if log.is_file() else []
    return result, saved, manifest.read_bytes(), locked, lock.read_bytes(), hits


def _readd_targets(text: bytes) -> bytes:
    """The user's save re-adds a harness to ``targets:`` (any change to the list)."""
    lines = text.decode("utf-8").splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if line.startswith("targets:"))
    return "".join([*lines[:at], "targets: [claude, cursor]\n", *lines[at + 1 :]]).encode()


@pytest.mark.parametrize(
    "save",
    [
        pytest.param(_readd_targets, id="targets-touched"),
        pytest.param(lambda text: text + b"targets: [unclosed\n", id="unparseable"),
    ],
)
def test_a_save_that_the_removal_cannot_apply_over_refuses_and_keeps_it(
    tmp_path: Path, save: Callable[[bytes], bytes]
) -> None:
    result, saved, after, locked, relocked, hits = _remove_under_a_save(tmp_path, save)

    output = result.stdout + result.stderr
    assert f"edit {TEAM_SET_WRITE}:before" in hits, output[-600:]
    assert result.returncode == 1, output[-600:]
    assert "changed while" in output, output[-600:]
    assert "Run 'apm targets remove" in output, output[-600:]
    assert after == saved
    assert relocked == locked


def test_control_a_save_off_targets_keeps_it_and_lands_the_removal(tmp_path: Path) -> None:
    def note(text: bytes) -> bytes:
        return text + b"# the user's note\n"

    result, _saved, after, locked, relocked, hits = _remove_under_a_save(tmp_path, note)

    output = result.stdout + result.stderr
    assert f"edit {TEAM_SET_WRITE}:before" in hits, output[-600:]
    assert result.returncode == 0, output[-600:]
    assert output.count("Kept your apm.yml changes:") == 1
    assert after.count(b"# the user's note\n") == 1
    assert b"targets: []" in after
    assert relocked != locked
