"""No declared MCP server silently receives an unresolved placeholder (#5881 v4).

PROMISE: req-mf-013 -- a consumer MUST NOT emit a generated config in which an
unsupported placeholder is silently passed through as literal text; it emits a
diagnostic and MAY refuse the write (source: docs/src/content/docs/specs/openapm-v0.1.md).
OWNER: the MCP env-reference row (mcp_env_reference.ENV_REFERENCES) decides, per
target and scope, whether a launcher argument reference is resolved, skipped or
written with a warning; adapters only dispatch.
CELL: OP=install SRC=self-defined PRIM=mcp SCOPE={project,user}
TGT in {codex, copilot, cursor, gemini, windsurf, hermes, kiro, pi, intellij}.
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
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

_NAME = "helper-srv"
_VAR = "HOST_TOKEN_V4"
_VALUE = "sk-live-V4-not-for-config"
# apm.yml <VAR> is refused since v1.0.0 (#6297); its own module covers that.
_SYNTAX = {"dollar": f"${{{_VAR}}}", "env-prefix": f"${{env:{_VAR}}}"}


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _server(*args: str, name: str = _NAME) -> dict:
    return {
        "name": name,
        "registry": False,
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", name, *args],
    }


def _configs(scene: HarnessScene) -> str:
    """Every native config text in the scene (APM's own manifests and locks excluded)."""
    texts = []
    for root in (scene.project, scene.home):
        for path in root.rglob("*"):
            if not path.is_file() or "apm_modules" in path.parts or ".apm" in path.parts:
                continue
            if path.name in ("apm.yml", "apm.lock.yaml") or path.suffix not in (
                ".json",
                ".toml",
                ".yaml",
                ".yml",
            ):
                continue
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(texts)


def _lines(result) -> list[str]:
    return [" ".join(line.split()) for line in (result.stdout + result.stderr).splitlines()]


# -- (a) Codex at user scope resolves an argument reference, and refuses an unset one.
@pytest.mark.parametrize("syntax", list(_SYNTAX))
def test_codex_user_scope_resolves_an_argument_reference(scene: HarnessScene, syntax: str) -> None:
    scene.env[_VAR] = _VALUE
    scene.write_manifest([_server("--token", _SYNTAX[syntax])], user=True)

    result = scene.install("codex", user=True)

    assert result.returncode == 0, describe(result)
    assert _VALUE not in result.stdout + result.stderr, describe(result)
    entry = scene.servers("codex", user=True)[_NAME]
    assert entry["args"] == ["-y", _NAME, "--token", _VALUE], entry


def test_codex_user_scope_refuses_an_unset_argument_reference(scene: HarnessScene) -> None:
    scene.env.pop(_VAR, None)
    scene.write_manifest([_server("--token", _SYNTAX["dollar"])], user=True)

    result = scene.install("codex", user=True)

    assert result.returncode == 1, describe(result)
    named = [
        line for line in _lines(result) if f"Cannot write MCP server '{_NAME}' for codex" in line
    ]
    assert len(named) == 1 and _VAR in named[0], describe(result)
    # The remedy names the user-scope command, and the failure is reported once (I9).
    assert "'apm install -g'" in named[0], describe(result)
    assert not any("Error configuring MCP server" in line for line in _lines(result))
    assert _NAME not in scene.servers("codex", user=True), describe(result)
    assert _SYNTAX["dollar"] not in _configs(scene), describe(result)


def test_codex_project_scope_skips_and_writes_no_value(scene: HarnessScene) -> None:
    scene.env[_VAR] = _VALUE
    scene.write_manifest([_server("--token", _SYNTAX["dollar"])], user=False)

    result = scene.install("codex", user=False)

    assert result.returncode == 0, describe(result)
    skipped = [
        line for line in _lines(result) if f"Skipping MCP server '{_NAME}' for codex" in line
    ]
    assert len(skipped) == 1, describe(result)
    path = scene.config_path("codex", user=False)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    assert _VALUE not in config and _NAME not in scene.servers("codex", user=False), config


# -- (b) No target receives ${input:...}: the server is skipped there, rc 0.
def _input_server(field: str) -> dict:
    server = _server("--plain")
    if field == "args":
        server["args"].extend(["--key", "${input:api_key}"])
    else:
        server["env"] = {"API_KEY": "${input:api_key}"}
    return server


@pytest.mark.parametrize("field", ["args", "env"])
@pytest.mark.parametrize("target", ["copilot", "cursor", "gemini", "claude"])
def test_an_input_reference_is_skipped_with_one_warning(
    scene: HarnessScene, target: str, field: str
) -> None:
    scene.write_manifest([_input_server(field)], user=False)

    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    skipped = [
        line
        for line in _lines(result)
        if f"Skipping MCP server '{_NAME}' for {target}" in line and "${input:api_key}" in line
    ]
    assert len(skipped) == 1, describe(result)
    assert not any("will not be resolved" in line for line in _lines(result)), describe(result)
    assert _NAME not in scene.servers(target, user=False), describe(result)
    assert "${input:" not in _configs(scene), describe(result)


def test_an_input_server_never_breaks_the_other_servers_or_targets(scene: HarnessScene) -> None:
    servers = [_input_server("args"), _server("--plain", name="plain-srv")]
    scene.write_manifest(servers, user=False)

    result = scene.install("copilot,cursor", user=False)

    assert result.returncode == 0, describe(result)
    for target in ("copilot", "cursor"):
        written = scene.servers(target, user=False)
        assert "plain-srv" in written and _NAME not in written, (target, written)
    assert "${input:" not in _configs(scene), describe(result)


# -- (c) No expansion on these targets: one warning names the placeholder. Pi refuses
# a ${VAR} in a field it does not expand (mcp_json_values), so nothing is written there.
_WARN_ROWS = [
    ("windsurf", "dollar"),
    ("hermes", "env-prefix"),
    ("kiro", "dollar"),
    ("pi", "dollar"),
    ("intellij", "env-prefix"),
]


@pytest.mark.parametrize(("target", "syntax"), _WARN_ROWS)
def test_an_unexpanded_argument_reference_warns_once(
    scene: HarnessScene, target: str, syntax: str
) -> None:
    scene.env[_VAR] = _VALUE
    scene.write_manifest([_server("--token", _SYNTAX[syntax])], user=False)

    result = scene.install(target, user=False)

    assert result.returncode == 0, describe(result)
    warned = [line for line in _lines(result) if f"'{_NAME}' for {target}:" in line]
    assert len(warned) == 1 and _VAR in warned[0], describe(result)
    configs = _configs(scene)
    assert _VALUE not in configs, configs
    if target == "pi":
        assert "Skipping MCP server" in warned[0] and _NAME not in configs, describe(result)
    else:
        assert "args reference" in warned[0], describe(result)
        assert _NAME in configs and _VAR in configs, describe(result)
