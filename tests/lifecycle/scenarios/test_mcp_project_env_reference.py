"""Project MCP config files never receive a value resolved from the environment (#5911).

The env-reference owner (``src/apm_cli/mcp_env_reference.py``) gives the
Antigravity project row ``NO_REFERENCES``: its workspace
``.agents/mcp_config.json`` documents no environment reference syntax
(antigravity.google/docs/mcp, checked 2026-12-07). A server whose written value
would come from the environment is skipped for that target with one ``[!]``
line; authored literals are still written; the next install removes an entry
an earlier release wrote resolved, and keeps hand-authored entries.

Values are fake sentinels; nothing here reads a real credential.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.user_scope_remedy import printed_user_scope_remedies

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I5",
        "P-INV-I7",
        "P-LAW-auth.credentials_isolated",
        "P-LAW-ownership.preserve_unowned",
    ),
]

TARGET = "antigravity"
CONFIG = ".agents/mcp_config.json"
KEY_VAR, KEY_VALUE = "HC_TEST_API_KEY", "hc-fake-key-sentinel"
TOKEN_VAR, TOKEN_VALUE = "HC_TEST_TOKEN", "hc-fake-token-sentinel"
SENTINELS = (KEY_VALUE, TOKEN_VALUE)

HEADER_SERVER = {
    "name": "http-key",
    "registry": False,
    "transport": "http",
    "url": "https://example.invalid/mcp/",
    "headers": {"x-api-key": "${" + KEY_VAR + "}"},
}
ENV_SERVER = {
    "name": "stdio-env",
    "registry": False,
    "transport": "stdio",
    "command": "/bin/true",
    "env": {"TEST_TOKEN": "${" + TOKEN_VAR + "}"},
}
LITERAL_SERVER = {
    "name": "lit",
    "registry": False,
    "transport": "stdio",
    "command": "/bin/true",
    "env": {"LOG_LEVEL": "debug"},
}
# The entries an earlier release wrote for the two env-sourced servers.
RESOLVED_ENTRIES = {
    "http-key": {
        "serverUrl": "https://example.invalid/mcp/",
        "headers": {"x-api-key": KEY_VALUE},
    },
    "stdio-env": {"command": "/bin/true", "env": {"TEST_TOKEN": TOKEN_VALUE}, "args": []},
}

# Runs the CLI with the Antigravity project row an earlier release had: values
# resolved at install time. Used only to seed an earlier-version state.
_EARLIER_RELEASE = (
    "import apm_cli.mcp_env_reference as m; "
    "m.ENV_REFERENCES[('antigravity', 'project')] = m._RESOLVES; "
    "import apm_cli.install.mcp.fingerprint as o; "
    "o.managed_fingerprint_of = lambda client, managed: o.mcp_native_hash(managed)\n"
)


def _notice(name: str, field: str, user_manifest: Path | None = None) -> str:
    """The skip line; a self-defined server's remedy names *user_manifest* (#6673)."""
    remedy = (
        f"copy the server's declaration under dependencies.mcp into {user_manifest.as_posix()}, "
        "then run: apm install -g --target antigravity"
        if user_manifest is not None
        else f"run: apm install -g --mcp {name} --target antigravity"
    )
    return (
        f"Skipping MCP server '{name}' for antigravity: its {field} value comes from the "
        "environment, and this project file cannot reference environment variables; nothing "
        "was written for it. Add it in Antigravity's own settings, or, to install it at user "
        f"scope, {remedy}"
    )


def _native_hash(entry: dict) -> str:
    encoded = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _flat(result) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _declare(world: World, manifest: Path, servers: list[dict], targets: list[str]) -> None:
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    data = data or {"name": "hc-consumer", "version": "1.0.0"}
    data["targets"] = targets
    data.setdefault("dependencies", {})["mcp"] = servers
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _world(world: World) -> World:
    use_policy(world, "allow")
    world.env[KEY_VAR] = KEY_VALUE
    world.env[TOKEN_VAR] = TOKEN_VALUE
    (world.project / ".agents").mkdir(parents=True, exist_ok=True)
    (world.project / ".claude").mkdir(parents=True, exist_ok=True)
    return world


def _install(world: World, *, scope: str = "project", preload: str | None = None):
    result = driver.run(world, ("install",), scope=scope, preload=preload)
    if "Parked" in f"{result.stdout}{result.stderr}":
        driver.run(world, ("approve", "--all"), scope=scope)
        result = driver.run(world, ("install",), scope=scope, preload=preload)
    return result


def _servers(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def _assert_no_resolved_value(root: Path) -> None:
    """No sentinel and no hash of a resolved entry anywhere under *root*."""
    forbidden = [*SENTINELS, *(_native_hash(e).split(":")[1] for e in RESOLVED_ENTRIES.values())]
    hits = sorted(
        rel
        for rel, data in _tree_bytes(root).items()
        if any(token.encode("ascii") in data for token in forbidden)
    )
    assert not hits, f"a value resolved from the environment reached {hits}"


def _antigravity_lock_rows(project: Path) -> list[dict]:
    """The project lock's MCP deployment rows for antigravity, as persisted."""
    lock = project / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8")) if lock.is_file() else {}
    return [
        row
        for row in (data or {}).get("deployments") or []
        if row.get("target") == "mcp" and row.get("runtime") == TARGET
    ]


def test_an_env_sourced_server_is_skipped_for_the_project_file(lifecycle_world: World) -> None:
    """D1c: the server is not written for antigravity; one exact [!] line per server."""
    world = _world(lifecycle_world)
    servers = [HEADER_SERVER, ENV_SERVER, LITERAL_SERVER]
    _declare(world, world.project / "apm.yml", servers, [TARGET, "claude"])

    result = _install(world)

    output = _flat(result)
    assert result.returncode == 0, output
    for name, field in (("http-key", "headers"), ("stdio-env", "env")):
        assert output.count(_notice(name, field, world.apm_home / "apm.yml")) == 1, output
    assert "skipped 2 servers" in output.lower(), output
    written = _servers(world.project / CONFIG)
    assert sorted(written) == ["lit"], written
    _assert_no_resolved_value(world.project)
    # C5: the other target in the same run writes its references unchanged.
    claude = _servers(world.project / ".mcp.json")
    assert claude["http-key"]["headers"] == {"x-api-key": "${" + KEY_VAR + "}"}, claude
    assert claude["stdio-env"]["env"] == {"TEST_TOKEN": "${" + TOKEN_VAR + "}"}, claude


def test_an_authored_literal_is_still_written(lifecycle_world: World) -> None:
    """D3c: a value the user wrote in apm.yml keeps its bytes in the project file."""
    world = _world(lifecycle_world)
    _declare(world, world.project / "apm.yml", [LITERAL_SERVER], [TARGET])

    result = _install(world)

    assert result.returncode == 0, _flat(result)
    entry = _servers(world.project / CONFIG)["lit"]
    assert entry == {"command": "/bin/true", "env": {"LOG_LEVEL": "debug"}, "args": []}, entry
    assert "Skipping MCP server" not in _flat(result)


def test_the_next_install_heals_an_entry_an_earlier_release_wrote(lifecycle_world: World) -> None:
    """D2c: the resolved APM entry, its lock row and its hash leave; hand entries stay."""
    world = _world(lifecycle_world)
    manifest = world.project / "apm.yml"
    _declare(world, manifest, [ENV_SERVER], [TARGET])
    seeded = _install(world, preload=_EARLIER_RELEASE)
    assert seeded.returncode == 0, _flat(seeded)
    config = world.project / CONFIG
    assert _servers(config)["stdio-env"] == RESOLVED_ENTRIES["stdio-env"], "seed precondition"
    assert _antigravity_lock_rows(world.project), "seed precondition: a lock row"
    # A same-name server the user wrote by hand, which APM never wrote.
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcpServers"]["http-key"] = {"serverUrl": "https://hand.invalid/mcp/"}
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    hand = json.dumps(data["mcpServers"]["http-key"], sort_keys=True)
    _declare(world, manifest, [HEADER_SERVER, ENV_SERVER], [TARGET])

    result = _install(world)

    output = _flat(result)
    assert result.returncode == 0, output
    servers = _servers(config)
    assert "stdio-env" not in servers, servers
    assert json.dumps(servers.get("http-key"), sort_keys=True) == hand, servers
    assert not _antigravity_lock_rows(world.project), "the antigravity lock row stayed"
    _assert_no_resolved_value(world.project)


def test_the_lock_holds_no_hash_of_a_resolved_value(lifecycle_world: World) -> None:
    """D4c: the committed lock carries no sentinel and no resolved-form hash."""
    world = _world(lifecycle_world)
    _declare(
        world, world.project / "apm.yml", [HEADER_SERVER, ENV_SERVER, LITERAL_SERVER], [TARGET]
    )

    result = _install(world)

    assert result.returncode == 0, _flat(result)
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert all(value not in lock for value in SENTINELS), lock
    assert all(_native_hash(e) not in lock for e in RESOLVED_ENTRIES.values()), lock
    assert "${" + KEY_VAR + "}" in lock, "the lock keeps the declared reference"


def test_the_printed_user_scope_hint_installs_the_server(lifecycle_world: World) -> None:
    """Step 9: follow the hint the [!] line prints for this self-defined server exactly as
    printed: declare it in the user manifest it names, then run its command (#6673)."""
    world = _world(lifecycle_world)
    _declare(world, world.project / "apm.yml", [ENV_SERVER], [TARGET])
    project = _install(world)
    assert _notice("stdio-env", "env", world.apm_home / "apm.yml") in _flat(project), _flat(project)
    [remedy] = printed_user_scope_remedies(project.stdout + project.stderr)
    assert Path(remedy.manifest) == world.apm_home / "apm.yml", remedy
    before = _tree_bytes(world.project)
    _declare(world, Path(remedy.manifest), [ENV_SERVER], [TARGET])

    result = driver.run(world, remedy.command)

    assert result.returncode == 0, _flat(result)
    user_config = world.home / ".gemini" / "config" / "mcp_config.json"
    assert "stdio-env" in _servers(user_config), _servers(user_config)
    assert _tree_bytes(world.project) == before, "apm install -g changed the project tree"


# -- registry servers: runtime variables and the GitHub token --------------------

SECRET_VALUE = "hc-fake-runtime-sentinel"
TOKEN_SENTINEL = "hc-fake-github-token-sentinel"


def _registry_server(name: str, variable: dict) -> dict:
    return {
        "name": name,
        "description": "hc registry fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registry_type": "npm",
                "identifier": "@hc/fixture-server",
                "version": "1.0.0",
                "transport": {"type": "stdio"},
                "package_arguments": [
                    {
                        "type": "named",
                        "name": "--key",
                        "value": "{api_key}",
                        "variables": {"api_key": variable},
                    }
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    "variable",
    [{"isSecret": True}, {"isSecret": True, "default": "hc-fake-default"}],
    ids=["secret", "secret-with-default"],
)
def test_a_secret_registry_runtime_argument_is_skipped(
    lifecycle_world: World, variable: dict
) -> None:
    """R1: a secret runtime argument, with or without a default, comes from the environment."""
    world = _world(lifecycle_world)
    world.env["api_key"] = world.env["API_KEY"] = SECRET_VALUE
    name = "io.github.lifecycle/hc-runtime"
    world.services.mcp_servers[name] = _registry_server(name, variable)
    _declare(world, world.project / "apm.yml", [name], [TARGET])

    result = _install(world)

    output = _flat(result)
    assert result.returncode == 0, output
    assert output.count(_notice(name, "args")) == 1, output
    assert not _servers(world.project / CONFIG), _servers(world.project / CONFIG)
    hits = [
        rel for rel, data in _tree_bytes(world.project).items() if SECRET_VALUE.encode() in data
    ]
    assert not hits, f"a runtime value read from the environment reached {hits}"


@pytest.mark.parametrize(
    "variable",
    [{"isSecret": True, "isRequired": True}, {"isRequired": True, "default": "hc-fake-default"}],
    ids=["secret", "with-default"],
)
def test_a_registry_package_environment_variable_is_skipped(
    lifecycle_world: World, variable: dict
) -> None:
    """A registry package's declared environment variable, default or not, is read from the env."""
    world = _world(lifecycle_world)
    world.env["HC_REGISTRY_KEY"] = SECRET_VALUE
    name = "io.github.lifecycle/hc-env"
    world.services.mcp_servers[name] = {
        "name": name,
        "description": "hc registry fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registry_type": "npm",
                "identifier": "@hc/env-server",
                "version": "1.0.0",
                "transport": {"type": "stdio"},
                "environment_variables": [{"name": "HC_REGISTRY_KEY", **variable}],
            }
        ],
    }
    _declare(world, world.project / "apm.yml", [name], [TARGET])

    result = _install(world)

    output = _flat(result)
    assert result.returncode == 0, output
    assert output.count(_notice(name, "env")) == 1, output
    assert not _servers(world.project / CONFIG), _servers(world.project / CONFIG)
    hits = [
        rel for rel, data in _tree_bytes(world.project).items() if SECRET_VALUE.encode() in data
    ]
    assert not hits, f"a value read from the environment reached {hits}"


def test_a_github_token_never_reaches_the_project_file(lifecycle_world: World) -> None:
    """R2: with a token in the environment, no token reaches the project tree or HOME."""
    world = _world(lifecycle_world)
    for var in ("GITHUB_TOKEN", "GITHUB_APM_PAT", "GH_TOKEN"):
        world.env[var] = TOKEN_SENTINEL
    name = "io.github.github/github-mcp-server"
    world.services.mcp_servers[name] = {
        "name": name,
        "description": "hc GitHub MCP fixture",
        "version": "1.0.0",
        "remotes": [{"transport_type": "http", "url": "https://api.githubcopilot.com/mcp/"}],
    }
    _declare(world, world.project / "apm.yml", [name], [TARGET])

    result = _install(world)

    output = _flat(result)
    assert result.returncode == 0, output
    entry = _servers(world.project / CONFIG).get(name) or {}
    assert TOKEN_SENTINEL not in json.dumps(entry), entry
    for root in (world.project, world.home):
        hits = [rel for rel, data in _tree_bytes(root).items() if TOKEN_SENTINEL.encode() in data]
        assert not hits, f"the GitHub token reached {root.name}: {hits}"
