"""An npm MCP package named in its runtime arguments is launched once (#5881).

PROMISE: P-OWN-mcp-package-launcher -- one owner decides the MCP package
launcher argv; every harness writes the package operand once (source:
.apm/architecture/owners/hooks-integrations.json).
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project NET=loopback-registry
REGISTRY=npm RUNTIME_ARGS={bare, pinned}; TGT in {gemini, antigravity}, copilot
as the control.
"""

from __future__ import annotations

import json
import os
import select
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import HarnessScene, describe

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-package-launcher"),
]

_SERVER = "io.github.apm-fixture/npm-srv"
_PACKAGE = "@scope/srv"
_RUNTIME = {
    "bare": ([_PACKAGE], ["-y", _PACKAGE]),
    "pinned": (["-y", f"{_PACKAGE}@1.2.3"], ["-y", f"{_PACKAGE}@1.2.3"]),
}


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _document(runtime: list[str]) -> dict:
    return {
        "name": _SERVER,
        "description": "npm launcher fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": _PACKAGE,
                "runtimeHint": "npx",
                "transport": {"type": "stdio"},
                "runtimeArguments": [{"type": "positional", "value": v} for v in runtime],
            }
        ],
    }


@pytest.mark.parametrize("shape", list(_RUNTIME))
@pytest.mark.parametrize("target", ["gemini", "antigravity", "copilot"])
def test_a_package_named_in_its_runtime_arguments_is_launched_once(
    scene: HarnessScene, target: str, shape: str
) -> None:
    runtime, expected = _RUNTIME[shape]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(runtime))
    scene.write_manifest([_SERVER], user=False)

    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    servers = scene.servers(target, user=False)
    assert len(servers) == 1, servers
    entry = next(iter(servers.values()))
    assert entry["command"] == "npx", entry
    assert entry["args"] == expected, entry
    # I2: a converged repeat rewrites nothing.
    before = scene.config_path(target, user=False).read_bytes()
    assert scene.install(target, user=False).returncode == 0
    assert scene.config_path(target, user=False).read_bytes() == before


_CANARY = "CANARY-5938-not-for-config"


def _secret_document() -> dict:
    """A package whose runtime argument and environment carry a secret reference."""
    document = _document([])
    package = document["packages"][0]
    package["runtimeArguments"] = [{"type": "named", "name": "--token", "value": "${API_TOKEN}"}]
    package["environmentVariables"] = [{"name": "API_TOKEN", "isSecret": True, "isRequired": True}]
    return document


# Antigravity expands no references, so its user file carries the resolved value in
# env and in the argument (req-mf-013), and its project file skips such a server (#5911).
_SECRET_ENV = {"gemini": "${API_TOKEN}", "antigravity": _CANARY}
_SECRET_ARG = {"gemini": "${API_TOKEN}", "antigravity": _CANARY}


@pytest.mark.parametrize(("target", "user"), [("gemini", False), ("antigravity", True)])
def test_a_secret_reference_in_launcher_arguments_is_written_as_before(
    scene: HarnessScene, target: str, user: bool
) -> None:
    """The launcher owner writes a secret-shaped argument as a reference where the
    harness expands one and resolved where it expands none, and the value set in
    the environment is printed nowhere and stays out of the lockfiles."""
    scene.env["API_TOKEN"] = _CANARY
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_secret_document())
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    assert _CANARY not in result.stdout + result.stderr, describe(result)
    entry = next(iter(scene.servers(target, user=user).values()))
    assert entry["command"] == "npx", entry
    assert entry["args"] == ["-y", _PACKAGE, "--token", _SECRET_ARG[target]], entry
    assert entry["env"] == {"API_TOKEN": _SECRET_ENV[target]}, entry
    lock = (scene.home if user else scene.project) / ".apm" / "apm.lock.yaml"
    project_lock = scene.project / "apm.lock.yaml"
    for path in (lock, project_lock):
        assert not path.exists() or _CANARY not in path.read_text(encoding="utf-8"), path


# -- A secret package variable (#5938 review): Gemini writes a reference, Antigravity
# (which expands no references) keeps v0.40.2's resolved value in a private user file.

_SECRET_VAR = "ghp_5938SECRETVALUE0123456789abcdefABCD"


def _secret_variable_document() -> dict:
    document = _secret_document()
    document["packages"][0]["runtimeArguments"] = []
    document["packages"][0]["packageArguments"] = [
        {
            "type": "positional",
            "value": "{api_key}",
            "variables": {"api_key": {"isSecret": True, "isRequired": True}},
        }
    ]
    return document


def _files_holding(scene: HarnessScene, value: str) -> list[str]:
    return sorted(
        str(path)
        for root in (scene.project, scene.home)
        for path in root.rglob("*")
        if path.is_file() and value in path.read_text(encoding="utf-8", errors="ignore")
    )


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
def test_gemini_writes_a_secret_package_variable_as_a_reference(
    scene: HarnessScene, user: bool
) -> None:
    """Gemini expands ``${VAR}`` at launch, so a secret variable is written as a
    reference: the value is in no file and no output (v0.40.2 inlined it)."""
    scene.env["API_TOKEN"] = _CANARY
    scene.env["api_key"] = _SECRET_VAR
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_secret_variable_document())
    scene.write_manifest([_SERVER], user=user)

    result = scene.install("gemini", user=user, extra=["--verbose"])

    assert result.returncode == 0, describe(result)
    entry = next(iter(scene.servers("gemini", user=user).values()))
    assert entry["args"] == ["-y", _PACKAGE, "${api_key}"], entry
    assert _SECRET_VAR not in result.stdout + result.stderr, describe(result)
    assert _files_holding(scene, _SECRET_VAR) == []


@pytest.mark.parametrize("existing", [None, 0o600, 0o644], ids=["create", "update", "tighten"])
def test_antigravity_user_scope_keeps_resolved_values_in_a_private_file(
    scene: HarnessScene, existing: int | None
) -> None:
    """Antigravity expands no references, so its user file holds the resolved values,
    as in v0.40.2: written 0600 (created, updated, or tightened from a looser mode),
    and the value never printed (even with --verbose) or written anywhere else."""
    scene.env["API_TOKEN"] = _CANARY
    scene.env["api_key"] = _SECRET_VAR
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_secret_variable_document())
    scene.write_manifest([_SERVER], user=True)
    config = scene.config_path("antigravity", user=True)
    if existing is not None:
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("{}\n", encoding="utf-8")
        config.chmod(existing)

    result = scene.install("antigravity", user=True, extra=["--verbose"])

    assert result.returncode == 0, describe(result)
    entry = next(iter(scene.servers("antigravity", user=True).values()))
    assert entry["args"] == ["-y", _PACKAGE, _SECRET_VAR], entry
    assert entry["env"] == {"API_TOKEN": _CANARY}, entry
    assert config.stat().st_mode & 0o777 == 0o600, oct(config.stat().st_mode)
    assert _SECRET_VAR not in result.stdout + result.stderr, describe(result)
    assert _files_holding(scene, _SECRET_VAR) == [str(config)]


# -- An optional secret variable left unset (#5938 review, s6): CI=true skips the
# prompt. Gemini and Antigravity write it as v0.40.2 did (an empty value); Copilot is
# unchanged (a reference). Antigravity's project file skips an env-sourced server.

_UNSET_OPTIONAL = {
    ("gemini", False): ["-y", _PACKAGE, "--opt", ""],
    ("gemini", True): ["-y", _PACKAGE, "--opt", ""],
    ("antigravity", False): None,
    ("antigravity", True): ["-y", _PACKAGE, "--opt", ""],
    ("copilot", False): ["-y", _PACKAGE, "--opt", "${maybe}"],
    ("copilot", True): ["-y", _PACKAGE, "--opt", "${maybe}"],
}


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("target", ["gemini", "antigravity", "copilot"])
def test_an_unset_optional_secret_argument_is_written_as_before(
    scene: HarnessScene, target: str, user: bool
) -> None:
    document = _secret_document()
    document["packages"][0]["runtimeArguments"] = []
    document["packages"][0]["packageArguments"] = [
        {
            "type": "named",
            "name": "--opt",
            "value": "{maybe}",
            "isRequired": False,
            "variables": {"maybe": {"isSecret": True}},
        }
    ]
    scene.env["API_TOKEN"] = _CANARY
    scene.env["CI"] = "true"
    scene.env.pop("maybe", None)
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    servers = scene.servers(target, user=user)
    expected = _UNSET_OPTIONAL[(target, user)]
    if expected is None:
        assert servers == {}, servers
    else:
        assert next(iter(servers.values()))["args"] == expected, servers


# -- Optional and required variables left unset under CI=true (#5938 review, s8/s10-s15)

_P_SECRET = "PSECRET-5938-not-for-config"
_UNSET_SHAPES = {
    # s8: an optional plain variable left unset is written as v0.40.2 did on every target.
    "s8": (
        [
            {
                "type": "named",
                "name": "--opt",
                "value": "{plain8}",
                "isRequired": False,
                "variables": {"plain8": {}},
            }
        ],
        {},
    ),
    # s10: one of two optional secret variables is set: Gemini keeps references.
    "s10": (
        [
            {
                "type": "named",
                "name": "--auth",
                "value": "{u}:{p}",
                "isRequired": False,
                "variables": {"u": {"isSecret": True}, "p": {"isSecret": True}},
            }
        ],
        {"p": _P_SECRET},
    ),
    # s11: a required secret variable left unset is a reference, never an empty value.
    "s11": (
        [
            {
                "type": "positional",
                "value": "{api_key}",
                "variables": {"api_key": {"isSecret": True, "isRequired": True}},
            }
        ],
        {},
    ),
    # s13: a plain variable set beside an optional plain one left unset: the unset one
    # is empty, never its {name} template (req-mf-023).
    "s13": (
        [
            {
                "type": "named",
                "name": "--o13",
                "value": "{a13}:{o13}",
                "variables": {"a13": {}, "o13": {"isRequired": False}},
            }
        ],
        {"a13": "A13VAL"},
    ),
    # s14: the same beside a required plain one left unset: v0.40.2's bytes.
    "s14": (
        [
            {
                "type": "named",
                "name": "--o14",
                "value": "{a14}:{r14}",
                "variables": {"a14": {}, "r14": {}},
            }
        ],
        {"a14": "A14VAL"},
    ),
    # s15: a supplied plain variable beside a supplied secret: the secret stays a reference.
    "s15": (
        [
            {
                "type": "named",
                "name": "--o15",
                "value": "{v15}:{p}",
                "variables": {"v15": {}, "p": {"isSecret": True}},
            }
        ],
        {"v15": "V15VAL", "p": _P_SECRET},
    ),
    # s12: a required plain variable left unset is written as v0.40.2 did, not refused.
    "s12": (
        [
            {
                "type": "named",
                "name": "--opt",
                "value": "{plain12}",
                "variables": {"plain12": {"isRequired": True}},
            }
        ],
        {},
    ),
}
_UNSET_EXPECTED = {
    ("s8", "gemini"): ["-y", _PACKAGE, "--opt", ""],
    ("s8", "antigravity"): ["-y", _PACKAGE, "--opt", ""],
    ("s8", "copilot"): ["-y", _PACKAGE],
    ("s10", "gemini"): ["-y", _PACKAGE, "--auth", "${u}:${p}"],
    ("s11", "gemini"): ["-y", _PACKAGE, "${api_key}"],
    ("s12", "gemini"): ["-y", _PACKAGE, "--opt", ""],
    ("s12", "antigravity"): ["-y", _PACKAGE, "--opt", ""],
    ("s13", "gemini"): ["-y", _PACKAGE, "--o13", "A13VAL:"],
    ("s14", "gemini"): ["-y", _PACKAGE, "--o14", "A14VAL:"],
    ("s15", "gemini"): ["-y", _PACKAGE, "--o15", "V15VAL:${p}"],
}
# At project scope a value read from the environment is written as its reference (#6557).
_PROJECT_UNSET_EXPECTED = {
    ("s13", "gemini"): ["-y", _PACKAGE, "--o13", "${a13}:"],
    ("s14", "gemini"): ["-y", _PACKAGE, "--o14", "${a14}:"],
    ("s15", "gemini"): ["-y", _PACKAGE, "--o15", "${v15}:${p}"],
}


def _unset_expected(shape: str, target: str, user: bool) -> list[str]:
    project = {} if user else _PROJECT_UNSET_EXPECTED
    return project.get((shape, target), _UNSET_EXPECTED[(shape, target)])


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize(
    ("shape", "target"),
    [
        ("s8", "gemini"),
        ("s8", "antigravity"),
        ("s8", "copilot"),
        ("s10", "gemini"),
        ("s11", "gemini"),
        ("s12", "gemini"),
        ("s12", "antigravity"),
        ("s13", "gemini"),
        ("s14", "gemini"),
        ("s15", "gemini"),
    ],
)
def test_an_unset_launcher_variable_is_written_as_ruled(
    scene: HarnessScene, shape: str, target: str, user: bool
) -> None:
    arguments, env = _UNSET_SHAPES[shape]
    document = _secret_document()
    document["packages"][0]["runtimeArguments"] = []
    document["packages"][0]["packageArguments"] = arguments
    scene.env["API_TOKEN"] = _CANARY
    scene.env["CI"] = "true"
    for name in ("plain8", "u", "p", "api_key", "plain12", "a13", "o13", "a14", "r14", "v15"):
        scene.env.pop(name, None)
    scene.env.update(env)
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user, extra=["--verbose"])

    assert result.returncode == 0, describe(result)
    assert _P_SECRET not in result.stdout + result.stderr, describe(result)
    servers = scene.servers(target, user=user)
    if target == "antigravity" and not user:
        # Its project file skips a server with an environment-sourced value (#5911).
        assert servers == {}, servers
        return
    assert next(iter(servers.values()))["args"] == _unset_expected(shape, target, user), servers
    config = scene.config_path(target, user=user).read_text(encoding="utf-8")
    assert _P_SECRET not in config, config


_NON_INTERACTIVE = ("CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE", "APM_E2E_TESTS")


def _install_at_a_terminal(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
    """Run *argv* on a real pseudo-terminal, pressing Enter at every prompt."""
    pty = pytest.importorskip("pty")
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - the child execs
        os.chdir(cwd)
        os.execve(argv[0], argv, env)  # noqa: S606 - the CLI under test, by path
    output, enters, idle_since, deadline = b"", 0, time.monotonic(), time.monotonic() + 120
    while time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.2)
        chunk = b""
        if ready:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            output, idle_since = output + chunk, time.monotonic()
        elif time.monotonic() - idle_since > 1.0 and enters < 4:
            os.write(fd, b"\r")
            enters, idle_since = enters + 1, time.monotonic()
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), output.decode("utf-8", "replace")


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("shape", ["s13", "s14"])
def test_a_plain_variable_beside_an_unset_one_installs_at_a_terminal(
    scene: HarnessScene, apm_binary_path: Path, shape: str, user: bool
) -> None:
    """A terminal user pressing Enter at the prompt gets v0.40.2's bytes too."""
    arguments, env = _UNSET_SHAPES[shape]
    document = _secret_document()
    document["packages"][0]["runtimeArguments"] = []
    document["packages"][0]["packageArguments"] = arguments
    scene.env["API_TOKEN"] = _CANARY
    for name in (*_NON_INTERACTIVE, "a13", "o13", "a14", "r14"):
        scene.env.pop(name, None)
    scene.env.update(env)
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(document)
    scene.write_manifest([_SERVER], user=user)
    argv = [str(apm_binary_path), "install", "--no-policy", "--target", "gemini"]

    rc, output = _install_at_a_terminal(
        [*argv, "--global"] if user else argv, scene.project, scene.env
    )

    assert rc == 0, output
    assert "Traceback" not in output, output
    config = json.loads(scene.config_path("gemini", user=user).read_text(encoding="utf-8"))
    entry = next(iter(config["mcpServers"].values()))
    assert entry["args"] == _unset_expected(shape, "gemini", user), config


# -- A secret marker that is not a boolean (#5938 review, s16-s19): Gemini reads a
# truthy one as secret (a reference) and a null one as plain (v0.40.1's bytes); the
# shared owner keeps refusing it for Copilot, and Antigravity keeps v0.40.1's bytes.
_MARKERS = {
    "s16": {"isSecret": "true"},
    "s17": {"isSecret": 1},
    "s18": {"isSecret": None},
    "s19": {"isSecret": None, "is_secret": True},
}
_MARKER_VALUE = "MARKER-5938-value"


def _marker_document(metadata: dict) -> dict:
    document = _secret_document()
    document["packages"][0]["runtimeArguments"] = []
    document["packages"][0]["packageArguments"] = [
        {"type": "named", "name": "--tok", "value": "{k}", "variables": {"k": metadata}}
    ]
    return document


_MARKER_EXPECTED = {
    ("s16", "gemini"): (0, "${k}"),
    ("s17", "gemini"): (0, "${k}"),
    ("s18", "gemini"): (0, _MARKER_VALUE),
    ("s16", "copilot"): (1, None),
    ("s17", "copilot"): (1, None),
    ("s18", "copilot"): (1, None),
    ("s16", "vscode"): (1, None),
    ("s17", "vscode"): (1, None),
    ("s18", "vscode"): (1, None),
    ("s16", "antigravity"): (0, _MARKER_VALUE),
    ("s17", "antigravity"): (0, _MARKER_VALUE),
    ("s18", "antigravity"): (0, _MARKER_VALUE),
    ("s19", "gemini"): (0, "${k}"),
    ("s19", "copilot"): (1, None),
    ("s19", "vscode"): (1, None),
    ("s19", "antigravity"): (0, _MARKER_VALUE),
}


@pytest.mark.parametrize(
    ("target", "user"),
    [
        ("gemini", False),
        ("gemini", True),
        ("copilot", False),
        ("vscode", False),
        ("antigravity", True),
    ],
)
@pytest.mark.parametrize("shape", list(_MARKERS))
def test_a_non_boolean_secret_marker_is_written_as_ruled(
    scene: HarnessScene, shape: str, target: str, user: bool
) -> None:
    rc, written = _MARKER_EXPECTED[(shape, target)]
    if (shape, target, user) == ("s18", "gemini", False):
        written = "${k}"  # k is read from the environment: a project file holds its reference
    scene.env["API_TOKEN"] = _CANARY
    scene.env["CI"] = "true"
    scene.env["k"] = _MARKER_VALUE
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_marker_document(_MARKERS[shape]))
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == rc, describe(result)
    assert _MARKER_VALUE not in result.stdout + result.stderr, describe(result)
    path = scene.config_path(target, user=user)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    if written is None:
        assert _MARKER_VALUE not in config, config
        return
    entry = next(iter(scene.servers(target, user=user).values()))
    assert entry["args"] == ["-y", _PACKAGE, "--tok", written], config
    if written != _MARKER_VALUE:
        assert _MARKER_VALUE not in config, config
