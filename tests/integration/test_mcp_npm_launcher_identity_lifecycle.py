"""An npm MCP package named in its runtime arguments is launched once (#5881).

PROMISE: P-OWN-mcp-package-launcher -- one owner decides the MCP package
launcher argv; every harness writes the package operand once (source:
.apm/architecture/owners/hooks-integrations.json).
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project NET=loopback-registry
REGISTRY=npm RUNTIME_ARGS={bare, pinned}; TGT in {gemini, antigravity}, copilot
as the control.
"""

from __future__ import annotations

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


# Antigravity expands no references, so its user file carries the resolved value and
# its project file skips such a server (#5911); both are unchanged from v0.40.2.
_SECRET_ENV = {"gemini": "${API_TOKEN}", "antigravity": _CANARY}


@pytest.mark.parametrize(("target", "user"), [("gemini", False), ("antigravity", True)])
def test_a_secret_reference_in_launcher_arguments_is_written_as_before(
    scene: HarnessScene, target: str, user: bool
) -> None:
    """Not a regression: the launcher owner writes a secret-shaped argument and its
    environment entry byte-for-byte as v0.40.2 did, and the value set in the
    environment is printed nowhere and inlined nowhere it was not before."""
    scene.env["API_TOKEN"] = _CANARY
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_secret_document())
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    assert _CANARY not in result.stdout + result.stderr, describe(result)
    entry = next(iter(scene.servers(target, user=user).values()))
    assert entry["command"] == "npx", entry
    assert entry["args"] == ["-y", _PACKAGE, "--token", "${API_TOKEN}"], entry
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


# -- Optional and required variables left unset under CI=true (#5938 review, s8/s10/s11/s12)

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
}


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
    for name in ("plain8", "u", "p", "api_key", "plain12"):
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
    assert next(iter(servers.values()))["args"] == _UNSET_EXPECTED[(shape, target)], servers
    config = scene.config_path(target, user=user).read_text(encoding="utf-8")
    assert _P_SECRET not in config, config
