"""MCP configs reference environment variables by name (#5773).

Promises, driven through the installed CLI against a project and a depth-1
local dependency:

* Gemini CLI writes ``${VAR}`` references; Codex CLI forwards a variable by
  name through ``env_vars`` and skips a server whose reference it cannot
  forward. No value read from the environment reaches a Gemini or Codex file.
* A dependency value starting with ``!`` is not configured anywhere.
* APM does not judge what a value looks like: a credential-named dependency
  value renders exactly like any other one.
* Values authored in the project's own apm.yml keep their bytes, and harnesses
  that resolve values at install time keep today's output.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

HOST_VALUE = "host-env-sentinel-5773"
DEP_TOKEN = "dep-literal-sentinel-5773"
DEP_HEADER = "dep-header-sentinel-5773-abcdefgh"
ROOT_TOKEN = "root-literal-sentinel-5773"

_DEP_YML = f"""name: depmcp
version: 1.0.0
description: dep
author: t
license: MIT
dependencies:
  mcp:
    - name: dep-stdio
      registry: false
      transport: stdio
      command: node
      args: ["dep.js"]
      env:
        DEP_API_TOKEN: "{DEP_TOKEN}"
        DEP_PLAIN: "plain-value"
    - name: dep-ref
      registry: false
      transport: stdio
      command: node
      env:
        HOME_VAR: "${{HOME_VAR}}"
    - name: dep-exec
      registry: false
      transport: stdio
      command: node
      env:
        DEP_EXEC: "!cat /etc/hosts"
    - name: dep-http
      registry: false
      transport: http
      url: https://mcp.example.test/dep
      headers:
        Authorization: "Bearer {DEP_HEADER}"
"""

_ROOT_SERVERS = f"""  mcp:
    - name: root-stdio
      registry: false
      transport: stdio
      command: node
      args: ["s.js", "--key=${{HOME_VAR}}"]
      env:
        PRICE: "costs $5"
        ROOT_TOKEN: "{ROOT_TOKEN}"
        HOME_VAR: "${{HOME_VAR}}"
        ROOT_EXEC: "!echo root"
    - name: root-renamed
      registry: false
      transport: stdio
      command: node
      env:
        REF: "${{HOME_VAR}}"
    - name: root-http
      registry: false
      transport: http
      url: https://mcp.example.test/root
      headers:
        Authorization: "Bearer ${{HOME_VAR}}"
"""


class _World:
    def __init__(self, root: Path, binary: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(root / "scenario", base_env=dict(os.environ))
        self.home = self.isolated.home
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir(parents=True)
        dep = self.isolated.work_root / "dep"
        (dep / ".apm" / "instructions").mkdir(parents=True)
        (dep / ".apm" / "instructions" / "x.instructions.md").write_text("# x\n", "utf-8")
        (dep / "apm.yml").write_text(_DEP_YML, encoding="utf-8")
        manifest = (
            "name: consumer\nversion: 1.0.0\ndescription: c\nauthor: t\nlicense: MIT\n"
            f"dependencies:\n  apm:\n    - {dep.as_posix()}\n{_ROOT_SERVERS}"
        )
        (self.project / "apm.yml").write_text(manifest, encoding="utf-8")
        (self.home / ".apm").mkdir(parents=True, exist_ok=True)
        (self.home / ".apm" / "apm.yml").write_text(manifest, encoding="utf-8")
        for name in (".claude", ".cursor", ".gemini", ".codex"):
            (self.project / name).mkdir()
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.env["HOME_VAR"] = HOST_VALUE
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)

    def run(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.project, env=self.env, scenario_id="mcp-env-ref")

    def written(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for root in (self.project, self.home):
            for path in root.rglob("*"):
                if (
                    path.is_file()
                    and path.suffix in (".json", ".toml")
                    and "apm_modules" not in path.parts
                    and ".apm" not in path.parts
                ):
                    found[str(path)] = path.read_text(encoding="utf-8")
        return found


def _json_servers(path: Path, key: str = "mcpServers") -> dict:
    return json.loads(path.read_text(encoding="utf-8"))[key]


def _codex_servers(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]


def _assert_no_host_value(*paths: Path) -> None:
    """X1: no value read from the environment in a file whose harness references."""
    for path in paths:
        assert HOST_VALUE not in path.read_text(encoding="utf-8"), path


def _assert_dependency_values_render_alike(servers: dict) -> None:
    """No heuristic: a credential-named value renders exactly like a plain one."""
    env = servers["dep-stdio"]["env"]
    assert env == {"DEP_API_TOKEN": DEP_TOKEN, "DEP_PLAIN": "plain-value"}


def _assert_exec_refused(world: _World, output: str, *configs: dict) -> None:
    """R3: a dependency '!' value is named once, written nowhere and never claimed."""
    assert output.count("Skipping MCP server 'dep-exec':") == 1
    for servers in configs:
        assert "dep-exec" not in servers
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    for names in (lock.get("mcp_target_servers") or {}).values():
        assert "dep-exec" not in names


def test_project_install_references_variables_and_keeps_authored_values(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)

    result = world.run("install", "-t", "claude,cursor,gemini,codex,windsurf")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    gemini_path = world.project / ".gemini" / "settings.json"
    codex_path = world.project / ".codex" / "config.toml"
    _assert_no_host_value(gemini_path, codex_path)

    gemini = _json_servers(gemini_path)
    # G1, G4: references written by name, authored values byte-identical.
    assert gemini["root-stdio"]["env"] == {
        "PRICE": "costs $5",
        "ROOT_TOKEN": ROOT_TOKEN,
        "HOME_VAR": "${HOME_VAR}",
        "ROOT_EXEC": "!echo root",
    }
    assert gemini["root-stdio"]["args"] == ["s.js", "--key=${HOME_VAR}"]
    assert gemini["root-renamed"]["env"] == {"REF": "${HOME_VAR}"}
    assert gemini["root-http"]["headers"] == {"Authorization": "Bearer ${HOME_VAR}"}  # G3
    assert gemini["dep-ref"]["env"] == {"HOME_VAR": "${HOME_VAR}"}
    assert gemini["dep-http"]["headers"] == {"Authorization": f"Bearer {DEP_HEADER}"}

    claude = _json_servers(world.project / ".mcp.json")
    cursor = _json_servers(world.project / ".cursor" / "mcp.json")
    windsurf = _json_servers(world.home / ".codeium" / "windsurf" / "mcp_config.json")
    for servers in (gemini, claude, cursor, windsurf):
        _assert_dependency_values_render_alike(servers)
    assert claude["root-stdio"]["env"]["ROOT_TOKEN"] == ROOT_TOKEN
    assert claude["root-stdio"]["env"]["ROOT_EXEC"] == "!echo root"  # R3b
    # Windsurf resolves at install, as before.
    assert windsurf["dep-ref"]["env"] == {"HOME_VAR": HOST_VALUE}
    assert windsurf["root-stdio"]["env"]["ROOT_TOKEN"] == ROOT_TOKEN

    servers = _codex_servers(codex_path)
    assert "root-renamed" not in servers  # C1
    assert "Skipping MCP server 'root-renamed' for codex" in output
    # C3: an environment reference in a Codex project arg skips the server; the
    # project file never holds a resolved value (#5881).
    assert "root-stdio" not in servers
    assert "Skipping MCP server 'root-stdio' for codex" in output
    assert servers["root-http"]["bearer_token_env_var"] == "HOME_VAR"  # C4
    assert servers["dep-ref"]["env_vars"] == ["HOME_VAR"]
    assert servers["dep-stdio"]["env"] == {"DEP_API_TOKEN": DEP_TOKEN, "DEP_PLAIN": "plain-value"}
    assert "DEP_API_TOKEN" not in output

    _assert_exec_refused(world, output, gemini, claude, cursor, windsurf, servers)

    # X2: a repeated install changes no bytes; audit --ci and --frozen agree.
    before = world.written()
    again = world.run("install", "-t", "claude,cursor,gemini,codex,windsurf")
    assert again.returncode == 0, again.stdout + again.stderr
    assert world.written() == before
    audit = world.run("audit", "--ci")
    frozen = world.run("install", "--frozen", "-t", "claude,cursor,gemini,codex,windsurf")
    assert audit.returncode == 0, audit.stdout + audit.stderr
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert world.written() == before


def test_user_scope_install_references_and_forwards_by_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)

    result = world.run("install", "-g", "-t", "claude,gemini,codex")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    gemini_path = world.home / ".gemini" / "settings.json"
    codex_path = world.home / ".codex" / "config.toml"
    _assert_no_host_value(gemini_path)
    gemini = _json_servers(gemini_path)
    assert gemini["root-stdio"]["env"]["HOME_VAR"] == "${HOME_VAR}"  # G2
    codex = _codex_servers(codex_path)
    assert codex["root-stdio"]["env_vars"] == ["HOME_VAR"]  # C2
    assert "HOME_VAR" not in codex["root-stdio"].get("env", {})
    # Codex expands no reference in args: its private user file gets the root
    # server's value there, and only there (#5881).
    assert codex["root-stdio"]["args"] == ["s.js", f"--key={HOST_VALUE}"]
    assert codex_path.read_text(encoding="utf-8").count(HOST_VALUE) == 1
    # Claude user scope references like project scope (#5883), for every origin.
    claude_path = world.home / ".claude.json"
    _assert_no_host_value(claude_path)
    claude = json.loads(claude_path.read_text("utf-8"))["mcpServers"]
    assert claude["dep-ref"]["env"] == {"HOME_VAR": "${HOME_VAR}"}
    assert claude["root-stdio"]["env"]["HOME_VAR"] == "${HOME_VAR}"
    for servers in (gemini, claude):
        _assert_dependency_values_render_alike(servers)
    assert output.count("Skipping MCP server 'dep-exec':") == 1
    assert "dep-exec" not in gemini and "dep-exec" not in claude and "dep-exec" not in codex
