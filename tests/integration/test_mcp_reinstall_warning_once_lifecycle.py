"""Each install names an unfilled required MCP variable exactly once.

Two scenarios per target and install path (manifest, direct ``--mcp NAME``):
``fresh`` installs into an empty project with the variable unset; ``reinstall``
first writes the entry with the variable set, then installs twice with it unset,
so each install re-renders the existing entry. A target that writes the
resolved value (seen in its config) must name the variable exactly once in every
unset install and never while it is set; any other target never names it more
than once. In one install, two servers that need the same unset variable print
one warning line, and two that need different variables print two. The lifecycle runner also refuses any repeated stdout line.

PROMISE: P-INV-I7 -- a required variable APM does not fill is named once per
install (source: .agents/skills/apm-lifecycle-tests, I7).
CELL: OP=install (fresh, reinstall, later) SRC=registry PRIM=mcp SCOPE=project
GATE=non-interactive NET=loopback-registry PATH in {manifest, direct --mcp};
TGT parametrized over every MCP-capable shipped target.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration._harness_output_kit import (
    _PROJECT_CONFIGS,
    HarnessScene,
    describe,
    flat,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_SERVER = "io.github.apm-fixture/once"
_VARIABLE = "ONCE_FIXTURE_KEY"
_WARNING = "Required environment variables have no default value"
_VALUE = "fixture-value-6368"
# ``vscode`` is an alias of ``copilot`` and writes the same file.
_TARGETS = sorted(name for name in _PROJECT_CONFIGS if name != "vscode")


@pytest.fixture
def scene(tmp_path: Path, apm_binary_path: Path) -> Iterator[HarnessScene]:
    result = HarnessScene.create(tmp_path / "scene", apm_binary_path)
    try:
        yield result
    finally:
        result.close()


def _registry_document(name: str = _SERVER, variable: str = _VARIABLE) -> dict:
    return {
        "name": name,
        "description": "once fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@fixture/once-mcp",
                "transport": {"type": "stdio"},
                "environmentVariables": [
                    {"name": variable, "required": True, "description": "fixture key"}
                ],
            }
        ],
    }


def _install(scene: HarnessScene, target: str, registry: str, path: str) -> CommandResult:
    extra = ("--mcp", _SERVER, "--registry", registry) if path == "direct" else ()
    result = scene.install(target, user=False, extra=extra)
    assert result.returncode == 0, describe(result)
    return result


@pytest.mark.parametrize("scenario", ("fresh", "reinstall"))
@pytest.mark.parametrize("path", ("manifest", "direct"))
@pytest.mark.parametrize("target", _TARGETS)
def test_each_install_names_an_unfilled_required_variable_once(
    scene: HarnessScene, target: str, path: str, scenario: str
) -> None:
    registry = scene.start_registry(_registry_document())
    manifest = [{"name": _SERVER, "registry": registry}] if path == "manifest" else []
    scene.write_manifest(manifest, user=False)
    scene.env.pop(_VARIABLE, None)
    unset = [_install(scene, target, registry, path)] if scenario == "fresh" else []
    scene.env[_VARIABLE] = _VALUE
    with_value = _install(scene, target, registry, path)
    config = scene.config_path(target, user=False)
    written = config.read_text(encoding="utf-8") if config.exists() else ""
    scene.env.pop(_VARIABLE)
    if scenario == "reinstall":
        unset += [_install(scene, target, registry, path) for _attempt in range(2)]

    counts = [flat(result.stdout + " " + result.stderr).count(_WARNING) for result in unset]
    set_count = flat(with_value.stdout + " " + with_value.stderr).count(_WARNING)

    assert set_count == 0, (target, path, scenario, set_count)
    if _VALUE in written:
        assert counts == [1] * len(unset), (target, path, scenario, counts)
    else:
        assert max(counts) <= 1, (target, path, scenario, counts)


@pytest.mark.parametrize(("variables", "lines"), (("same", 1), ("different", 2)))
@pytest.mark.parametrize("target", _TARGETS)
def test_two_servers_print_one_line_per_distinct_warning(
    scene: HarnessScene, target: str, variables: str, lines: int
) -> None:
    second_variable = _VARIABLE if variables == "same" else f"{_VARIABLE}_SECOND"
    servers = ((_SERVER, _VARIABLE), (f"{_SERVER}-second", second_variable))
    manifest = [
        {"name": name, "registry": scene.start_registry(_registry_document(name, variable))}
        for name, variable in servers
    ]
    scene.write_manifest(manifest, user=False)
    for _name, variable in servers:
        scene.env.pop(variable, None)
    unset = scene.install(target, user=False)
    assert unset.returncode == 0, describe(unset)
    for _name, variable in servers:
        scene.env[variable] = _VALUE
    with_value = scene.install(target, user=False)
    assert with_value.returncode == 0, describe(with_value)
    config = scene.config_path(target, user=False)
    written = config.read_text(encoding="utf-8") if config.exists() else ""

    count = flat(unset.stdout + " " + unset.stderr).count(_WARNING)

    if _VALUE in written:
        assert count == lines, (target, variables, count)
    else:
        assert count <= lines, (target, variables, count)
