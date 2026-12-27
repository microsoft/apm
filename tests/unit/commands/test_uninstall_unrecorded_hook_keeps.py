"""Uninstall names a live hook file at a removed package's hook path the lock does not record.

The state: a package's hooks are denied, and a hook file at its hook path is
present while ``apm.lock.yaml`` holds no record of it (an earlier install
dropped the claim). Nothing proves APM wrote the file, so uninstall keeps it,
and says the hook in it still runs, once the package folder is gone.
"""

from __future__ import annotations

import json
import os
import pkgutil
import stat
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.utils.yaml_io import dump_yaml, load_yaml

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I3")]

_MARK = "echo hooky-kept-guard"
_HOOK_DIRS = {"copilot": ".github/hooks", "kiro": ".kiro/hooks"}
# chmod 0 does not hide a folder from root, and Windows ignores the mode bits.
_CHMOD_SKIP = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="chmod 0 does not make a folder unreadable on Windows or for root",
)


def _dropped_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str):
    """A denied package whose hook files are back on disk with no lock record."""
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

    isolated = IsolatedApmEnvironment.create(tmp_path / "iso", base_env={})
    for key in list(os.environ):
        monkeypatch.delenv(key)
    for key, value in isolated.subprocess_env(overrides={"COLUMNS": "300"}).items():
        monkeypatch.setenv(key, value)
    package = isolated.work_root / "hooky"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / ".apm" / "instructions").mkdir(parents=True)
    dump_yaml({"name": "hooky", "version": "1.0.0"}, package / "apm.yml")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": _MARK}]}
    (package / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}) + "\n", encoding="ascii"
    )
    (package / ".apm" / "instructions" / "a.instructions.md").write_text(
        "---\napplyTo: '**'\ndescription: a\n---\n# a\n", encoding="ascii"
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "0.1.0",
            "targets": [target],
            "dependencies": {"apm": ["../hooky"]},
            "executables": {"allow": {"../hooky": {"hooks": True}}},
        },
        project / "apm.yml",
    )
    monkeypatch.chdir(project)
    runner = CliRunner()

    def apm(*args: str) -> object:
        return runner.invoke(cli, list(args), catch_exceptions=False)

    assert apm("install", "--no-policy").exit_code == 0
    hooks = {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in (project / _HOOK_DIRS[target]).rglob("*")
        if path.is_file() and _MARK.encode() in path.read_bytes()
    }
    assert hooks, "positive control: the hook is live before the deny"
    assert apm("deny", "../hooky").exit_code == 0
    assert apm("install", "--no-policy").exit_code == 0
    for rel, data in hooks.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_bytes(data)
    return project, sorted(hooks), apm


def _kept_line(rel: str) -> str:
    return (
        f"Kept {rel}: APM has no record of who wrote this file (it may be yours), and any "
        f"hook in it still runs. If you do not want it to run, delete {rel}."
    )


@pytest.mark.parametrize("target", ["copilot", "kiro"])
def test_uninstall_names_a_kept_hook_file_the_lock_does_not_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, target)
    user_file = project / _HOOK_DIRS[target] / "mine.json"
    user_file.write_text('{"version": 1, "hooks": {}}\n', encoding="ascii")
    snapshot = {rel: (project / rel).read_bytes() for rel in hooks}

    result = apm("uninstall", "../hooky")

    said = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert {rel: (project / rel).read_bytes() for rel in hooks} == snapshot
    for rel in hooks:
        assert _kept_line(rel) in said, said
    assert "A later install writes it again" not in said, said
    assert "Dropped lock claim" not in said, said
    assert "mine.json" not in said, said
    assert user_file.read_text(encoding="ascii") == '{"version": 1, "hooks": {}}\n'


def test_uninstall_names_nothing_when_the_hook_file_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")
    for rel in hooks:
        (project / rel).unlink()

    result = apm("uninstall", "../hooky")

    assert result.exit_code == 0, result.output
    assert "APM has no record of who wrote" not in result.output, result.output


def test_a_later_failure_after_the_package_folder_is_gone_still_names_the_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry could no longer compute the paths, so the line prints on exit 1 too."""
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")

    with patch(
        "apm_cli.commands.uninstall.cli._cleanup_transitive_orphans",
        side_effect=OSError("disk went away"),
    ):
        result = apm("uninstall", "../hooky")

    said = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert not list((project / "apm_modules").rglob("hooky/apm.yml"))
    for rel in hooks:
        assert (project / rel).is_file()
        assert _kept_line(rel) in said, said


def test_a_part_way_delete_names_the_hook_and_the_retry_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")
    (folder,) = [p.parent for p in (project / "apm_modules").rglob("apm.yml")]
    real_rmdir = os.rmdir

    def held_rmdir(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)) == folder.name:
            raise PermissionError(13, "held", os.fspath(path))
        return real_rmdir(path, *args, **kwargs)

    with monkeypatch.context() as held:
        held.setattr(os, "rmdir", held_rmdir)
        failed = apm("uninstall", "../hooky")

    said = " ".join(failed.output.split())
    assert failed.exit_code == 1, failed.output
    assert folder.is_dir()
    assert not (folder / "apm.yml").exists()
    for rel in hooks:
        assert (project / rel).is_file()
        assert _kept_line(rel) in said, said

    retry = apm("uninstall", "../hooky")

    assert retry.exit_code == 0, retry.output
    assert not folder.exists()
    assert "Dropped lock claim" not in retry.output, retry.output
    for rel in hooks:
        assert (project / rel).is_file()


def test_an_uninstall_refused_before_any_change_names_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")
    lock = project / "apm.lock.yaml"
    elsewhere = tmp_path / "elsewhere.lock.yaml"
    lock.rename(elsewhere)
    lock.symlink_to(elsewhere)
    before = elsewhere.read_bytes()

    result = apm("uninstall", "../hooky")

    assert result.exit_code == 1, result.output
    assert "APM has no record of who wrote" not in result.output, result.output
    assert elsewhere.read_bytes() == before
    assert list((project / "apm_modules").rglob("apm.yml"))
    for rel in hooks:
        assert (project / rel).is_file()


# Each read the exit note makes, failing only for that note; the removal's own reads still work.
_SEAM_READS = {
    "apm.yml": (
        "apm_cli.models.apm_package.APMPackage.from_apm_yml",
        PermissionError(13, "denied"),
    ),
    "targets": (
        "apm_cli.integration.skill_layout.resolve_reintegration_targets",
        ValueError("bad"),
    ),
    "ownership": (
        "apm_cli.core.deployment_ledger.DeploymentLedgerCodec.legacy_deployed_file_claims",
        TypeError("bad record"),
    ),
}
# ``apm uninstall`` exit code measured on the release base for the dropped state.
_UNINSTALL_RC_DROPPED = 0
# ``apm uninstall`` exit code measured on the release base when a delete fails part-way.
_UNINSTALL_RC_PART_WAY = 1
_UNCHECKED = "cannot check its hook paths for files apm.lock.yaml does not record"
_UNCHECKED_ADVICE = (
    "A hook left there can still run. Check your tools' hook files yourself "
    "and remove any hook you do not want to run."
)


def _says_unchecked(said: str) -> None:
    assert _UNCHECKED in said, said
    assert _UNCHECKED_ADVICE in said, said
    assert "apm audit" not in said, said


def _failing_for_the_exit_note(target: str, error: Exception):
    original = pkgutil.resolve_name(target)

    def read(*args, **kwargs):
        if sys._getframe(1).f_code.co_filename.endswith(os.path.join("uninstall", "hook_keeps.py")):
            raise error
        return original(*args, **kwargs)

    return patch(target, read)


@pytest.mark.parametrize("read", sorted(_SEAM_READS))
def test_a_failed_read_for_the_exit_note_keeps_the_uninstall_and_says_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")

    with _failing_for_the_exit_note(*_SEAM_READS[read]):
        result = apm("uninstall", "../hooky")

    said = " ".join(result.output.split())
    assert result.exit_code == _UNINSTALL_RC_DROPPED, result.output
    _says_unchecked(said)
    assert not list((project / "apm_modules").rglob("apm.yml"))
    # The deny entry stays on a completed uninstall, as on the release base; only the dependency goes.
    assert "../hooky" not in load_yaml(project / "apm.yml")["dependencies"]["apm"]
    for rel in hooks:
        assert (project / rel).is_file()


def _held_package_rmdir(project: Path, monkeypatch: pytest.MonkeyPatch):
    """Fail the package folder's own rmdir, so the delete stops part-way."""
    (folder,) = [p.parent for p in (project / "apm_modules").rglob("apm.yml")]
    real_rmdir = os.rmdir

    def held_rmdir(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)) == folder.name:
            raise PermissionError(13, "held for the cell", os.fspath(path))
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", held_rmdir)


def test_a_removal_failure_keeps_its_exit_code_and_error_when_the_exit_note_read_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit note's failed read must not swallow or replace the removal's own failure."""
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")

    with monkeypatch.context() as held, _failing_for_the_exit_note(*_SEAM_READS["apm.yml"]):
        _held_package_rmdir(project, held)
        result = apm("uninstall", "../hooky")

    said = " ".join(result.output.split())
    assert result.exit_code == _UNINSTALL_RC_PART_WAY, result.output
    assert "held for the cell" in said, said
    assert "Traceback" not in result.output, result.output
    _says_unchecked(said)
    for rel in hooks:
        assert (project / rel).is_file()


def _hook_folder_unreadable_at_exit(project: Path):
    """Run the real exit note with the project's hook folder unreadable, then restore it."""
    target = "apm_cli.commands.uninstall.hook_keeps._print_unrecorded_hook_keeps"
    real_print = pkgutil.resolve_name(target)
    folder = project / _HOOK_DIRS["copilot"]

    def print_with_the_folder_unreadable(*args, **kwargs):
        folder.chmod(0)
        try:
            return real_print(*args, **kwargs)
        finally:
            folder.chmod(stat.S_IRWXU)

    return patch(target, print_with_the_folder_unreadable)


@_CHMOD_SKIP
def test_a_hook_folder_unreadable_at_exit_keeps_the_exit_code_and_says_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal completed; the exit note cannot look into the hook folder."""
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")

    with _hook_folder_unreadable_at_exit(project):
        result = apm("uninstall", "../hooky")

    said = " ".join(result.output.split())
    assert result.exit_code == _UNINSTALL_RC_DROPPED, result.output
    _says_unchecked(said)
    assert not list((project / "apm_modules").rglob("apm.yml"))
    for rel in hooks:
        assert (project / rel).is_file()


@_CHMOD_SKIP
def test_an_unreadable_hook_folder_at_exit_keeps_a_failed_removal_s_error_and_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit note runs while the removal failure unwinds and must not replace it."""
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "copilot")

    with monkeypatch.context() as held, _hook_folder_unreadable_at_exit(project):
        _held_package_rmdir(project, held)
        result = apm("uninstall", "../hooky")

    said = " ".join(result.output.split())
    assert result.exit_code == _UNINSTALL_RC_PART_WAY, result.output
    assert "held for the cell" in said, said
    assert "Traceback" not in result.output, result.output
    _says_unchecked(said)
    for rel in hooks:
        assert (project / rel).is_file()


# ``apm audit --ci`` exit codes measured on the release base for these two states.
_AUDIT_RC_DROPPED_KIRO = 0
_AUDIT_RC_UNREADABLE_KIRO = 0


def test_audit_ci_exit_code_on_a_kiro_project_in_the_dropped_state_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, hooks, apm = _dropped_state(tmp_path, monkeypatch, "kiro")

    result = apm("audit", "--ci", "--no-policy")

    assert result.exit_code == _AUDIT_RC_DROPPED_KIRO, result.output
    assert all((project / rel).is_file() for rel in hooks)


@_CHMOD_SKIP
def test_audit_ci_exit_code_with_an_unreadable_kiro_hook_source_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _hooks, apm = _dropped_state(tmp_path, monkeypatch, "kiro")
    (sources,) = [p for p in (project / "apm_modules").rglob(".apm/hooks") if p.is_dir()]
    sources.chmod(0)
    try:
        result = apm("audit", "--ci", "--no-policy")
    finally:
        sources.chmod(stat.S_IRWXU)

    assert result.exit_code == _AUDIT_RC_UNREADABLE_KIRO, result.output
