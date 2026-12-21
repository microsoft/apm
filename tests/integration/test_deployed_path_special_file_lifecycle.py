"""A FIFO or socket where install writes is refused with one remedy that converges (#7338).

PROMISE: P-LAW-filesystem.regular_files_only -- install judges every path it writes
(a deployed file or folder, the MCP config) with one lstat and refuses a FIFO or socket
before opening it, so install exits 1 without hanging, names the path, its kind and the
next step, and changes nothing on disk.
PROMISE: every printed hint runs as printed to its stated outcome -- the remedy ("Move it
aside, then run '<argv>'", -g at user scope), then that argv verbatim, ends with
'apm audit --ci' at rc 0 (project) or a byte-stable second 'apm install -g' (user).
CELL: OP={audit,install} PRIM={instruction file, instruction folder, mcp config}
      SCOPE=project|user TGT=claude FTYPE=fifo|socket POLICY=enforcement=block
"""

from __future__ import annotations

import os
import re
import shlex
import socket
import stat
import sys
import time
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
_REMEDY = "Move it aside, then run 'apm install'"
_KIND = {"fifo": "a named pipe (FIFO)", "socket": "a socket"}
_MCP = [{"name": "probe-srv", "registry": False, "transport": "stdio", "command": "probe"}]
# Enforcement on: a blocking org policy (denying an unrelated package) every run is under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


def _not_regular(kind: str) -> str:
    return f"is {_KIND[kind]}, not a regular file, so it was not read."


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


def _special(path: Path, kind: str) -> socket.socket | None:
    """Make *path* a FIFO or a bound Unix socket (the caller closes the socket)."""
    if kind == "fifo":
        os.mkfifo(path)
        return None
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    here = os.getcwd()
    os.chdir(path.parent)  # a relative name: AF_UNIX paths are capped near 104 bytes
    try:
        server.bind(path.name)
    finally:
        os.chdir(here)
    return server


def _bounded(world, apm_binary_path: Path):
    """Every apm run times out at _HANG_SECONDS, so a blocking read fails, never waits."""
    world.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=_HANG_SECONDS)
    return world


def _project(tmp_path: Path, apm_binary_path: Path, *, mcp: bool = False):
    """A project under a blocking policy whose local package deploys one Claude rule."""
    world = _bounded(_world(tmp_path, apm_binary_path), apm_binary_path)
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
        manifest["dependencies"]["mcp"] = _MCP
    dump_yaml(manifest, world.project / "apm.yml")
    (world.project / ".claude").mkdir(exist_ok=True)
    return world


def _install_under_policy(world, *args: str, expect: int | None = 0, **kwargs):
    result = world.apm(*(args or ("install",)), expect=expect, **kwargs)
    assert "enforcement=block" in _said(result), _said(result)
    return result


def _move_aside_converges(world, special: Path, held, said: str) -> None:
    """The printed remedy, literally: move it aside, run the printed argv; audit is clean."""
    if held is not None:
        held.close()
    special.rename(world.isolated.work_root / f"{special.name}.aside")
    printed = _printed_apm_commands(said)
    assert printed == [["install"]], said
    _install_under_policy(world, *printed[0])
    audit = world.apm("audit", "--ci", expect=None)
    assert audit.returncode == 0, _said(audit)


@pytest.mark.parametrize("kind", ["fifo", "socket"])
def test_a_special_file_at_a_deployed_rule_is_refused_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    world = _project(tmp_path, apm_binary_path)
    _install_under_policy(world)
    rule = world.project / _RULE
    assert stat.S_ISREG(rule.lstat().st_mode), "the rule was not deployed"
    rule.unlink()
    held = _special(rule, kind)

    audit = world.apm("audit", "--ci", expect=None)
    assert audit.returncode != 0, _said(audit)
    assert ["install"] in _printed_apm_commands(audit.stdout + audit.stderr), _said(audit)

    before = _full_state(world.project)
    refused = _install_under_policy(world, expect=None)  # the printed command, verbatim
    said = _said(refused)
    assert refused.returncode == 1, said
    assert f"Refusing to install: {_RULE} {_not_regular(kind)} {_REMEDY}" in said, said
    assert said.count(_REMEDY) == 1, said
    assert "Refusing to compile" not in said and "Traceback" not in said, said
    assert _full_state(world.project) == before
    assert not stat.S_ISREG(rule.lstat().st_mode)

    _move_aside_converges(world, rule, held, said)
    assert (world.project / _RULE).is_file()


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
    assert f"Refusing to install: .claude/rules {_not_regular('fifo')} {_REMEDY}" in said, said
    assert said.count(_REMEDY) == 1, said
    assert _full_state(world.project) == before
    assert stat.S_ISFIFO(folder.lstat().st_mode)

    _move_aside_converges(world, folder, None, said)
    assert (world.project / _RULE).is_file()


@pytest.mark.parametrize("kind", ["fifo", "socket"])
def test_a_special_file_at_the_project_mcp_config_is_refused_without_hanging(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    world = _project(tmp_path, apm_binary_path, mcp=True)
    _install_under_policy(world)
    config = world.project / ".mcp.json"
    assert config.is_file(), "the MCP config was not written"
    config.unlink()
    held = _special(config, kind)
    before = _full_state(world.project)

    started = time.monotonic()
    refused = _install_under_policy(world, expect=None)  # a hang fails at the runner timeout
    elapsed = time.monotonic() - started
    said = _said(refused)
    assert refused.returncode == 1, said
    assert elapsed < _HANG_SECONDS / 2, elapsed
    assert f"Refusing to install: .mcp.json {_not_regular(kind)} {_REMEDY}" in said, said
    assert said.count(_REMEDY) == 1, said
    assert "Error configuring MCP server" not in said and "Traceback" not in said, said
    assert _full_state(world.project) == before
    assert not stat.S_ISREG(config.lstat().st_mode)

    _move_aside_converges(world, config, held, said)
    assert config.is_file()


@pytest.mark.parametrize("kind", ["fifo", "socket"])
def test_a_special_file_at_the_user_mcp_config_is_refused_with_the_g_remedy(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    world = _bounded(_world(tmp_path, apm_binary_path), apm_binary_path)
    home = world.isolated.home
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    world.apm("config", "set", "policy-source", str(policy), cwd=home)
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude"], "dependencies": {"mcp": _MCP}},
        world.isolated.config_root / "apm.yml",
    )
    (home / ".claude").mkdir(exist_ok=True)
    _install_under_policy(world, "install", "-g", cwd=home)
    config = home / ".claude.json"
    assert config.is_file(), "the user MCP config was not written"
    config.unlink()
    held = _special(config, kind)

    started = time.monotonic()
    refused = _install_under_policy(world, "install", "-g", cwd=home, expect=None)
    elapsed = time.monotonic() - started
    said = _said(refused)
    assert refused.returncode == 1, said
    assert elapsed < _HANG_SECONDS / 2, elapsed
    assert f"~/.claude.json {_not_regular(kind)}" in said, said
    assert said.count("Move it aside, then run 'apm install -g'") == 1, said
    assert not stat.S_ISREG(config.lstat().st_mode)

    if held is not None:
        held.close()
    config.rename(world.isolated.work_root / "claude.json.aside")
    printed = _printed_apm_commands(said)
    assert printed == [["install", "-g"]], said
    remedied = _install_under_policy(world, *printed[0], cwd=home, expect=None)
    assert remedied.returncode == 0, _said(remedied)
    assert config.is_file()
    lock = (world.isolated.config_root / "apm.lock.yaml").read_bytes()
    again = _install_under_policy(world, "install", "-g", cwd=home, expect=None)
    assert again.returncode == 0, _said(again)
    assert (world.isolated.config_root / "apm.lock.yaml").read_bytes() == lock
