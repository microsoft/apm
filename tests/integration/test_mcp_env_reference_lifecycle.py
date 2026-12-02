"""MCP configs reference environment variables by name (#5773).

Promises, driven through the installed CLI against a project and a depth-1
local dependency:

* Gemini CLI writes ``${VAR}`` references; Codex CLI forwards a variable by
  name through ``env_vars`` and skips a server whose reference it cannot
  forward. No value read from the environment reaches a written file.
* A dependency's credential-like literal is written as a reference and named
  once; where the harness's values are resolved at install time the server is
  skipped for that harness instead. A dependency value starting with ``!`` is
  not configured anywhere.
* Values authored in the project's own apm.yml keep their bytes.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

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
      args: ["s.js", "--key=<HOME_VAR>"]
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


def _assert_no_resolved_values(world: _World, *, resolving: tuple[str, ...]) -> None:
    """No dependency value anywhere; no host value outside harnesses that resolve."""
    for path, text in world.written().items():
        for sentinel in (DEP_TOKEN, DEP_HEADER, "!cat /etc/hosts"):
            assert sentinel not in text, f"{sentinel} written to {path}"
        if not path.endswith(resolving):
            assert HOST_VALUE not in text, f"{HOST_VALUE} written to {path}"


def test_project_install_references_variables_and_keeps_authored_values(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)

    result = world.run("install", "-t", "claude,cursor,gemini,codex,windsurf")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    # X1; Windsurf still resolves the root's own references (unchanged).
    _assert_no_resolved_values(world, resolving=("mcp_config.json",))

    gemini = _json_servers(world.project / ".gemini" / "settings.json")
    # G1, G4, R2d: references written, authored literals byte-identical.
    assert gemini["root-stdio"]["env"] == {
        "PRICE": "costs $5",
        "ROOT_TOKEN": ROOT_TOKEN,
        "HOME_VAR": "${HOME_VAR}",
        "ROOT_EXEC": "!echo root",
    }
    assert gemini["root-renamed"]["env"] == {"REF": "${HOME_VAR}"}
    assert gemini["root-http"]["headers"] == {"Authorization": "Bearer ${HOME_VAR}"}  # G3
    # R2a, R2c: a dependency credential-like literal is a reference; plain stays.
    assert gemini["dep-stdio"]["env"] == {
        "DEP_API_TOKEN": "${DEP_API_TOKEN}",
        "DEP_PLAIN": "plain-value",
    }
    assert gemini["dep-http"]["headers"] == {"Authorization": "${AUTHORIZATION}"}
    assert "dep-exec" not in gemini  # R3a

    claude = _json_servers(world.project / ".mcp.json")
    assert claude["root-stdio"]["env"]["ROOT_TOKEN"] == ROOT_TOKEN  # R2d
    assert claude["root-stdio"]["env"]["ROOT_EXEC"] == "!echo root"  # R3b
    assert claude["dep-stdio"]["env"]["DEP_API_TOKEN"] == "${DEP_API_TOKEN}"
    assert "dep-exec" not in claude
    cursor = _json_servers(world.project / ".cursor" / "mcp.json")
    assert cursor["dep-stdio"]["env"]["DEP_API_TOKEN"] == "${env:DEP_API_TOKEN}"

    codex = tomllib.loads((world.project / ".codex" / "config.toml").read_text("utf-8"))
    servers = codex["mcp_servers"]
    assert "root-renamed" not in servers  # C1
    assert servers["root-stdio"]["env_vars"] == ["HOME_VAR"]
    assert servers["root-stdio"]["args"] == ["s.js", "--key=<HOME_VAR>"]  # C3
    assert servers["root-http"]["bearer_token_env_var"] == "HOME_VAR"  # C4
    assert servers["dep-stdio"]["env_vars"] == ["DEP_API_TOKEN"]

    windsurf = _json_servers(world.home / ".codeium" / "windsurf" / "mcp_config.json")
    assert "dep-stdio" not in windsurf and "dep-http" not in windsurf  # R2b
    assert windsurf["root-stdio"]["env"]["ROOT_TOKEN"] == ROOT_TOKEN

    assert "Skipping MCP server 'root-renamed' for codex" in output
    assert "Skipping MCP server 'dep-stdio' for windsurf" in output
    assert output.count("Skipping MCP server 'dep-exec':") == 1  # one line, all targets
    assert output.count("Define DEP_API_TOKEN in your environment") == 1

    # X2: a repeated install changes no bytes; audit --ci and --frozen agree.
    before = world.written()
    again = world.run("install", "-t", "claude,cursor,gemini,codex,windsurf")
    assert again.returncode == 0, again.stdout + again.stderr
    assert world.written() == before
    audit = world.run("audit", "--ci")
    frozen = world.run("install", "--frozen", "-t", "claude,cursor,gemini,codex,windsurf")
    assert (audit.returncode == 0) == (frozen.returncode == 0), audit.stdout + frozen.stdout
    assert world.written() == before


def test_user_scope_install_forwards_by_name_and_skips_resolving_harnesses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)

    result = world.run("install", "-g", "-t", "claude,gemini,codex")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    gemini = _json_servers(world.home / ".gemini" / "settings.json")
    assert gemini["root-stdio"]["env"]["HOME_VAR"] == "${HOME_VAR}"  # G2
    codex = tomllib.loads((world.home / ".codex" / "config.toml").read_text("utf-8"))
    assert codex["mcp_servers"]["root-stdio"]["env_vars"] == ["HOME_VAR"]  # C2
    assert "HOME_VAR" not in codex["mcp_servers"]["root-stdio"].get("env", {})
    claude = json.loads((world.home / ".claude.json").read_text("utf-8"))["mcpServers"]
    assert "dep-stdio" not in claude and "dep-http" not in claude  # R2b
    assert "Skipping MCP server 'dep-stdio' for claude" in output
    # Claude user scope still resolves the root's own references (unchanged).
    _assert_no_resolved_values(world, resolving=(".claude.json",))
