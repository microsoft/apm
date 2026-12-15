"""A registry argument variable read from the environment stays a reference in project files.

PROMISE: P-LAW-auth.credentials_isolated -- MCP server arguments are rendered from
declared references only; a value read from the environment is never written into
project files.
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project|user DEPTH=0 GATE=none
NET=loopback-registry; TGT parametrized over the project files that held the value.

The registry collector fills an argument variable from the environment variable
of the same name. At project scope the harness's own reference is written; a
harness whose project file expands no argument reference (Codex, Pi) skips the
server with one warning. User scope and the home-file harnesses keep their
rendering. Values are fake sentinels.
"""

from __future__ import annotations

import json
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import SIGNAL_DIRS, HarnessScene, describe
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_MARK = "zz-marker-41"
_SERVER = "io.github.apm-fixture/argsrv"


_LAUNCHERS = {
    "npm": {"registryType": "npm", "identifier": "@acme/argsrv"},
    "docker": {"registryType": "oci", "identifier": "ghcr.io/acme/argsrv", "runtimeHint": "docker"},
    "pypi": {"registryType": "pypi", "identifier": "acme-argsrv", "runtimeHint": "uvx"},
}


def _package(field: str | None, variable: dict | None, launcher: str = "npm") -> dict:
    package = {**_LAUNCHERS[launcher], "version": "1.0.0", "transport": {"type": "stdio"}}
    if field is not None:
        argument = {"type": "named", "name": "--key", "value": "{FOO}"}
        package[field] = [{**argument, "variables": {"FOO": variable}}]
    return package


def _document(field: str, variable: dict, launcher: str = "npm") -> dict:
    package = _package(field, variable, launcher)
    return {
        "name": _SERVER,
        "description": "args fixture",
        "version": "1.0.0",
        "packages": [package],
    }


_REQUIRED = ("packageArguments", {"isRequired": True})
_SECRET = ("packageArguments", {"isSecret": True, "isRequired": True})
_RUNTIME_SECRET = ("runtimeArguments", {"isSecret": True, "isRequired": True})
# A docker launcher's {FOO} argument (the runtime arguments precede the image).
_DOCKER = ("runtimeArguments", {"isRequired": True}, "docker")


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(
        tmp_path / "scene", apm_binary_path, signal_dirs=(*SIGNAL_DIRS, ".pi")
    )
    for name in (
        "GITHUB_APM_PAT",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_COPILOT_PAT",
        "APM_E2E_TESTS",
    ):
        result.env.pop(name, None)
    result.env.update({"FOO": _MARK, "APM_NO_CACHE": "1"})
    try:
        yield result
    finally:
        result.close()


def _install(
    scene: HarnessScene, shape: tuple[str, dict], target: str, *, user: bool, launcher: str = "npm"
):
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(*shape, launcher))
    scene.write_manifest([_SERVER], user=user)
    return scene.install(target, user=user)


def _files_holding(root: Path, needle: str) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and needle.encode() in path.read_bytes()
    )


_REFERENCE_TARGETS = [
    ("claude", ".mcp.json", "mcpServers", "${FOO}"),
    ("copilot", ".mcp.json", "mcpServers", "${FOO}"),
    ("cursor", ".cursor/mcp.json", "mcpServers", "${env:FOO}"),
    ("gemini", ".gemini/settings.json", "mcpServers", "${FOO}"),
    ("kiro", ".kiro/settings/mcp.json", "mcpServers", "${FOO}"),
    ("opencode", "opencode.json", "mcp", "{env:FOO}"),
]
_LAUNCHER_CELLS = [
    *(pytest.param("npm", *row, id=f"npm-{row[0]}") for row in _REFERENCE_TARGETS),
    *(pytest.param("docker", *row, id=f"docker-{row[0]}") for row in _REFERENCE_TARGETS),
    pytest.param("pypi", *_REFERENCE_TARGETS[3], id="pypi-gemini"),
]


def _argv(scene: HarnessScene, target: str, config: str, key: str) -> list:
    servers = json.loads((scene.project / config).read_text(encoding="utf-8"))[key]
    [entry] = [value for name, value in servers.items() if name.endswith("argsrv")]
    return entry["command"] if target == "opencode" else entry["args"]


@pytest.mark.parametrize(("launcher", "target", "config", "key", "reference"), _LAUNCHER_CELLS)
def test_an_environment_value_is_written_as_the_harness_reference(
    scene: HarnessScene, launcher: str, target: str, config: str, key: str, reference: str
) -> None:
    shape = ("runtimeArguments", _REQUIRED[1]) if launcher == "docker" else _REQUIRED
    result = _install(scene, shape, target, user=False, launcher=launcher)

    assert result.returncode == 0, describe(result)
    argv = _argv(scene, target, config, key)
    if launcher == "docker":
        # The image follows the docker runtime arguments.
        at = argv.index("--key")
        assert argv[at : at + 2] == ["--key", reference], argv
    else:
        assert argv[-2:] == ["--key", reference], argv
    assert _files_holding(scene.project, _MARK) == []
    assert _files_holding(scene.home, _MARK) == []


def _notice(target: str, label: str, config: str) -> str:
    return (
        f"[!] Skipping MCP server '{_SERVER}' for {target}: its argument variable FOO is secret "
        f"or read from the environment, and {label} expands no reference in a project file's "
        f"args; nothing was written for it, and any entry APM wrote for it in {config} is "
        "removed. Declare the server in apm.yml with 'registry: false' and the argument as a "
        "literal, or install it at user scope with 'apm install -g'."
    )


def _entries(scene: HarnessScene, config: str) -> dict:
    path = scene.project / config
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    if config.endswith(".toml"):
        return tomllib.loads(text).get("mcp_servers") or {}
    return json.loads(text).get("mcpServers") or {}


_NO_ARGUMENT_REFERENCES = [
    pytest.param("codex", _SECRET, ".codex/config.toml", "Codex CLI", id="codex-secret"),
    pytest.param("codex", _REQUIRED, ".codex/config.toml", "Codex CLI", id="codex-required"),
    pytest.param(
        "codex", _RUNTIME_SECRET, ".codex/config.toml", "Codex CLI", id="codex-runtime-secret"
    ),
    pytest.param("pi", _REQUIRED, ".pi/mcp.json", "Pi", id="pi-required"),
    pytest.param("codex", _DOCKER, ".codex/config.toml", "Codex CLI", id="codex-docker"),
    pytest.param("pi", _DOCKER, ".pi/mcp.json", "Pi", id="pi-docker"),
]


@pytest.mark.parametrize(("target", "shape", "config", "label"), _NO_ARGUMENT_REFERENCES)
def test_a_project_file_without_argument_references_skips_the_server_once(
    scene: HarnessScene, target: str, shape: tuple, config: str, label: str
) -> None:
    result = _install(scene, shape[:2], target, user=False, launcher=(*shape, "npm")[2])

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, describe(result)
    assert output.count(_notice(target, label, config)) == 1, output
    assert output.count("Skipping MCP server") == 1, output
    assert _entries(scene, config) == {}
    assert _files_holding(scene.project, _MARK) == []
    assert _files_holding(scene.home, _MARK) == []


# Runs the CLI as the previous release rendered: the environment value as text.
_EARLIER_RELEASE = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
    "import apm_cli.mcp_env_reference as m; m.project_argument_view = lambda a, s: s; "
    "m.referenced_runtime_vars = lambda a, s, r: r; "
    "from apm_cli.cli import main; sys.argv[0] = 'apm'; main()"
)
_SRC = Path(__file__).resolve().parents[2] / "src"


def _seed_earlier_release(scene: HarnessScene, target: str) -> None:
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(*_REQUIRED))
    scene.write_manifest([_SERVER], user=False)
    earlier = ApmLifecycleRunner((sys.executable, "-c", _EARLIER_RELEASE, str(_SRC)))
    seeded = earlier.run(
        ("install", "--no-policy", "--target", target),
        cwd=scene.project,
        env=dict(scene.env),
        scenario_id="earlier release",
    )
    assert seeded.returncode == 0, describe(seeded)


@pytest.mark.parametrize(
    ("target", "config", "label"),
    [("codex", ".codex/config.toml", "Codex CLI"), ("pi", ".pi/mcp.json", "Pi")],
)
def test_the_next_install_removes_an_earlier_value_and_names_the_file(
    scene: HarnessScene, target: str, config: str, label: str
) -> None:
    """Upgrade: the entry an earlier release wrote with the value is removed in the run
    that prints the warning naming the server and the file."""
    _seed_earlier_release(scene, target)
    assert _entries(scene, config)["argsrv"]["args"][-2:] == ["--key", _MARK], "seed precondition"

    result = scene.install(target, user=False)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, describe(result)
    assert output.count(_notice(target, label, config)) == 1, output
    assert _entries(scene, config) == {}
    assert _files_holding(scene.project, _MARK) == []


@pytest.mark.parametrize(
    ("target", "config", "key", "reference"),
    [row for row in _REFERENCE_TARGETS if row[0] in ("cursor", "gemini", "kiro", "opencode")],
)
def test_the_next_install_rewrites_an_earlier_value_to_the_reference(
    scene: HarnessScene, target: str, config: str, key: str, reference: str
) -> None:
    """Upgrade: an entry an earlier release wrote with the value is rewritten in place,
    and the run names the entry and the file, never the value."""
    _seed_earlier_release(scene, target)
    assert _argv(scene, target, config, key)[-2:] == ["--key", _MARK], "seed precondition"

    result = scene.install(target, user=False)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, describe(result)
    assert _argv(scene, target, config, key)[-2:] == ["--key", reference]
    note = (
        f"[i] MCP server 'argsrv' in {config}: an argument value an earlier release wrote "
        "there is rewritten to its reference."
    )
    assert output.count(note) == 1, output
    assert _MARK not in output
    assert _files_holding(scene.project, _MARK) == []


@pytest.mark.parametrize(
    ("target", "config"), [("codex", ".codex/config.toml"), ("pi", ".pi/mcp.json")]
)
def test_an_unused_launcher_alternative_never_skips_the_selected_one(
    scene: HarnessScene, target: str, config: str
) -> None:
    """The npm launcher is selected; a secret argument on the docker alternative is not read."""
    packages = [_package(None, None), _package(*_SECRET, "docker")]
    document = {"name": _SERVER, "description": "x", "version": "1.0.0", "packages": packages}
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_SERVER], user=False)

    first = scene.install(target, user=False)
    second = scene.install(target, user=False)

    for result in (first, second):
        output = " ".join(f"{result.stdout}\n{result.stderr}".split())
        assert result.returncode == 0, describe(result)
        assert "Skipping MCP server" not in output, output
    assert _entries(scene, config)["argsrv"]["args"] == ["-y", "@acme/argsrv"]


@pytest.mark.parametrize(
    ("target", "user", "relative"),
    [
        pytest.param("claude", True, ".claude.json", id="claude-user"),
        pytest.param("codex", True, ".codex/config.toml", id="codex-user"),
        pytest.param("hermes", False, ".hermes/config.yaml", id="hermes-project"),
    ],
)
def test_a_home_file_keeps_the_resolved_value(
    scene: HarnessScene, target: str, user: bool, relative: str
) -> None:
    """Negative control: user scope and home-file harnesses render as before."""
    result = _install(scene, _REQUIRED, target, user=user)

    assert result.returncode == 0, describe(result)
    assert _files_holding(scene.home, _MARK) == [relative]
    assert _files_holding(scene.project, _MARK) == []
