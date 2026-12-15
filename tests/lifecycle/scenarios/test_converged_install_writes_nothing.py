"""A converged install writes nothing, not even byte-identical bytes (#4790).

PROMISE: P-LAW-idempotency.byte_stable -- repeating a converged operation leaves
durable bytes unchanged; P-INV-I2 -- idempotence (source: CHANGELOG 0.38.0
"Fixed": a converged ``apm install`` no longer rewrites identical
``apm_modules/*/.apm-pin`` cache markers, so a no-op install writes nothing).

Every digest-based no-write oracle is blind to a rewrite of identical bytes, so
this cell compares identity stamps (inode, mtime_ns, ctime_ns; ``snapshot.capture_stamps``)
of the cache markers, the lock and every deployed file across a repeated install;
tests/quality/test_oracle_compile_record.py holds the stamp oracle's own controls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.snapshot import capture_stamps, touched
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-idempotency.byte_stable", "P-INV-I2"),
]

_PINS = ("apm_modules/**/.apm-pin",)
_DURABLE = ("apm.lock.yaml", ".github/**/*", ".agents/**/*", ".claude/**/*", "AGENTS.md")


def _ok(world: World, *argv: str) -> str:
    result = driver.run(world, argv)
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result.stdout + result.stderr


@pytest.mark.parametrize("scope", ["cache-markers", "lock-and-deployed"])
def test_a_converged_install_touches_no_file(lifecycle_world: World, scope: str) -> None:
    world = lifecycle_world
    _ok(world, "install", world.packages["p-skill:git"].spec)
    _ok(world, "install")
    patterns = _PINS if scope == "cache-markers" else _DURABLE
    before = capture_stamps(world.project, patterns)
    assert before, f"precondition: nothing matched {patterns}"

    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    rewritten = touched(before, capture_stamps(world.project, patterns))
    assert not rewritten, "a converged install wrote:\n" + "\n".join(rewritten) + f"\n{output}"


def _tree(root: Path) -> dict[str, tuple]:
    """The whole project: each entry's type and content, plus every directory's mtime.

    A file is its bytes, a link its target, and a directory its mtime_ns, so
    creating and then removing an entry anywhere in the tree is caught too.
    One exception: every install resolves through a scratch directory it creates
    and removes under ``apm_modules/`` (``.apm-resolution-staging``, #6390), which
    moves that one directory's mtime; its listing and every entry below it still count.
    """
    tree: dict[str, tuple] = {".": ("dir", root.stat().st_mtime_ns)}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            tree[rel] = ("link", str(path.readlink()))
        elif path.is_dir():
            tree[rel] = ("dir", None if rel == "apm_modules" else path.stat().st_mtime_ns)
        else:
            tree[rel] = ("file", path.read_bytes())
    return tree


def _console_install(world: World, *argv: str) -> None:
    """``apm install`` through the installed console script (apm_cli.entrypoint:main)."""
    result = driver.run(world, ("install", *argv), entry_point=driver.driver_command("binary"))
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"


def _record_on(world: World) -> None:
    # The record keys SSL_CERT_DIR by value (#6578); a stable world without one keeps
    # these cells independent of the runner's CA directory.
    world.env.pop("SSL_CERT_DIR", None)


def test_a_converged_install_through_the_console_script_creates_nothing(
    lifecycle_world: World,
) -> None:
    """#6366: the verified-state record (entrypoint.py) names MCP config paths
    without creating them, so a repeat install adds no empty ``.vscode/``."""
    world = lifecycle_world
    _record_on(world)
    assert not (world.project / ".vscode").exists(), "precondition: no VS Code project"

    _console_install(world, world.packages["p-skill:git"].spec)
    before = _tree(world.project)

    _console_install(world)  # a verified no-op: it writes the record

    assert list((world.apm_home / "verdicts").glob("*.json")), "precondition: no record written"
    assert not (world.project / ".vscode").exists(), "a converged install created .vscode/"
    assert _tree(world.project) == before


def test_a_vscode_project_keeps_its_mcp_config_through_a_converged_install(
    lifecycle_world: World,
) -> None:
    """#6366 positive control: a VS Code project (``.vscode/``) still gets the
    MCP config its Copilot harness reads, the workspace-root ``.mcp.json``
    (#3866), and a repeat install leaves the whole tree byte-identical."""
    world = lifecycle_world
    _record_on(world)
    (world.project / ".vscode").mkdir()
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [world.packages["p-skill:git"].spec]
    data["dependencies"]["mcp"] = [
        {"name": "vsc-lit", "registry": False, "transport": "stdio", "command": "/bin/true"}
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    _console_install(world)

    config = json.loads((world.project / ".mcp.json").read_text(encoding="utf-8"))
    assert config["mcpServers"]["vsc-lit"]["command"] == "/bin/true"
    before = _tree(world.project)

    _console_install(world)

    assert _tree(world.project) == before
