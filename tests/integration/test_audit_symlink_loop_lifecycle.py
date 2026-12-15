"""Installed-CLI contract: ``apm audit --ci`` never aborts on a symlink loop (#6472).

``apm_modules`` is a folder users and tools sometimes replace with a link. When it
is a link to itself, ``Path.resolve`` raises RuntimeError before Python 3.13 (an
OSError after), and audit must still render its report instead of stopping with
``Error: Symlink loop``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-list.audit_is_the_gate"),
]


def _check_names(output: str) -> list[str]:
    """The check names of the audit table's rows, in order."""
    names = []
    for line in output.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) > 3 and cells[1].startswith("[") and cells[2]:
            names.append(cells[2])
    return names


@pytest.mark.parametrize("modules", ["loop", "folder"])
def test_audit_renders_its_report_when_apm_modules_is_a_symlink_loop(
    tmp_path: Path, apm_binary_path: Path, modules: str
) -> None:
    """A local dependency is installed, then ``apm_modules`` is replaced by a link to
    itself: audit still reports every check and never stops on the loop. The control
    keeps the installed folder and passes."""
    isolated = IsolatedApmEnvironment.create(tmp_path / modules, base_env=dict(os.environ))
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
            "targets": ["windsurf"],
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
    link = project / "apm_modules"
    if modules == "loop":
        shutil.rmtree(link)
        try:
            link.symlink_to(link)
        except OSError:
            pytest.skip("symbolic links are not available")
    lock_before = (project / "apm.lock.yaml").read_bytes()

    audit = run("audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert "Symlink loop" not in output, output
    assert "Traceback" not in output, output
    assert _check_names(output)[:2] == ["lockfile-exists", "ref-consistency"], output
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    if modules == "folder":
        assert audit.returncode == 0, output
    else:
        assert link.is_symlink() and os.readlink(link) == str(link)
