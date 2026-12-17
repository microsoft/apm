"""A failed install or update keeps the apm.yml edit the user saved while it ran (#6664).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- a recovery restores
only bytes the failed command itself wrote; bytes the user wrote meanwhile stay
(source: tests/fixtures/lifecycle_bug_ledger/bugs/6664.json).

CELL: OP={install <package>, update (revision pin)} SRC=git SCOPE=project
GATE=user-saves-apm.yml-mid-run FAILURE=lockfile commit. Owner: the manifest
commit point, ``apm_cli.install.manifest_journal.rollback_manifest``.

The seam saves the user's bytes over apm.yml when the integrate phase starts
(after resolve, after the command wrote apm.yml), then fails the lockfile commit,
so the command rolls back with the user's save on disk.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.seam import (
    _FAILURE,
    _PREAMBLE,
    _env,
    _run,
    build,
    candidate_command,
    differences,
    require_setup,
    snapshot,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam world"),
]

# After resolve and after the command wrote apm.yml, before anything is deployed.
_EDIT_PHASE = "apm_cli.install.transaction:InstallTransaction.journal_deploy_writes:before"
_USER_LINE = b"# my own note, saved while apm ran\n"


@pytest.mark.parametrize("scenario", ["install-package", "update-revision-pin"])
def test_a_failed_command_keeps_the_apm_yml_edit_the_user_saved_while_it_ran(
    tmp_path: Path, scenario: str
) -> None:
    command = candidate_command()
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_PREAMBLE, encoding="utf-8")
    log = tmp_path / "hits.log"
    world = build(tmp_path / "world", scenario)
    manifest = world.project / "apm.yml"
    with world.sel.serve() as served:
        env = _env(world, served)
        require_setup(world.setup, [_run(command, world, args, env) for args in world.setup])
        pre = snapshot(world.roots)
        user_bytes = manifest.read_bytes() + _USER_LINE
        saved = tmp_path / "user-apm.yml"
        saved.write_bytes(user_bytes)
        faulted = {
            **env,
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_FAIL_PHASE": _FAILURE,
            "APM_TEST_EDIT_PHASE": _EDIT_PHASE,
            "APM_TEST_EDIT_FROM": str(saved),
            "APM_TEST_EDIT_PATH": str(manifest),
            "APM_TEST_KILL_LOG": str(log),
        }
        why = "the seam fails the lockfile commit by design; the test asserts the failure"
        failed = _run(command, world, world.command, faulted, why=why)
        after = snapshot(world.roots)

    text = failed.stdout + failed.stderr
    hits = log.read_text(encoding="ascii") if log.is_file() else ""
    assert f"edit {_EDIT_PHASE}" in hits and f"fail {_FAILURE}" in hits, (hits, text)
    assert failed.returncode != 0, text
    # The decisive oracle: the user's save survives the rollback, byte for byte.
    assert manifest.read_bytes() == user_bytes, text
    # Nothing else moved: the lockfile and every deployed file are the pre-state.
    root = world.root
    assert differences(pre, root, after, root) == ["differs: project/apm.yml"], text
    # The kept save is named exactly once, never claimed as restored.
    assert "apm.yml restored to its previous state" not in text, text
    assert text.count("changed while this command ran") == 1, text
    assert all(ord(ch) < 128 for ch in text), text
