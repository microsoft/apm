"""A bundle refused for a server name another dependency owns changes nothing (#7232).

PROMISE: P-INV-I7 -- a refused command leaves durable state as it found it. When
``apm install <bundle>`` refuses because an MCP (or LSP) server name in the bundle
is already owned by another dependency, it exits 1 with the conflict message and
the project tree, ``apm.lock.yaml``, ``.mcp.json``, tool settings files and
``apm.yml`` are byte-equal before and after; ``audit --ci`` and ``install --frozen``
then agree on the unchanged project.

CELL. OP=install SRC=local packed bundle x the bundle's server name already owned
by a git dependency of the same project x KIND in {mcp, lsp}; control: the same
bundle with no other owner installs as on main.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_CONFLICT = {
    "p-exec": "Bundle MCP server name conflicts with another owner: p-exec-mcp",
    "p-lsp": "Bundle LSP server name conflicts with another owner: p-lsp-server",
}


def _apm(world: World, *args: str) -> CommandResult:
    return driver.run(world, list(args), entry_point=driver.driver_command("binary"))


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _ok(world: World, *args: str) -> CommandResult:
    result = _apm(world, *args)
    assert result.returncode == 0, _evidence(result)
    return result


def _trust(world: World, *args: str) -> None:
    """Install *args*, accept the key the install prints, and install again."""
    first = _ok(world, "install", *args)
    key = re.search(r"apm approve '?([^'\s]+)", first.stdout + first.stderr)
    if key is not None:
        _ok(world, "approve", key.group(1))
        _ok(world, "install", *args)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


@pytest.mark.parametrize(
    ("package", "owned", "targets"),
    [
        pytest.param("p-exec", True, ("copilot",), id="owned-name-mcp"),
        pytest.param("p-exec", True, ("claude", "copilot"), id="owned-name-mcp-two-targets"),
        pytest.param("p-lsp", True, ("copilot",), id="owned-name-lsp"),
        pytest.param("p-exec", False, ("copilot",), id="free-name-mcp"),
        pytest.param("p-lsp", False, ("copilot",), id="free-name-lsp"),
    ],
)
def test_a_bundle_whose_server_name_is_owned_elsewhere_changes_nothing(
    lifecycle_world: World,  # noqa: F811
    package: str,
    owned: bool,
    targets: tuple[str, ...],
) -> None:
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = list(targets)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    if owned:
        _trust(world, world.packages[f"{package}:git"].spec)
    bundle = world.packages[f"{package}:bundle"].spec
    first = _ok(world, "install", bundle)
    key = re.search(r"apm approve '?([^'\s]+)", first.stdout + first.stderr)
    assert key is not None, _evidence(first)
    _ok(world, "approve", key.group(1))
    before = _tree(world.project)

    result = _apm(world, "install", bundle)

    after = _tree(world.project)
    if not owned:
        assert result.returncode == 0, _evidence(result)
        return
    assert result.returncode == 1, _evidence(result)
    assert _CONFLICT[package] in result.stdout + result.stderr, _evidence(result)
    assert after == before, sorted(
        name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
    )
    audit = _apm(world, "audit", "--ci")
    frozen = _apm(world, "install", "--frozen")
    assert (audit.returncode, frozen.returncode) == (0, 0), (_evidence(audit), _evidence(frozen))
    assert _tree(world.project) == before
