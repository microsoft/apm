"""No MCP config APM writes carries an unresolved placeholder as text.

PROMISE: req-mf-013 -- a consumer MUST NOT emit a generated config in which an
unsupported placeholder is silently passed through as literal text; it emits a
diagnostic and MAY refuse the write. req-mf-023 (VS Code OCI/Docker) is the
analogue for a ``{name}`` template (source: docs/src/content/docs/specs/openapm-v0.1.md).
OWNERS: registry runtime-variable collection gives every declared variable a value
(an unset one is empty, as an answer of Enter is); the MCP env-reference row says
whether a harness that expands no reference has an argument reference resolved.
CELL: OP=install SRC=registry PRIM=mcp NET=loopback-registry GATE=CI(non-interactive)
SHAPE in {declared variable left unset, env reference in a launcher argument}.
"""

from __future__ import annotations

import re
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
_TEMPLATE = re.compile(r"(?<!\$)\{[A-Za-z_][A-Za-z0-9_]*\}")


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _document(runtime: list[dict], package: list[dict]) -> dict:
    return {
        "name": _SERVER,
        "description": "unresolved placeholder fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": _PACKAGE,
                "runtimeHint": "npx",
                "transport": {"type": "stdio"},
                "runtimeArguments": runtime,
                "packageArguments": package,
            }
        ],
    }


def _optional(name: str) -> dict:
    return {name: {"isRequired": False}}


# -- A declared variable left unset is empty, never its ``{name}`` template.
_UNSET = {
    "required-argument": [
        {"type": "named", "name": "--o1", "value": "{o1}", "variables": _optional("o1")}
    ],
    "optional-argument": [
        {
            "type": "named",
            "name": "--o2",
            "value": "{o2}",
            "isRequired": False,
            "variables": _optional("o2"),
        }
    ],
    "positional": [{"type": "positional", "value": "{o3}", "variables": _optional("o3")}],
    "beside-a-supplied-variable": [
        {
            "type": "named",
            "name": "--o4",
            "value": "{a4}:{o4}",
            "variables": {"a4": {}, "o4": {"isRequired": False}},
        }
    ],
}
_UNSET_ARGS = {
    "required-argument": ["--o1", ""],
    "optional-argument": ["--o2", ""],
    "positional": [""],
    "beside-a-supplied-variable": ["--o4", "A4VAL:"],
}
# Harnesses that render every registry argument; Antigravity's project file skips
# such a server (#5911), so its user file carries the cell.
_RENDERING = [("gemini", False), ("gemini", True), ("antigravity", True), ("codex", False)]


@pytest.mark.parametrize(("target", "user"), _RENDERING)
@pytest.mark.parametrize("shape", list(_UNSET))
def test_a_declared_variable_left_unset_is_written_empty(
    scene: HarnessScene, shape: str, target: str, user: bool
) -> None:
    scene.env["CI"] = "true"
    scene.env["a4"] = "A4VAL"
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document([], _UNSET[shape]))
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    assert result.returncode == 0, describe(result)
    entry = next(iter(scene.servers(target, user=user).values()))
    assert entry["args"] == ["-y", _PACKAGE, *_UNSET_ARGS[shape]], entry
    config = scene.config_path(target, user=user).read_text(encoding="utf-8")
    assert not _TEMPLATE.search(config), config
    # I2: a converged repeat rewrites nothing.
    before = scene.config_path(target, user=user).read_bytes()
    assert scene.install(target, user=user).returncode == 0
    assert scene.config_path(target, user=user).read_bytes() == before


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
@pytest.mark.parametrize(
    "target",
    [
        "claude",
        "copilot",
        "cursor",
        "gemini",
        "antigravity",
        "codex",
        "kiro",
        "opencode",
        "windsurf",
        "hermes",
    ],
)
def test_no_harness_writes_an_unset_variable_template(
    scene: HarnessScene, target: str, user: bool
) -> None:
    """Every harness: a server is written without the template, or not written."""
    scene.env["CI"] = "true"
    scene.env["a4"] = "A4VAL"
    arguments = _UNSET["beside-a-supplied-variable"] + _UNSET["optional-argument"]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document([], arguments))
    scene.write_manifest([_SERVER], user=user)

    result = scene.install(target, user=user)

    path = scene.config_path(target, user=user)
    config = path.read_text(encoding="utf-8") if path.exists() else ""
    assert not _TEMPLATE.search(config), (config, describe(result))
    assert "Traceback" not in result.stdout + result.stderr, describe(result)


# -- An env reference in a launcher argument, for a harness that expands none.
_REFERENCES = {
    "dollar": ("${EX_DOLLAR}", "EX_DOLLAR"),
    "env-prefix": ("${env:EX_ENVPFX}", "EX_ENVPFX"),
    "legacy-angle": ("<EX_ANGLE>", "EX_ANGLE"),
}


@pytest.mark.parametrize("syntax", list(_REFERENCES))
def test_an_argument_reference_is_resolved_where_the_harness_expands_none(
    scene: HarnessScene, syntax: str
) -> None:
    reference, name = _REFERENCES[syntax]
    value = f"VALUE-{name}-not-for-console"
    scene.env[name] = value
    runtime = [{"type": "named", "name": "--ref", "value": reference}]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(runtime, []))
    scene.write_manifest([_SERVER], user=True)

    result = scene.install("antigravity", user=True)

    assert result.returncode == 0, describe(result)
    assert value not in result.stdout + result.stderr, describe(result)
    entry = next(iter(scene.servers("antigravity", user=True).values()))
    assert entry["args"] == ["-y", _PACKAGE, "--ref", value], entry
    path = scene.config_path("antigravity", user=True)
    assert path.stat().st_mode & 0o077 == 0, oct(path.stat().st_mode)
    # The same reference stays native where the harness expands it.
    assert scene.install("gemini", user=True).returncode == 0
    gemini = scene.config_path("gemini", user=True).read_text(encoding="utf-8")
    assert value not in gemini, gemini
    native = next(iter(scene.servers("gemini", user=True).values()))
    assert native["args"] == ["-y", _PACKAGE, "--ref", f"${{{name}}}"], native


def test_an_unset_argument_reference_refuses_the_write_with_a_diagnostic(
    scene: HarnessScene,
) -> None:
    scene.env.pop("EX_UNSET_REF", None)
    runtime = [{"type": "named", "name": "--ref", "value": "${EX_UNSET_REF}"}]
    scene.env["MCP_REGISTRY_URL"] = scene.start_registry(_document(runtime, []))
    scene.write_manifest([_SERVER], user=True)
    result = scene.install("antigravity", user=True)

    assert result.returncode == 1, describe(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert "EX_UNSET_REF" in output, describe(result)
    assert "Traceback" not in output, describe(result)
    assert scene.servers("antigravity", user=True) == {}, describe(result)
    path = scene.config_path("antigravity", user=True)
    assert not path.exists() or "EX_UNSET_REF" not in path.read_text(encoding="utf-8")
    # The printed hint, executed: set the variable and rerun the same command.
    scene.env["EX_UNSET_REF"] = "VALUE-EX_UNSET_REF-now-set"
    again = scene.install("antigravity", user=True)
    assert again.returncode == 0, describe(again)
    entry = next(iter(scene.servers("antigravity", user=True).values()))
    assert entry["args"] == ["-y", _PACKAGE, "--ref", "VALUE-EX_UNSET_REF-now-set"], entry
