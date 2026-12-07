"""A project MCP config file never receives a secret argument value (#5911).

The env-reference owner (``src/apm_cli/mcp_env_reference.py``) skips, at
project scope and for every target, a registry server whose argument is filled
from a variable the registry marks secret: the project file is shared. One
``[!]`` line names the server, the target and the way forward. A non-secret
variable still takes its declared default, never a value from the
environment. User scope keeps today's output.

Values are fake sentinels; nothing here reads a real credential.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I5", "P-INV-I7", "P-LAW-auth.credentials_isolated"),
]

TARGET = "claude"
SERVER = "io.github.lifecycle/hc-secret-arg"
KEY = SERVER.rsplit("/", 1)[1]  # registry servers keep their short config key
VARIABLE, SENTINEL = "api_key", "hc-fake-secret-arg-sentinel"
DEFAULT = "hc-declared-default"


def _registry_server(variable: dict) -> dict:
    return {
        "name": SERVER,
        "description": "hc registry fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registry_type": "npm",
                "identifier": "@hc/secret-arg-server",
                "version": "1.0.0",
                "transport": {"type": "stdio"},
                "package_arguments": [
                    {
                        "type": "named",
                        "name": "--key",
                        "value": "{" + VARIABLE + "}",
                        "variables": {VARIABLE: variable},
                    }
                ],
            }
        ],
    }


def _notice() -> str:
    return (
        f"Skipping MCP server '{SERVER}' for {TARGET}: its args value is a secret, and this "
        "project file is shared; nothing was written for it. Install it at user scope with "
        "'apm install -g', or add it in Claude Code's own settings."
    )


def _ignored() -> str:
    return (
        f"[i] Ignoring ${VARIABLE} from the environment for project-scope MCP server "
        f"'{SERVER}'; run 'apm install -g' to apply it at user scope."
    )


def _unset_notice() -> str:
    return (
        f"Skipping MCP server '{SERVER}' for {TARGET}: its args value has no declared "
        "default, and this project file is shared; nothing was written for it. Install it "
        "at user scope with 'apm install -g', or add it in Claude Code's own settings."
    )


def _scene(world: World, variable: dict, scope: str) -> Path:
    """Publish the server, declare it for Claude at *scope*; return the manifest."""
    use_policy(world, "allow")
    world.env[VARIABLE] = world.env[VARIABLE.upper()] = SENTINEL
    world.services.mcp_servers[SERVER] = _registry_server(variable)
    (world.project / ".claude").mkdir(parents=True, exist_ok=True)
    manifest = (world.apm_home if scope == "user" else world.project) / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) if manifest.exists() else None
    data = data or {"name": "hc-consumer", "version": "1.0.0"}
    data["targets"] = [TARGET]
    data.setdefault("dependencies", {})["mcp"] = [SERVER]
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return manifest


def _install(world: World, scope: str):
    result = driver.run(world, ("install",), scope=scope)
    if "Parked" in f"{result.stdout}{result.stderr}":
        driver.run(world, ("approve", "--all"), scope=scope)
        result = driver.run(world, ("install",), scope=scope)
    return result


def _flat(result) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _servers(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


def _hits(root: Path, token: str) -> list[str]:
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file()
        and ".git" not in p.relative_to(root).parts
        and token.encode() in p.read_bytes()
    )


def test_a_secret_argument_is_skipped_for_the_project_file(lifecycle_world: World) -> None:
    """S1: the server is not written into .mcp.json; one [!] line; no value in the repo."""
    world = lifecycle_world
    _scene(world, {"isSecret": True}, "project")

    result = _install(world, "project")

    output = _flat(result)
    assert result.returncode == 0, output
    assert output.count(_notice()) == 1, output
    assert KEY not in _servers(world.project / ".mcp.json"), output
    assert not _hits(world.project, SENTINEL), "a secret argument value reached the project"


def test_a_non_secret_default_is_still_written(lifecycle_world: World) -> None:
    """S2: a non-secret variable takes its declared default, not the environment's value."""
    world = lifecycle_world
    _scene(world, {"isSecret": False, "default": DEFAULT}, "project")

    result = _install(world, "project")

    output = _flat(result)
    assert result.returncode == 0, output
    assert "is a secret" not in output, output
    assert output.count(_ignored()) == 1, output
    assert SENTINEL not in output, output
    entry = _servers(world.project / ".mcp.json").get(KEY) or {}
    assert DEFAULT in json.dumps(entry), (entry, output)
    assert not _hits(world.project, SENTINEL), "an environment value reached the project"


def test_user_scope_keeps_writing_the_server(lifecycle_world: World) -> None:
    """S3: at user scope the same secret-argument server is configured as before."""
    world = lifecycle_world
    _scene(world, {"isSecret": True}, "user")

    result = _install(world, "user")

    output = _flat(result)
    assert result.returncode == 0, output
    assert "is a secret" not in output, output
    config = Path(world.env.get("CLAUDE_CONFIG_DIR") or world.home) / ".claude.json"
    assert KEY in _servers(config), output


def test_a_non_secret_variable_without_a_default_is_skipped_off_a_terminal(
    lifecycle_world: World,
) -> None:
    """S4: with no declared value and no terminal to ask on, the environment is not used:
    the server is skipped for the project file with one line, and nothing is written."""
    world = lifecycle_world
    _scene(world, {"isSecret": False}, "project")

    result = _install(world, "project")

    output = _flat(result)
    assert result.returncode == 0, output
    assert output.count(_unset_notice()) == 1, output
    assert KEY not in _servers(world.project / ".mcp.json"), output
    assert not _hits(world.project, SENTINEL), "an environment value reached the project"
    assert SENTINEL not in output, output
