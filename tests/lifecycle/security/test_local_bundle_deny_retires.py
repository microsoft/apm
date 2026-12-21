"""A deny retires what an already-deployed local bundle wired (I4).

PROMISE: P-INV-I4 -- a deny never grows what is deployed and the next mutating
command removes what is no longer allowed, and says so (P-INV-I7); install
--frozen and audit --ci agree after it (P-INV-I3). Source: tests/lifecycle/
oracles.py (I4), docs/src/content/docs/enterprise/control-executables.mdx.
CELL: OP=deny,install SRC=local-bundle(argv path) PRIM=hook,mcp SCOPE=project
GATE=approved->denied NOPOLICY=off.

A packed bundle is installed by its path, its parked executables approved with
the key the install printed, and installed again: its hook and MCP server are
wired. ``apm deny`` names the bundle as the user installed it (its path) or as
the install named it (its content-bound key). The next install retires the hook
and the MCP server, a sibling package keeps its bytes, frozen and audit agree,
and every command the output prints runs as printed.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I4", "P-INV-I3", "P-INV-I7"),
]

_HOOK = ".github/hooks/p-exec-hooks.json"
_MCP = ".mcp.json"
_SERVER = "p-exec-mcp"
_APPROVE = re.compile(r"^\s*(apm approve '[^']+')$", re.M)
_PRINTED = re.compile(r"'(apm [^']+)'")
_SKIPPED_PARTS = {"apm_modules", ".git", "cache", "logs"}


def _output(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _run(world: World, *argv: str):
    result = driver.run(world, argv)
    assert _output(result).isascii(), _output(result)
    return result


def _files(root: Path, prefix: str) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.relative_to(root).as_posix().startswith(prefix)
        and not _SKIPPED_PARTS & set(path.relative_to(root).parts)
    }


def _wired(world: World) -> tuple[bool, bool]:
    mcp = world.project / _MCP
    server = mcp.is_file() and _SERVER in mcp.read_text(encoding="utf-8")
    return (world.project / _HOOK).is_file(), server


def _deployed_bundle(world: World) -> tuple[str, str]:
    """Install the bundle by path, approve it as printed, install it again.

    Returns the bundle path as installed and the approval key the install printed.
    """
    use_policy(world, "exec-gate-on")
    sibling = _run(world, "install", world.packages["p-skill:git"].spec)
    assert sibling.returncode == 0, _output(sibling)
    bundle = world.packages["p-exec:bundle"].spec
    parked = _run(world, "install", bundle)
    assert parked.returncode == 0, _output(parked)
    hint = _APPROVE.search(_output(parked))
    assert hint is not None, _output(parked)
    approved = _run(world, *shlex.split(hint.group(1))[1:])
    assert approved.returncode == 0, _output(approved)
    deployed = _run(world, "install", bundle)
    assert deployed.returncode == 0, _output(deployed)
    assert _wired(world) == (True, True), _output(deployed)
    return bundle, shlex.split(hint.group(1))[2]


@pytest.mark.parametrize("named_by", ["path", "key"])
def test_a_deny_retires_an_already_deployed_local_bundle(
    lifecycle_world: World, named_by: str
) -> None:
    """Red on main e59e5e08 for the path: ``apm deny <bundle path>`` exits 1 with
    "not found in installed packages", so the hook and MCP server stay wired. The
    printed content key is the control: it denies on main too."""
    world = lifecycle_world
    bundle, key = _deployed_bundle(world)
    sibling = _files(world.project, ".agents/skills/p-skill")
    assert sibling, "the sibling skill must deploy"

    denied = _run(world, "deny", bundle if named_by == "path" else key)
    assert denied.returncode == 0, _output(denied)
    # The deny names the exact bundle content it pins, and the step that retires it.
    assert f"Denied {key}" in _output(denied), _output(denied)
    assert "Run 'apm install' to remove executables already deployed" in _output(denied)
    retired = _run(world, "install")

    assert retired.returncode == 0, _output(retired)
    assert _wired(world) == (False, False), _output(retired)
    assert _files(world.project, ".agents/skills/p-skill") == sibling, _output(retired)
    # Every command the deny and the install print runs as printed and keeps the deny.
    for line in dict.fromkeys(_PRINTED.findall(_output(denied) + _output(retired))):
        if line.startswith(("apm approve", "apm trust")) or "<" in line:
            continue  # lifting the deny is the user's choice; a <template> is not a step
        ran = _run(world, *shlex.split(line)[1:])
        assert ran.returncode == 0, (line, _output(ran))
        assert _wired(world) == (False, False), (line, _output(ran))
    # Installing the bundle again by its path keeps it denied, and says so.
    again = _run(world, "install", bundle)
    assert again.returncode == 0, _output(again)
    assert f"is denied for this exact bundle ({key})" in _output(again), _output(again)
    assert _wired(world) == (False, False), _output(again)
    frozen = _run(world, "install", "--frozen")
    audit = _run(world, "audit", "--ci")
    assert (frozen.returncode, audit.returncode) == (0, 0), _output(frozen) + _output(audit)
    assert _wired(world) == (False, False), _output(frozen)
