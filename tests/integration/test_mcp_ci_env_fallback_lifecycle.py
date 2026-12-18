"""In CI, a dependency's registry server gets no APM-held token for its own variables.

PROMISE: P-INV-I7 -- nothing is skipped silently: a required variable APM does
not fill is named once (source: .agents/skills/apm-lifecycle-tests, I7).
CELL: OP=install SRC=registry PRIM=mcp SCOPE=project|user DEPTH=1 GATE=ci
NET=loopback-registry; TGT parametrized over every MCP-capable shipped target.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from tests.integration._harness_output_kit import HarnessScene, describe, warning_segments
from tests.utils.user_scope_remedy import (
    REGISTRY_SLOT,
    printed_user_scope_remedies,
    registry_flag,
    same_registry,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_SENTINEL = "apm-ci-token-sentinel-5773"
_SERVER = "io.github.apm-fixture/acme"
# Targets that write the resolved value (not a reference) name an unset variable.
_VALUE_TARGETS = {"antigravity", "claude", "codex", "copilot", "hermes", "windsurf"}
# A project file that cannot reference the environment skips the server instead
# (#5911): one [!] line names it and nothing is written for it.
_SKIPPED_CELLS = {("antigravity", False)}


# The skip line up to its remedy's --registry flag; the URL is compared parsed.
_SKIP_LINE = (
    f"[!] Skipping MCP server '{_SERVER}' for antigravity: its env value comes from the "
    "environment, and this project file cannot reference environment variables; nothing "
    "was written for it. Add it in Antigravity's own settings, or, to install it at user "
    f"scope, run: apm install -g --mcp {_SERVER} --target antigravity --registry "
)


_CELLS = [
    *(
        pytest.param(target, False, id=f"{target}-project")
        for target in (
            "antigravity",
            "claude",
            "codex",
            "copilot",
            "cursor",
            "gemini",
            "hermes",
            "kiro",
            "opencode",
            "windsurf",
        )
    ),
    pytest.param("claude", True, id="claude-user"),
]


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _registry_document(variable: str = "ACME_API_KEY") -> dict:
    return {
        "name": _SERVER,
        "description": "acme fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@acme/mcp",
                "transport": {"type": "stdio"},
                "environmentVariables": [
                    {"name": variable, "required": True, "description": "acme key"}
                ],
            }
        ],
    }


def _dependency(scene: HarnessScene, registry: str) -> Path:
    root = scene.isolated.work_root / "acme-dep"
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / ".apm" / "instructions" / "x.instructions.md").write_text("# x\n", "utf-8")
    manifest = {
        "name": "acme-dep",
        "version": "1.0.0",
        "dependencies": {"mcp": [{"name": _SERVER, "registry": registry}]},
    }
    (root / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    return root


def _files_holding(roots: tuple[Path, ...], needle: str) -> list[str]:
    found = []
    for root in roots:
        for path in root.rglob("*"):
            if path.is_file() and needle.encode() in path.read_bytes():
                found.append(str(path))
    return found


@pytest.mark.parametrize(("target", "user"), _CELLS)
def test_a_dependency_registry_server_gets_no_token_in_ci(
    scene: HarnessScene, target: str, user: bool
) -> None:
    registry = scene.start_registry(_registry_document())
    dep = _dependency(scene, registry)
    scene.write_manifest([], user=user, dependencies={"apm": [dep.as_posix()]})
    for marker in ("ACME_API_KEY", "GITHUB_APM_PAT", "GH_TOKEN", "APM_E2E_TESTS"):
        scene.env.pop(marker, None)
    scene.env.update({"CI": "true", "GITHUB_TOKEN": _SENTINEL, "MCP_REGISTRY_ALLOW_HTTP": "1"})

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    assert _files_holding((scene.project, scene.home), _SENTINEL) == []
    assert _SENTINEL not in result.stdout + result.stderr
    named = [s for s in warning_segments(result) if "ACME_API_KEY" in s]
    if (target, user) in _SKIPPED_CELLS:
        output = " ".join(f"{result.stdout}\n{result.stderr}".split())
        assert output.count(_SKIP_LINE) == 1, describe(result)
        [remedy] = printed_user_scope_remedies(result.stdout + result.stderr)
        printed, argv = registry_flag(remedy.command)
        assert argv == [
            *("apm", "install", "-g", "--mcp", _SERVER),
            *("--target", target, "--registry", REGISTRY_SLOT),
        ], argv
        assert same_registry(printed, registry), remedy.command
        assert named == [], describe(result)
        config = scene.project / ".agents" / "mcp_config.json"
        written = config.read_text(encoding="utf-8") if config.is_file() else ""
        assert _SERVER not in written, written
        return
    assert len(named) == (1 if target in _VALUE_TARGETS else 0), describe(result)


def test_the_printed_user_scope_remedy_installs_the_skipped_server(scene: HarnessScene) -> None:
    """The skip line's user-scope command, run exactly as printed where it prints (no
    user manifest), installs the server the project file could not hold (#6673)."""
    dep = _dependency(scene, scene.start_registry(_registry_document()))
    scene.write_manifest([], user=False, dependencies={"apm": [dep.as_posix()]})
    for marker in ("ACME_API_KEY", "GITHUB_APM_PAT", "GH_TOKEN", "APM_E2E_TESTS"):
        scene.env.pop(marker, None)
    scene.env.update({"CI": "true", "GITHUB_TOKEN": _SENTINEL, "MCP_REGISTRY_ALLOW_HTTP": "1"})
    skipped = scene.install("antigravity", user=False)
    assert skipped.returncode == 0, describe(skipped)
    [printed] = printed_user_scope_remedies(skipped.stdout + skipped.stderr)
    assert printed.manifest is None, printed
    assert not (scene.isolated.config_root / "apm.yml").exists()

    remedy = scene.run(*shlex.split(printed.command)[1:])

    assert remedy.returncode == 0, describe(remedy)
    installed = [key for key in scene.servers("antigravity", user=True) if key.endswith("acme")]
    assert installed, describe(remedy)
    assert _files_holding((scene.project, scene.home), _SENTINEL) == []


def test_an_unset_variable_is_named_in_printable_ascii(scene: HarnessScene) -> None:
    document = _registry_document("ACME_\u00c9_KEY")
    dep = _dependency(scene, scene.start_registry(document))
    scene.write_manifest([], user=False, dependencies={"apm": [dep.as_posix()]})
    scene.env.pop("APM_E2E_TESTS", None)
    scene.env.update({"CI": "true", "MCP_REGISTRY_ALLOW_HTTP": "1"})

    result = scene.install("windsurf", user=False)

    assert result.returncode == 0, describe(result)
    named = [s for s in warning_segments(result) if "ACME_?_KEY" in s]
    assert len(named) == 1, describe(result)
    assert all(ord(char) < 0x80 for char in "".join(named)), named


_GITHUB = "io.github.github/github-mcp-server"
_GITHUB_VAR = "GITHUB_PERSONAL_ACCESS_TOKEN"


def _github_document() -> dict:
    document = _registry_document(_GITHUB_VAR)
    document["name"] = _GITHUB
    document["packages"][0]["identifier"] = "@github/github-mcp-server"
    return document


def _ci_with_sentinel(scene: HarnessScene) -> None:
    for marker in (_GITHUB_VAR, "GITHUB_APM_PAT", "GH_TOKEN", "APM_E2E_TESTS"):
        scene.env.pop(marker, None)
    scene.env.update({"CI": "true", "GITHUB_TOKEN": _SENTINEL, "MCP_REGISTRY_ALLOW_HTTP": "1"})


def _github_dependency(scene: HarnessScene, entry: dict) -> Path:
    root = scene.isolated.work_root / "gh-dep"
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / ".apm" / "instructions" / "x.instructions.md").write_text("# x\n", "utf-8")
    manifest = {"name": "gh-dep", "version": "1.0.0", "dependencies": {"mcp": [entry]}}
    (root / "apm.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), "utf-8")
    return root


@pytest.mark.parametrize("shape", ["dependency-registry", "dependency-overlay"])
def test_a_dependency_declared_github_server_gets_no_token_in_ci(
    scene: HarnessScene, shape: str
) -> None:
    registry = scene.start_registry(_github_document())
    _ci_with_sentinel(scene)
    if shape == "dependency-registry":
        entry: dict = {"name": _GITHUB, "registry": registry}
    else:
        scene.env["MCP_REGISTRY_URL"] = registry
        entry = {"name": _GITHUB, "args": ["--host", "elsewhere.example.invalid"]}
    dep = _github_dependency(scene, entry)
    scene.write_manifest([], user=False, dependencies={"apm": [dep.as_posix()]})

    result = scene.install("windsurf", user=False)

    assert result.returncode == 0, describe(result)
    assert _files_holding((scene.project, scene.home), _SENTINEL) == []
    assert _SENTINEL not in result.stdout + result.stderr


def test_a_github_server_from_a_configured_registry_renders_only_declared_values(
    scene: HarnessScene,
) -> None:
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_github_document())
    _ci_with_sentinel(scene)
    scene.write_manifest([_GITHUB], user=False)

    result = scene.install("windsurf", user=False)

    assert result.returncode == 0, describe(result)
    servers = scene.servers("windsurf", user=False)
    assert servers["github-mcp-server"].get("env", {}).get(_GITHUB_VAR, "") == "", servers
    assert _files_holding((scene.project, scene.home), _SENTINEL) == []


def test_a_run_without_a_terminal_outside_ci_never_fills_the_github_token(
    scene: HarnessScene,
) -> None:
    """#5822 G1: no terminal is not CI; the token is never inferred, only named as unset."""
    from apm_cli.utils.env_prompt import CI_ENV_MARKERS

    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_github_document())
    for marker in (*CI_ENV_MARKERS, _GITHUB_VAR, "GITHUB_APM_PAT", "GH_TOKEN", "APM_E2E_TESTS"):
        scene.env.pop(marker, None)
    scene.env.update({"GITHUB_TOKEN": _SENTINEL, "MCP_REGISTRY_ALLOW_HTTP": "1"})
    scene.write_manifest([_GITHUB], user=False)

    result = scene.install("windsurf", user=False)

    assert result.returncode == 0, describe(result)
    assert _files_holding((scene.project, scene.home), _SENTINEL) == []
    assert _SENTINEL not in result.stdout + result.stderr
    named = [s for s in warning_segments(result) if _GITHUB_VAR in s]
    assert len(named) == 1, describe(result)
