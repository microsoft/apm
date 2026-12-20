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
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import _pack_bundle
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


def _bundle_with_a_skill(world: World, package: str) -> str:
    """Pack *package* with one more skill, ``k``, so the oracle also covers skill files."""
    work = world.root / f"with-k-{package}"
    shutil.copytree(world.root / "packages" / package, work)
    skill = work / "skills" / "k" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: k\ndescription: k\n---\nk\n", encoding="ascii")
    return str(_pack_bundle(work, world.root / f"bundles-with-k-{package}", dict(world.env)))


def _restore(root: Path, snapshot: dict[str, bytes]) -> None:
    """Put the project files back to *snapshot*."""
    for name in _tree(root).keys() - snapshot.keys():
        (root / name).unlink()
    for name, data in snapshot.items():
        (root / name).write_bytes(data)


def _skill_k(tree: dict[str, bytes]) -> list[str]:
    return sorted(name for name in tree if "/skills/k/" in f"/{name}")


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
    bundle = _bundle_with_a_skill(world, package)
    empty = _tree(world.project)
    # Accept the bundle's own server first, while its name is free.
    first = _ok(world, "install", bundle)
    key = re.search(r"apm approve '?([^'\s]+)", first.stdout + first.stderr)
    assert key is not None, _evidence(first)
    _ok(world, "approve", key.group(1))
    if owned:
        # Back to the empty project, keeping only that acceptance, then let a git
        # dependency own the server name: the next bundle install is its first write.
        accepted = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("executables")
        assert accepted, manifest.read_text(encoding="utf-8")
        _restore(world.project, empty)
        data["executables"] = accepted
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        _trust(world, world.packages[f"{package}:git"].spec)
    before = _tree(world.project)

    result = _apm(world, "install", bundle)

    after = _tree(world.project)
    if not owned:
        assert result.returncode == 0, _evidence(result)
        assert _skill_k(after), sorted(after)
        return
    assert not _skill_k(before), _skill_k(before)
    assert result.returncode == 1, _evidence(result)
    assert _CONFLICT[package] in result.stdout + result.stderr, _evidence(result)
    assert after == before, sorted(
        name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
    )
    audit = _apm(world, "audit", "--ci")
    frozen = _apm(world, "install", "--frozen")
    assert (audit.returncode, frozen.returncode) == (0, 0), (_evidence(audit), _evidence(frozen))
    assert _tree(world.project) == before


def _other_bundle(world: World) -> str:
    """p-exec repacked as ``p-other``: another package declaring the same MCP server name."""
    source = world.root / "authored-p-other"
    shutil.copytree(world.root / "packages" / "p-exec", source)
    manifest = source / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["name"] = "p-other"
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return _pack_bundle(source, world.root / "bundles-p-other", world.env).as_posix()


@pytest.mark.parametrize(
    ("package", "variant"),
    [("p-exec", "same-name"), ("p-exec", "other-name"), ("p-lsp", "same-name")],
    ids=["mcp-same-name", "mcp-other-name", "lsp-same-name"],
)
def test_a_native_bundle_whose_server_name_is_owned_elsewhere_changes_nothing(
    lifecycle_world: World,  # noqa: F811
    package: str,
    variant: str,
) -> None:
    """With a Claude target the bundle loads natively (#7186); the same owners refuse it first.

    Nothing is declared to Claude or written: the git dependency keeps its MCP
    or LSP server entry, the lock and apm.yml are unchanged, and audit and
    --frozen agree.
    """
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = ["claude", "copilot"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _trust(world, world.packages[f"{package}:git"].spec)
    bundle = (
        world.packages[f"{package}:bundle"].spec if variant == "same-name" else _other_bundle(world)
    )
    before = _tree(world.project)
    server = _CONFLICT[package].rsplit(": ", 1)[1]
    assert server in before["apm.lock.yaml"].decode("utf-8"), sorted(before)

    result = _apm(world, "install", bundle)

    assert result.returncode == 1, _evidence(result)
    assert _CONFLICT[package] in result.stdout + result.stderr, _evidence(result)
    after = _tree(world.project)
    assert after == before, sorted(
        name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
    )
    audit = _apm(world, "audit", "--ci")
    frozen = _apm(world, "install", "--frozen")
    assert (audit.returncode, frozen.returncode) == (0, 0), (_evidence(audit), _evidence(frozen))
    assert _tree(world.project) == before
