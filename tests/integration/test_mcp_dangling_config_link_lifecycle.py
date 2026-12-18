"""Installed-CLI contracts for a dangling symlink at an MCP config path (#6265).

A runtime's MCP config path that is a symlink to a missing target is not an
absent config: APM keeps its write receipt for that config, refuses to write
through the link with a visible message, and audit reports an entry behind it
as unreadable, never as stale.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

_SERVER = {
    "name": "notes",
    "registry": False,
    "transport": "http",
    "url": "http://127.0.0.1:8000/company",
}


def _receipted(isolated: IsolatedApmEnvironment) -> list[str]:
    """The server names this machine's MCP write receipts record."""
    names: list[str] = []
    for path in sorted(isolated.home.rglob("deployment-receipts/mcp/*.json")):
        names += [row["name"] for row in json.loads(path.read_text("utf-8")).get("writes", [])]
    return names


def _linked_project(tmp_path: Path, apm_binary_path: Path):
    """alpha installs ``notes`` for Cursor, then its config becomes a dangling link."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "dangling", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    project = isolated.work_root / "alpha"
    (project / ".cursor").mkdir(parents=True)
    dump_yaml(
        {
            "name": "alpha",
            "version": "1.0.0",
            "targets": ["cursor"],
            "dependencies": {"mcp": [_SERVER]},
        },
        project / "apm.yml",
    )

    def run(*args: str) -> CommandResult:
        return runner.run(
            args,
            cwd=project,
            env=isolated.subprocess_env(overrides={"COLUMNS": "250"}),
            scenario_id="mcp-dangling-config-link",
        )

    installed = run("install", "--no-policy")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert _receipted(isolated) == ["notes"]
    config = project / ".cursor" / "mcp.json"
    config.unlink()
    try:
        config.symlink_to(project / "gone.json")
    except OSError:
        pytest.skip("symbolic links are not available")
    return isolated, project, config, run


def test_a_dangling_config_link_keeps_the_receipt_and_install_refuses_visibly(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Following ``apm install`` while the link target is missing refuses visibly
    (exit 1, the existing no-write-through-symlinks warning) and keeps the write
    receipt, instead of forgetting it silently."""
    isolated, project, config, run = _linked_project(tmp_path, apm_binary_path)

    again = run("install", "--no-policy")

    output = again.stdout + again.stderr
    assert again.returncode == 1, output
    assert [
        line
        for line in output.splitlines()
        if line.startswith(f"[!] Skipped {config} -> {project / 'gone.json'}: ")
    ] == [
        f"[!] Skipped {config} -> {project / 'gone.json'}: APM does not write MCP config "
        "through symlinks. Replace the symlink or configure this server manually."
    ], output
    assert _receipted(isolated) == ["notes"]
    assert config.is_symlink() and not config.exists()


def test_an_undeclared_entry_behind_a_dangling_config_link_is_unreadable_not_stale(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """apm.yml stops declaring ``notes``; its config is a dangling link, so audit
    reports the entry as unreadable, not as gone from its config."""
    _, project, config, run = _linked_project(tmp_path, apm_binary_path)
    manifest = {"name": "alpha", "version": "1.0.0", "targets": ["cursor"]}
    dump_yaml({**manifest, "dependencies": {"mcp": []}}, project / "apm.yml")
    lock_before = (project / "apm.lock.yaml").read_bytes()

    audit = run("audit", "--ci", "--no-policy", "--no-fail-fast")

    output = audit.stdout + audit.stderr
    assert audit.returncode == 1, output
    assert [line for line in output.splitlines() if line.startswith("    - notes (cursor): ")] == [
        "    - notes (cursor): cannot read gone.json: its path is a broken or looping link, "
        "or cannot be read"
    ], output
    assert "no longer in its config" not in output, output
    assert (project / "apm.lock.yaml").read_bytes() == lock_before
    assert config.is_symlink()
