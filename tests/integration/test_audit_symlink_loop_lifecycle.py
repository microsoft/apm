"""Installed-CLI contract: ``apm audit --ci`` never aborts on a symlink loop (#6472).

``apm_modules`` is a folder users and tools sometimes replace with a link. When it
is a link to itself, ``Path.resolve`` raises RuntimeError on Python 3.12 and
returns the looping path on 3.13+; either way audit must render its report instead
of stopping with ``Error: Symlink loop`` or skipping the package silently.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-list.audit_is_the_gate"),
]


def _rows(output: str) -> dict[str, tuple[str, str]]:
    """The audit table's rows: check name -> (status, message)."""
    rows = {}
    for line in output.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) > 3 and cells[1].startswith("[") and cells[2]:
            rows[cells[2]] = (cells[1], cells[3])
    return rows


def _check_names(output: str) -> list[str]:
    """The check names of the audit table's rows, in order."""
    return list(_rows(output))


# A target that carries hooks, so the hook-path check has a package to withhold
# (registry-derived: Windsurf, the earlier pick, carries no hooks since #6694).
_HOOK_TARGET = sorted(_MERGE_HOOK_TARGETS)[0]
_HOOK_ROW = (
    "[x]",
    "1 withheld package(s) whose hook paths cannot be checked -- fix the reported read "
    "error or directory location, then run 'apm audit --ci' to check the withheld "
    "package's hook paths again",
)


def _installed(tmp_path: Path, apm_binary_path: Path, name: str):
    """alpha, with a local dependency ``./pkg`` installed under ``apm_modules``."""
    isolated = IsolatedApmEnvironment.create(tmp_path / name, base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    instructions = project / "pkg" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "a.instructions.md").write_text("---\napplyTo: '**'\n---\nx\n", "utf-8")
    dump_yaml({"name": "pkg", "version": "1.0.0"}, project / "pkg" / "apm.yml")
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": [_HOOK_TARGET],
            "dependencies": {"apm": ["./pkg"]},
        },
        project / "apm.yml",
    )

    def run(*args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=project,
            env=isolated.subprocess_env(overrides={"COLUMNS": "250"}),
            scenario_id="audit-symlink-loop",
        )

    installed = run("install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    return isolated, project, run


def _make_loop(isolated: IsolatedApmEnvironment, project: Path, shape: str) -> Path:
    """Replace ``apm_modules`` or the package entry with a loop; return the looping path."""
    modules = project / "apm_modules"
    entry = modules / "_local" / "pkg"
    looping = modules if shape == "modules" else entry
    shutil.rmtree(looping)
    try:
        if shape in ("modules", "entry-self"):
            looping.symlink_to(looping, target_is_directory=True)
        elif shape == "entry-two-cycle":
            looping.symlink_to(modules / "_local" / "b", target_is_directory=True)
            (modules / "_local" / "b").symlink_to(looping, target_is_directory=True)
        else:
            outside = isolated.root / "outside"
            outside.mkdir()
            looping.symlink_to(outside / "x", target_is_directory=True)
            (outside / "x").symlink_to(looping, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")
    return looping


@pytest.mark.parametrize("mode", ["ci", "plain"])
@pytest.mark.parametrize("shape", ["modules", "entry-self", "entry-two-cycle", "entry-outside"])
def test_audit_renders_its_report_when_a_package_path_is_a_symlink_loop(
    tmp_path: Path, apm_binary_path: Path, shape: str, mode: str
) -> None:
    """``apm_modules`` or a package entry is replaced by a loop (a self-link, a 2-cycle,
    or a cycle through a folder outside the project): ``apm audit --ci`` and plain
    ``apm audit`` both render their report with the loop as a finding, never stop on
    it, and leave the links and the lock as they were."""
    isolated, project, run = _installed(tmp_path, apm_binary_path, f"{shape}-{mode}")
    looping = _make_loop(isolated, project, shape)
    lock_before = (project / "apm.lock.yaml").read_bytes()

    args = ("audit", "--ci", "--no-policy", "--no-fail-fast") if mode == "ci" else ("audit",)
    audit = run(*args)

    output = audit.stdout + audit.stderr
    assert "Traceback" not in output, output
    assert [line for line in output.splitlines() if line.startswith("Error:")] == [], output
    assert "outside the allowed base" not in output, output
    if mode == "ci":
        assert audit.returncode == 1, output
        rows = _rows(output)
        assert _check_names(output)[:2] == ["lockfile-exists", "ref-consistency"], output
        assert rows["hook-approval-pins"] == _HOOK_ROW, output
        assert rows["drift"][0] == "[x]", output
    else:
        assert audit.returncode == 0, output
        assert [line for line in output.splitlines() if "drift check could not run" in line] == [
            f"[!] drift check could not run: drift replay failed: Path '{looping}' is a symlink loop"
        ], output
    assert looping.is_symlink()
    assert (project / "apm.lock.yaml").read_bytes() == lock_before


@pytest.mark.parametrize("mode", ["ci", "plain"])
def test_audit_of_a_normal_apm_modules_is_unchanged(
    tmp_path: Path, apm_binary_path: Path, mode: str
) -> None:
    """Control: the installed folder audits clean in both modes."""
    _, project, run = _installed(tmp_path, apm_binary_path, f"control-{mode}")
    args = ("audit", "--ci", "--no-policy", "--no-fail-fast") if mode == "ci" else ("audit",)

    audit = run(*args)

    output = audit.stdout + audit.stderr
    assert audit.returncode == 0, output
    assert "symlink loop" not in output, output
    assert (project / "apm_modules" / "_local" / "pkg").is_dir()


def test_install_with_a_looping_apm_modules_ends_in_a_clear_refusal(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``apm_modules`` replaced by a link to itself: install refuses with a clear
    ``[x]`` error and a non-zero exit, never a traceback, and leaves the link."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "install", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    instructions = project / "pkg" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "a.instructions.md").write_text("---\napplyTo: '**'\n---\nx\n", "utf-8")
    dump_yaml({"name": "pkg", "version": "1.0.0"}, project / "pkg" / "apm.yml")
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": [_HOOK_TARGET],
            "dependencies": {"apm": ["./pkg"]},
        },
        project / "apm.yml",
    )
    link = project / "apm_modules"
    try:
        link.symlink_to(link)
    except OSError:
        pytest.skip("symbolic links are not available")

    installed = runner.run(
        ("install", "--no-policy"),
        cwd=project,
        env=isolated.subprocess_env(),
        scenario_id="install-symlink-loop",
    )

    output = installed.stdout + installed.stderr
    assert installed.returncode != 0, output
    assert "Traceback" not in output, output
    assert "Symlink loop" not in output, output
    assert [line for line in output.splitlines() if line.startswith("[x] Failed to install")], (
        output
    )
    assert link.is_symlink() and os.readlink(link) == str(link)
    assert not (project / "apm.lock.yaml").exists()
