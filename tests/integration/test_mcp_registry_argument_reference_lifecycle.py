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
import shlex
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import SIGNAL_DIRS, HarnessScene, describe
from tests.utils.apm_launcher import apm_command, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.user_scope_remedy import printed_user_scope_remedies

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


_LABELS = {
    "claude": "Claude Code",
    "copilot": "Copilot CLI",
    "cursor": "Cursor",
    "gemini": "Gemini CLI",
    "kiro": "Kiro",
    "opencode": "OpenCode",
}
_REWRITTEN = "an argument value an earlier release wrote there is rewritten to its reference"


def _unset(target: str) -> str:
    return (
        "its argument variable FOO is not set, so its reference is written: "
        f"set FOO in the environment before starting {_LABELS[target]}"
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
        "literal, or, to install it at user scope, set FOO in the environment, then run: "
        f"apm install -g --mcp {_SERVER} --target {target}"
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


def _follow(scene: HarnessScene, skipped, declaration: dict | str) -> CommandResult:
    """Do exactly what the skip notice prints, then run its command."""
    found = printed_user_scope_remedies(skipped.stdout + skipped.stderr)
    assert len(found) == 1, repr(skipped.stdout + skipped.stderr)
    [remedy] = found
    if remedy.variables:
        for variable in remedy.variables.split(", "):
            scene.env[variable] = _MARK
    if remedy.manifest:
        assert Path(remedy.manifest) == scene.isolated.config_root / "apm.yml", remedy
        scene.write_manifest([declaration], user=True)
    return scene.run(*shlex.split(remedy.command)[1:])


def _user_entry(scene: HarnessScene, target: str) -> dict:
    [entry] = [v for k, v in scene.servers(target, user=True).items() if k.endswith("argsrv")]
    return entry


_REMEDY_TARGETS = [("codex", ".codex/config.toml"), ("pi", ".pi/mcp.json")]


@pytest.mark.parametrize("variable", ["set", "unset"])
@pytest.mark.parametrize(("target", "config"), _REMEDY_TARGETS)
def test_the_printed_user_scope_remedy_installs_the_skipped_server(
    scene: HarnessScene, target: str, config: str, variable: str
) -> None:
    """The skip notice's user-scope step, followed exactly as printed, installs the server
    the project file could not hold; with the required variable unset, the step names it
    (#6673, Refs #6617)."""
    if variable == "unset":
        scene.env.pop("FOO")
    skipped = _install(scene, _REQUIRED, target, user=False)
    assert skipped.returncode == 0, describe(skipped)

    remedy = _follow(scene, skipped, _SERVER)

    assert remedy.returncode == 0, describe(remedy)
    assert _user_entry(scene, target), describe(remedy)
    assert _entries(scene, config) == {}


def test_the_printed_user_scope_remedy_keeps_the_declared_package(scene: HarnessScene) -> None:
    """A declaration's package: selection survives the user-scope remedy: the server
    installs with the declared PyPI launcher, not the registry's first (npm) package."""
    npm, pypi = _package(*_REQUIRED, "npm"), _package(*_REQUIRED, "pypi")
    document = {**_document(*_REQUIRED), "packages": [npm, pypi]}
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    declaration = {"name": _SERVER, "package": "pypi"}
    scene.write_manifest([declaration], user=False)
    skipped = scene.install("codex", user=False)
    assert skipped.returncode == 0, describe(skipped)
    assert "Skipping MCP server" in skipped.stdout + skipped.stderr, repr(skipped.stdout)

    remedy = _follow(scene, skipped, declaration)

    assert remedy.returncode == 0, describe(remedy)
    assert _user_entry(scene, "codex")["command"] == "uvx", describe(remedy)


# Preloaded into the shipped apm command: the previous release's rendering, which
# wrote the environment value as text.
_EARLIER_RELEASE = (
    "import apm_cli.mcp_env_reference as m\n"
    "m.project_argument_view = lambda a, s: s\n"
    "m.referenced_runtime_vars = lambda a, s, r: r\n"
    "m._unset_required = lambda p, r: []\n"
)


def _seed_earlier_release(scene: HarnessScene, target: str, value: str = _MARK) -> None:
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(*_REQUIRED))
    scene.write_manifest([_SERVER], user=False)
    env = {**scene.env, "FOO": value}
    earlier = ApmLifecycleRunner(apm_command(instrumented=True))
    seeded = earlier.run(
        ("install", "--no-policy", "--target", target),
        cwd=scene.project,
        env=preloaded_env(env, _EARLIER_RELEASE, scene.isolated.root / "earlier-release"),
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
    note = f"[!] MCP server '{_SERVER}' in {config}: {_REWRITTEN}."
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


_REWRITE_TARGETS = [
    row for row in _REFERENCE_TARGETS if row[0] in ("cursor", "gemini", "kiro", "opencode")
]
_EARLIER_VALUE = "zz-earlier-value-41"


@pytest.mark.parametrize("now", ["unset", "rotated"])
@pytest.mark.parametrize(("target", "config", "key", "reference"), _REWRITE_TARGETS)
def test_an_earlier_value_is_rewritten_whatever_the_environment_holds_now(
    scene: HarnessScene, target: str, config: str, key: str, reference: str, now: str
) -> None:
    """Upgrade: the earlier value is replaced by the reference when the variable is now
    unset or holds another value; one warning names the entry and the file."""
    _seed_earlier_release(scene, target, _EARLIER_VALUE)
    assert _argv(scene, target, config, key)[-2:] == ["--key", _EARLIER_VALUE], "seed precondition"
    if now == "unset":
        scene.env.pop("FOO")

    result = scene.install(target, user=False)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, describe(result)
    if now == "unset" and target == "gemini":
        # Gemini writes an unset launcher variable empty (#5938, req-mf-023).
        reference = ""
        detail = (
            "an argument value an earlier release wrote there is removed (its variable is unset)"
        )
    else:
        detail = f"{_REWRITTEN}; {_unset(target)}" if now == "unset" else _REWRITTEN
    assert _argv(scene, target, config, key)[-2:] == ["--key", reference]
    note = f"[!] MCP server '{_SERVER}' in {config}: {detail}."
    assert output.count(note) == 1, output
    assert output.count(f"MCP server '{_SERVER}' in {config}") == 1, output
    assert _EARLIER_VALUE not in output and _MARK not in output
    assert _files_holding(scene.project, _EARLIER_VALUE) == []
    assert _files_holding(scene.project, _MARK) == []


@pytest.mark.parametrize(
    ("target", "config", "key", "reference"),
    # Gemini writes an unset launcher variable empty (#5938, req-mf-023).
    [row for row in _REFERENCE_TARGETS if row[0] not in ("copilot", "gemini")],
)
def test_an_unset_required_variable_is_written_as_a_reference_with_a_warning(
    scene: HarnessScene, target: str, config: str, key: str, reference: str
) -> None:
    scene.env.pop("FOO")

    result = _install(scene, _REQUIRED, target, user=False)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, describe(result)
    assert _argv(scene, target, config, key)[-2:] == ["--key", reference]
    warning = f"[!] MCP server '{_SERVER}' in {config}: {_unset(target)}."
    assert output.count(warning) == 1, output
    assert output.count(f"MCP server '{_SERVER}' in {config}") == 1, output


@pytest.mark.parametrize(
    ("target", "config", "label"),
    [("codex", ".codex/config.toml", "Codex CLI"), ("pi", ".pi/mcp.json", "Pi")],
)
def test_an_unset_required_variable_skips_the_server_once(
    scene: HarnessScene, target: str, config: str, label: str
) -> None:
    scene.env.pop("FOO")

    result = _install(scene, _REQUIRED, target, user=False)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 0, describe(result)
    assert output.count(_notice(target, label, config)) == 1, output
    assert output.count("Skipping MCP server") == 1, output
    assert _entries(scene, config) == {}


@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_an_unset_required_variable_at_user_scope_fails_as_before(
    scene: HarnessScene, target: str
) -> None:
    """Negative control: user scope keeps failing the server when the variable is unset."""
    scene.env.pop("FOO")

    result = _install(scene, _REQUIRED, target, user=True)

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert result.returncode == 1, describe(result)
    assert f"{_SERVER} installation failed for {target}" in output, output
    assert scene.servers(target, user=True) == {}


def _server(name: str, identifier: str, argument: dict) -> dict:
    package = {**_LAUNCHERS["npm"], "identifier": identifier, "version": "1.0.0"}
    package.update({"transport": {"type": "stdio"}, "packageArguments": [argument]})
    return {"name": name, "description": "x", "version": "1.0.0", "packages": [package]}


@pytest.mark.parametrize(
    ("target", "config", "expected"),
    [
        ("claude", ".mcp.json", {"a": ["--key", "${FOO}"], "b": ["--key=${FOO}"]}),
        ("cursor", ".cursor/mcp.json", {"a": ["--key", "${env:FOO}"], "b": ["--key=${env:FOO}"]}),
        ("codex", ".codex/config.toml", {}),
    ],
)
def test_a_server_never_fills_a_template_from_another_servers_value(
    scene: HarnessScene, target: str, config: str, expected: dict
) -> None:
    """Server A declares FOO; server B spells {FOO} without declaring it."""
    declared = {"type": "named", "name": "--key", "value": "{FOO}", "variables": {"FOO": {}}}
    servers = [
        _server("io.github.apm-fixture/a", "@acme/a", declared),
        _server(
            "io.github.apm-fixture/b", "@acme/b", {"type": "positional", "value": "--key={FOO}"}
        ),
    ]
    # One registry: runtime values are collected once for the servers it serves.
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(*servers)
    scene.write_manifest([s["name"] for s in servers], user=False)

    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    entries = _entries(scene, config)
    written = {name: entry["args"][2:] for name, entry in entries.items()}
    assert written == expected, entries
    assert _files_holding(scene.project, _MARK) == []
    assert _files_holding(scene.home, _MARK) == []


# Each apm.yml-authored server entry as the previous release wrote it (QL driver on
# main, FOO set). No registry server declares FOO, so no runtime value is collected.
_AUTHORED_ARGS = {"dollar": "--key=${FOO}", "template": "--key={FOO}"}
_AUTHORED_ENTRIES_ON_MAIN = {
    ("claude", False, "dollar"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${FOO}"],
    },
    ("claude", False, "template"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("claude", True, "dollar"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${FOO}"],
    },
    ("claude", True, "template"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("codex", False, "template"): {
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
        "env": {},
    },
    ("codex", True, "dollar"): {
        "command": "npx",
        "args": ["-y", "pkg", "--key=zz-marker-41"],
        "env": {},
    },
    ("codex", True, "template"): {
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
        "env": {},
    },
    ("copilot", False, "dollar"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${FOO}"],
    },
    ("copilot", False, "template"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("copilot", True, "dollar"): {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${FOO}"],
    },
    ("copilot", True, "template"): {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("cursor", False, "dollar"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${env:FOO}"],
    },
    ("cursor", False, "template"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("cursor", True, "dollar"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${env:FOO}"],
    },
    ("cursor", True, "template"): {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("gemini", False, "dollar"): {"command": "npx", "args": ["-y", "pkg", "--key=${FOO}"]},
    ("gemini", False, "template"): {"command": "npx", "args": ["-y", "pkg", "--key={FOO}"]},
    ("gemini", True, "dollar"): {"command": "npx", "args": ["-y", "pkg", "--key=${FOO}"]},
    ("gemini", True, "template"): {"command": "npx", "args": ["-y", "pkg", "--key={FOO}"]},
    ("kiro", False, "dollar"): {"command": "npx", "args": ["-y", "pkg", "--key=${FOO}"]},
    ("kiro", False, "template"): {"command": "npx", "args": ["-y", "pkg", "--key={FOO}"]},
    ("kiro", True, "dollar"): {"command": "npx", "args": ["-y", "pkg", "--key=${FOO}"]},
    ("kiro", True, "template"): {"command": "npx", "args": ["-y", "pkg", "--key={FOO}"]},
    ("opencode", False, "dollar"): {
        "type": "local",
        "enabled": True,
        "command": ["npx", "-y", "pkg", "--key={env:FOO}"],
    },
    ("opencode", False, "template"): {
        "type": "local",
        "enabled": True,
        "command": ["npx", "-y", "pkg", "--key={FOO}"],
    },
    ("opencode", True, "dollar"): {
        "type": "local",
        "enabled": True,
        "command": ["npx", "-y", "pkg", "--key={env:FOO}"],
    },
    ("opencode", True, "template"): {
        "type": "local",
        "enabled": True,
        "command": ["npx", "-y", "pkg", "--key={FOO}"],
    },
    ("windsurf", False, "dollar"): {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${FOO}"],
    },
    ("windsurf", False, "template"): {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
    ("windsurf", True, "dollar"): {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "pkg", "--key=${FOO}"],
    },
    ("windsurf", True, "template"): {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "pkg", "--key={FOO}"],
    },
}


@pytest.mark.parametrize(("target", "user", "kind"), sorted(_AUTHORED_ENTRIES_ON_MAIN))
def test_a_server_authored_in_apm_yml_renders_as_before(
    scene: HarnessScene, target: str, user: bool, kind: str
) -> None:
    """Control: an apm.yml server receives no runtime value and keeps main's bytes."""
    server = {
        "name": "argsrv",
        "registry": False,
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "pkg", _AUTHORED_ARGS[kind]],
    }
    scene.write_manifest([server], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    expected = _AUTHORED_ENTRIES_ON_MAIN[(target, user, kind)]
    assert scene.servers(target, user=user) == {"argsrv": expected}


def _two_servers(scene: HarnessScene, *, user: bool) -> None:
    declared = {"type": "named", "name": "--key", "value": "{FOO}", "variables": {"FOO": {}}}
    servers = [
        _server("io.github.apm-fixture/a", "@acme/a", declared),
        _server(
            "io.github.apm-fixture/b", "@acme/b", {"type": "positional", "value": "--key={FOO}"}
        ),
    ]
    # One registry: runtime values are collected once for the servers it serves.
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(*servers)
    scene.write_manifest([s["name"] for s in servers], user=user)


@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "windsurf"])
def test_a_user_scope_server_never_fills_a_template_from_another_servers_value(
    scene: HarnessScene, target: str
) -> None:
    """User scope: server A's own value renders as before; B's undeclared {FOO} stays
    unresolved and never receives A's value."""
    _two_servers(scene, user=True)

    result = scene.install(target, user=True)

    assert result.returncode == 0, describe(result)
    servers = scene.servers(target, user=True)
    assert servers["a"]["args"][-2:] == ["--key", _MARK], servers
    assert servers["b"]["args"][-1] == "--key={FOO}", servers
    assert _files_holding(scene.project, _MARK) == []


_OWN_VALUE_ENTRIES = {
    "claude": {"type": "stdio", "command": "npx", "args": ["-y", "@acme/argsrv", "--key", _MARK]},
    "cursor": {"type": "stdio", "command": "npx", "args": ["-y", "@acme/argsrv", "--key", _MARK]},
    "codex": {"command": "npx", "args": ["-y", "@acme/argsrv", "--key", _MARK], "env": {}},
    "windsurf": {
        "type": "local",
        "tools": ["*"],
        "id": "",
        "command": "npx",
        "args": ["-y", "@acme/argsrv", "--key", _MARK],
    },
}


@pytest.mark.parametrize("target", sorted(_OWN_VALUE_ENTRIES))
def test_a_user_scope_server_renders_its_own_declared_value_as_before(
    scene: HarnessScene, target: str
) -> None:
    """Control: the entry equals what the previous release wrote for this declaration."""
    result = _install(scene, _REQUIRED, target, user=True)

    assert result.returncode == 0, describe(result)
    assert scene.servers(target, user=True) == {"argsrv": _OWN_VALUE_ENTRIES[target]}


@pytest.mark.parametrize(
    ("target", "config"), [("codex", ".codex/config.toml"), ("pi", ".pi/mcp.json")]
)
def test_a_declared_secret_no_argument_uses_keeps_the_server(
    scene: HarnessScene, target: str, config: str
) -> None:
    """A secret variable that no argument template spells is never read for the server."""
    unused = {"type": "positional", "value": "--stdio", "variables": {"BAR": {"isSecret": True}}}
    document = _server(_SERVER, "@acme/argsrv", unused)
    scene.env["BAR"] = _MARK
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_SERVER], user=False)

    first = scene.install(target, user=False)
    second = scene.install(target, user=False)

    for result in (first, second):
        output = " ".join(f"{result.stdout}\n{result.stderr}".split())
        assert result.returncode == 0, describe(result)
        assert "Skipping MCP server" not in output, output
    assert _entries(scene, config)["argsrv"]["args"] == ["-y", "@acme/argsrv", "--stdio"]
    assert _files_holding(scene.project, _MARK) == []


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
