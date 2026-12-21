"""A FIFO where a non-hook writer deploys is refused with a remedy that converges (#7338).

PROMISE: P-LAW-filesystem.regular_files_only -- the deployment snapshot judges every
path a writer records with one lstat and refuses a FIFO before any writer opens it, so
install exits non-zero without hanging, names the path and the next step, and changes
nothing on disk.
PROMISE: every printed hint runs as printed to its stated outcome -- the remedy
(remove the FIFO), then the printed 'apm install', ends with 'apm audit --ci' at rc 0.
CELL: OP={audit,install} PRIM={instruction file, instruction folder, mcp config}
      SCOPE=project TGT=claude FTYPE=fifo POLICY=APM_POLICY_SOURCE enforcement=block
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import write
from tests.integration.test_hook_config_special_file_lifecycle import _full_state, _world
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs os.mkfifo"),
    pytest.mark.promise("P-LAW-filesystem.regular_files_only", "P-INV-I7", "P-INV-I8"),
]

_RULE = ".claude/rules/r.md"
_HANG_SECONDS = 20
_REMEDY = "Replace it with a regular file or remove it, then run 'apm install'"
_NOT_REGULAR = "is not a regular file (a FIFO, socket, device or directory), so it was not read."
# Enforcement on: a blocking org policy (denying an unrelated package) every run is under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


def _said(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _printed_apm_commands(text: str) -> list[list[str]]:
    """The commands the output tells the user to run ("Run 'apm ...'"), verbatim."""
    found = []
    for chunk in re.split(r"\b[Rr]un '", text)[1:]:
        command = chunk.split("'", 1)[0]
        if command.startswith("apm "):
            found.append(shlex.split(command)[1:])
    return found


def _project(tmp_path: Path, apm_binary_path: Path, *, mcp: bool = False):
    """A project under a blocking policy whose local package deploys one Claude rule."""
    world = _world(tmp_path, apm_binary_path)
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    world.env["APM_POLICY_SOURCE"] = str(policy)
    package = world.project / "pkg"
    write(package / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    write(
        package / ".apm" / "instructions" / "r.instructions.md",
        '---\napplyTo: "**/*.py"\ndescription: r\n---\nrule\n',
    )
    manifest: dict = {
        "name": "proj",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["./pkg"]},
    }
    if mcp:
        manifest["dependencies"]["mcp"] = [
            {"name": "probe-srv", "registry": False, "transport": "stdio", "command": "probe"}
        ]
    dump_yaml(manifest, world.project / "apm.yml")
    (world.project / ".claude").mkdir(exist_ok=True)
    return world


def _install_under_policy(world, expect: int | None = 0):
    result = world.apm("install", expect=expect)
    assert "enforcement=block" in _said(result), _said(result)
    return result


def _remedy_converges(world, fifo: Path) -> None:
    """The printed remedy: remove the FIFO, run the printed 'apm install'; audit is clean."""
    fifo.unlink()
    _install_under_policy(world)
    audit = world.apm("audit", "--ci", expect=None)
    assert audit.returncode == 0, _said(audit)


def test_a_fifo_at_a_deployed_rule_is_refused_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _project(tmp_path, apm_binary_path)
    _install_under_policy(world)
    rule = world.project / _RULE
    assert stat.S_ISREG(rule.lstat().st_mode), "the rule was not deployed"
    rule.unlink()
    os.mkfifo(rule)

    audit = world.apm("audit", "--ci", expect=None)
    assert audit.returncode != 0, _said(audit)
    assert ["install"] in _printed_apm_commands(audit.stdout + audit.stderr), _said(audit)

    before = _full_state(world.project)
    refused = _install_under_policy(world, expect=None)  # the printed command, verbatim
    said = _said(refused)
    assert refused.returncode == 1, said
    assert f"Refusing to install: {_RULE} {_NOT_REGULAR} {_REMEDY}" in said, said
    assert said.count(_REMEDY) == 1, said
    assert "Refusing to compile" not in said and "named pipe" not in said, said
    assert _full_state(world.project) == before
    assert stat.S_ISFIFO(rule.lstat().st_mode)

    _remedy_converges(world, rule)


def test_a_fifo_where_install_creates_a_folder_is_refused_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Before #7338 the snapshot skipped an existing path it was asked to keep as a new
    folder; now a FIFO there is refused by name before the folder is made."""
    world = _project(tmp_path, apm_binary_path)
    folder = world.project / ".claude" / "rules"
    os.mkfifo(folder)

    before = _full_state(world.project)
    refused = _install_under_policy(world, expect=None)
    said = _said(refused)
    assert refused.returncode == 1, said
    assert f"Refusing to install: .claude/rules {_NOT_REGULAR} {_REMEDY}" in said, said
    assert said.count(_REMEDY) == 1, said
    assert _full_state(world.project) == before
    assert stat.S_ISFIFO(folder.lstat().st_mode)

    _remedy_converges(world, folder)
    assert (world.project / _RULE).is_file()


@pytest.mark.xfail(
    strict=True,
    reason="#7290: every MCP adapter reads its config before the write reaches the snapshot, "
    "so a FIFO there blocks the read; #7294 (closes #7290) guards that read",
)
def test_a_fifo_at_an_mcp_config_is_refused_without_hanging(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _project(tmp_path, apm_binary_path, mcp=True)
    # A hang is the known failure: bound each run tighter so the smoke gate does not wait it out.
    world.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=_HANG_SECONDS)
    _install_under_policy(world)
    config = world.project / ".mcp.json"
    assert config.is_file(), "the MCP config was not written"
    config.unlink()
    os.mkfifo(config)

    refused = _install_under_policy(world, expect=None)  # a hang fails at the runner timeout
    said = _said(refused)
    assert refused.returncode == 1, said
    assert ".mcp.json" in said and "Replace it with a regular file or remove it" in said, said
    assert stat.S_ISFIFO(config.lstat().st_mode)

    _remedy_converges(world, config)
