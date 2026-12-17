"""A failed install or update keeps the apm.yml edit the user saved while it ran (#6664).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- a recovery restores
only bytes the failed command itself wrote; bytes the user wrote meanwhile stay
(source: tests/fixtures/lifecycle_bug_ledger/bugs/6664.json).

CELL: OP={install, install <package>, update (revision pin)} SRC=git SCOPE=project
GATE={user saves apm.yml mid-run, user re-points the apm.yml link, no edit}
FAILURE={lockfile commit, the apm.yml publish}. Owner: the manifest commit point,
``apm_cli.install.manifest_journal.rollback_manifest`` (``kept_user_save``).

The seam saves the user's bytes over apm.yml when the integrate phase starts
(after resolve, after the command wrote apm.yml), then fails the lockfile commit,
so the command rolls back with the user's save on disk. The ``before-write``
cell saves right before ``apm install <package>`` would publish apm.yml and
fails that publish: the command wrote nothing, so nothing may be restored.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.lifecycle.crash.seam import (
    _FAILURE,
    _PREAMBLE,
    _env,
    build,
    candidate_command,
    differences,
    require_setup,
    snapshot,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.lifecycle_evidence import expect_output_violation


def _run(command, world, args, env, *, why: str | None = None):
    """Run the installed apm (the candidate's console script) in *world*'s project."""
    runner = ApmLifecycleRunner(command, timeout_seconds=180, scenario_timeout_seconds=900)
    if why is None:
        return runner.run(args, cwd=world.project, env=env, scenario_id="manifest-save")
    with expect_output_violation("I8", reason=why):
        return runner.run(args, cwd=world.project, env=env, scenario_id="manifest-save")


pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam world"),
]

# After resolve and after the command wrote apm.yml, before anything is deployed.
_INTEGRATE = "apm_cli.install.transaction:InstallTransaction.journal_deploy_writes"
_PUBLISH = "apm_cli.install.manifest_journal:ManifestJournal.publish"
_USER_LINE = b"# my own note, saved while apm ran\n"
_RESTORED = "apm.yml restored to its previous state"


def _kept_lines(text: str) -> list[str]:
    """The [!] lines naming apm.yml as changed during the run and not restored (#6664 scope:
    one [!] naming apm.yml, saying the pre-command copy was not restored because the file
    changed while the command ran)."""
    return [
        line
        for line in text.splitlines()
        if line.lstrip().startswith("[!]")
        and "apm.yml" in line
        and "changed" in line
        and ("kept" in line or "not restored" in line)
    ]


def _fail(
    tmp_path: Path,
    scenario: str,
    edit: str | None,
    fail: str,
    *,
    relink: bool = False,
    rerun: bool = False,
):
    """Run *scenario* failing at *fail*; the user saves (or relinks) apm.yml at *edit*."""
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
        if relink:  # the user's apm.yml is a link to a file the user owns
            owned = world.project / "team.yml"
            owned.write_bytes(manifest.read_bytes())
            manifest.unlink()
            manifest.symlink_to("team.yml")
        pre = snapshot(world.roots)
        user_bytes = manifest.read_bytes() + _USER_LINE
        saved = tmp_path / "user-apm.yml"
        saved.write_bytes(user_bytes)
        faulted = {
            **env,
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_FAIL_PHASE": fail,
            "APM_TEST_KILL_LOG": str(log),
        }
        if edit is not None:
            faulted |= {
                "APM_TEST_EDIT_PHASE": f"{edit}:before",
                "APM_TEST_EDIT_PATH": str(manifest),
            }
            if relink:
                (world.project / "other.yml").write_bytes(user_bytes)
                faulted["APM_TEST_EDIT_LINK"] = "other.yml"
            else:
                faulted["APM_TEST_EDIT_FROM"] = str(saved)
        why = "the seam fails the command by design; the test asserts the failure"
        failed = _run(command, world, world.command, faulted, why=why)
        after = snapshot(world.roots)
        kept = manifest.read_bytes()
        # The printed remedy: check apm.yml, then run the command again.
        again = _run(command, world, world.command, env) if rerun else None
        rerun_manifest = manifest.read_bytes()
    text = failed.stdout + failed.stderr
    hits = log.read_text(encoding="ascii") if log.is_file() else ""
    assert f"fail {fail}" in hits, (hits, text)
    assert edit is None or f"edit {edit}:before" in hits, (hits, text)
    assert failed.returncode != 0, text
    assert all(ord(ch) < 128 for ch in text), text
    return world, kept, pre, after, user_bytes, text, (again, rerun_manifest)


@pytest.mark.parametrize(
    ("scenario", "edit", "fail"),
    [
        pytest.param("install", _INTEGRATE, _FAILURE, id="install"),
        pytest.param("install-package", _INTEGRATE, _FAILURE, id="install-package"),
        pytest.param("update-revision-pin", _INTEGRATE, _FAILURE, id="update-revision-pin"),
        pytest.param("install-package", _PUBLISH, _PUBLISH, id="install-package-before-write"),
    ],
)
def test_a_failed_command_keeps_the_apm_yml_edit_the_user_saved_while_it_ran(
    tmp_path: Path, scenario: str, edit: str, fail: str
) -> None:
    world, kept_bytes, pre, after, user_bytes, text, (rerun, rerun_manifest) = _fail(
        tmp_path, scenario, edit, fail, rerun=True
    )
    # The decisive oracle: the user's save survives the rollback, byte for byte.
    assert kept_bytes == user_bytes, text
    # Nothing else moved: the lockfile and every deployed file are the pre-state.
    assert differences(pre, world.root, after, world.root) == ["differs: project/apm.yml"], text
    # The kept save is named exactly once, as one [!] line, never claimed as restored.
    assert len(_kept_lines(text)) == 1, text
    assert _RESTORED not in text, text
    # Running the command again, as the line says, succeeds and keeps the user's line.
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert _USER_LINE in rerun_manifest, rerun.stdout + rerun.stderr


def test_a_failed_command_leaves_the_file_a_relinked_apm_yml_now_names(tmp_path: Path) -> None:
    """The user re-points the apm.yml link mid-run: neither file is written to."""
    world, _kept, pre, _after, user_bytes, text, _rerun = _fail(
        tmp_path, "install-package", _INTEGRATE, _FAILURE, relink=True
    )
    assert os.readlink(world.project / "apm.yml") == "other.yml", text
    assert (world.project / "other.yml").read_bytes() == user_bytes, text
    # The old link's file is never restored through a link that moved (#5707): its
    # pre-command bytes survive, in place or kept beside it as recovery data.
    kept = [p.read_bytes() for p in world.project.glob("apm-yml-before-install-*")]
    team = (world.project / "team.yml").read_bytes()
    assert pre["project/team.yml"] in [team, *kept], text
    assert _RESTORED not in text, text
    named = [line for line in text.splitlines() if "links to a different file" in line]
    assert len(named) == 1 and named[0].lstrip().startswith("[!]"), text
    assert not _kept_lines(text), text


def test_a_same_size_in_place_save_right_after_the_write_is_kept(tmp_path: Path) -> None:
    """The user rewrites apm.yml in place right after the command published it: same
    inode, same size, mtime put back (inside the mtime granularity). Only the bytes
    tell it from the command's write, and the save must still survive the rollback."""
    command = candidate_command()
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_PREAMBLE, encoding="utf-8")
    log, saved = tmp_path / "hits.log", tmp_path / "user-apm.yml"
    world = build(tmp_path / "world", "install-package")
    manifest = world.project / "apm.yml"
    with world.sel.serve() as served:
        env = _env(world, served)
        require_setup(world.setup, [_run(command, world, args, env) for args in world.setup])
        pre = snapshot(world.roots)
        faulted = {
            **env,
            "PYTHONPATH": os.pathsep.join([str(hook), env.get("PYTHONPATH", "")]),
            "APM_TEST_FAIL_PHASE": _FAILURE,
            "APM_TEST_EDIT_PHASE": f"{_PUBLISH}:after",
            "APM_TEST_EDIT_PATH": str(manifest),
            "APM_TEST_EDIT_INPLACE": "1",
            "APM_TEST_EDIT_FROM": str(saved),
            "APM_TEST_KILL_LOG": str(log),
        }
        why = "the seam fails the command by design; the test asserts the failure"
        failed = _run(command, world, world.command, faulted, why=why)
        after = snapshot(world.roots)
    text = failed.stdout + failed.stderr
    hits = log.read_text(encoding="ascii") if log.is_file() else ""
    assert f"edit {_PUBLISH}:after" in hits and f"fail {_FAILURE}" in hits, (hits, text)
    assert failed.returncode != 0, text
    assert manifest.read_bytes() == saved.read_bytes(), text
    assert differences(pre, world.root, after, world.root) == ["differs: project/apm.yml"], text
    assert len(_kept_lines(text)) == 1, text
    assert _RESTORED not in text, text


def test_a_failed_command_with_no_user_edit_restores_apm_yml(tmp_path: Path) -> None:
    """Control: with no edit, the rollback puts the pre-command apm.yml back, as today."""
    world, _manifest, pre, after, _user, text, _rerun = _fail(
        tmp_path, "install-package", None, _FAILURE
    )
    assert differences(pre, world.root, after, world.root) == [], text
    assert (world.project / "apm.yml").read_bytes() == pre["project/apm.yml"], text
    assert text.count(_RESTORED) == 1, text
    assert not _kept_lines(text), text
