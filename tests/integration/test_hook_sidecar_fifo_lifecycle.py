"""A hook ownership sidecar that is not a regular file never stalls a command.

PROMISE: P-INV-I7 -- nothing is skipped silently and a failed command preserves
state; here, a command that meets a FIFO where APM keeps its own hook record
(``.claude/apm-hooks.json``) reports it and returns instead of waiting for a
writer that never comes (#5328 guards the bundle route; this is the package route).

CELL. OP in {audit --ci, install, update, uninstall} x SRC=local package with hooks
on the team's Claude route (merged ``.claude/settings.json`` beside the sidecar)
x the sidecar replaced by a FIFO. The FIFO itself is left as it was. #7338 adds the
printed chain (audit, install refusal, remedy, install, audit) for the sidecar and the
MCP config ``.mcp.json``, policy on, plus a regular-file control.
"""

from __future__ import annotations

import os
import re
import stat
import time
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
from tests.lifecycle.world.scopes import use_policy
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_DRIFT_FINDING = "- unintegrated: .claude/apm-hooks.json"
_UNREADABLE = (
    "- .claude/settings.json: the hook config or its ownership record cannot be read"
    " (unreadable: .claude/apm-hooks.json)"
)


def _apm(world: World, *args: str) -> CommandResult:
    return driver.run(world, list(args), entry_point=driver.driver_command("binary"))


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _claude_package_world(world: World) -> str:
    """The local ``p-exec`` package installed and approved on the team's Claude route."""
    use_policy(world, "unmanaged-deny")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = [*(data.get("targets") or ()), "claude"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    package = world.packages["p-exec"].spec
    parked = _apm(world, "install", package)
    assert parked.returncode == 0, _evidence(parked)
    key = re.search(r"apm approve '?([^'\s]+)", f"{parked.stdout} {parked.stderr}")
    assert key is not None, _evidence(parked)
    for args in (("approve", key.group(1)), ("install", package)):
        result = _apm(world, *args)
        assert result.returncode == 0, _evidence(result)
    return package


@pytest.mark.parametrize("op", ["audit", "install", "update", "uninstall"])
def test_a_fifo_hook_sidecar_from_a_package_never_stalls_a_command(
    lifecycle_world: World,  # noqa: F811
    op: str,
) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("named pipes are unavailable")
    world = lifecycle_world
    package = _claude_package_world(world)
    sidecar = world.project / ".claude" / "apm-hooks.json"
    assert '"_apm_source": "_local/p-exec"' in sidecar.read_text(encoding="utf-8")
    sidecar.unlink()
    os.mkfifo(sidecar)
    argv = {
        "audit": ["audit", "--ci"],
        "install": ["install"],
        "update": ["update"],
        "uninstall": ["uninstall", package],
    }[op]

    started = time.monotonic()
    result = _apm(world, *argv)
    elapsed = time.monotonic() - started

    assert elapsed < 60, elapsed
    assert stat.S_ISFIFO(sidecar.lstat().st_mode), "the FIFO was replaced or removed"
    if op == "audit":
        # A refusal with a failing exit code and a named drift finding, never "no drift".
        assert result.returncode == 1, _evidence(result)
        assert _UNREADABLE in result.stdout + result.stderr, _evidence(result)
        assert _DRIFT_FINDING in result.stdout + result.stderr, _evidence(result)


@pytest.mark.parametrize("shape", ["link-to-regular", "link-to-fifo", "untouched"])
def test_audit_judges_a_hook_sidecar_link_as_before_and_never_waits_behind_one(
    lifecycle_world: World,  # noqa: F811
    shape: str,
) -> None:
    """[link-to-regular] and [untouched] give the same exit code and findings as on main;
    [link-to-fifo], a FIFO behind a link, is refused like a FIFO in place."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("named pipes are unavailable")
    world = lifecycle_world
    _claude_package_world(world)
    sidecar = world.project / ".claude" / "apm-hooks.json"
    real = sidecar.with_name("apm-hooks.real.json")
    if shape == "link-to-regular":
        sidecar.replace(real)
        sidecar.symlink_to(real.name)
    elif shape == "link-to-fifo":
        sidecar.unlink()
        os.mkfifo(real)
        sidecar.symlink_to(real.name)

    started = time.monotonic()
    result = _apm(world, "audit", "--ci")
    elapsed = time.monotonic() - started

    text = result.stdout + result.stderr
    assert elapsed < 60, elapsed
    if shape == "untouched":
        assert result.returncode == 0, _evidence(result)
        assert "No drift detected" in text, _evidence(result)
        return
    assert result.returncode == 1, _evidence(result)
    assert _UNREADABLE in text, _evidence(result)
    assert _DRIFT_FINDING in text, _evidence(result)


# #7338: the deploy snapshot refuses a FIFO every writer is about to replace. The hook
# sidecar prints the hook-config remedy; another writer (the MCP config) names the cause.
_HOOK_REFUSAL = (
    "Refusing to merge hooks into a config that is not a regular file: .claude/apm-hooks.json."
    " Replace it with a regular file or remove it, then run 'apm install' to merge the"
    " package's hooks into it."
)
_MCP_REFUSAL = (
    "Refusing to write: .mcp.json is not a regular file (a FIFO, socket, device or"
    " directory), so it was not replaced. Replace it with a regular file or remove it, then"
    " run 'apm install' to redeploy it."
)
_RESYNC = "Run 'apm install' to re-sync deployed files with the lockfile."


def _lstat_tree(root: Path) -> dict[str, tuple[str, object]]:
    """Every path below *root* by lstat; a FIFO by its type, never opened."""
    state: dict[str, tuple[str, object]] = {}
    for directory, dirnames, filenames in os.walk(root):
        for name in sorted([*dirnames, *filenames]):
            path = Path(directory) / name
            if ".apm-local" in path.parts or path.name == ".apm-lifecycle.lock":
                continue  # per-run lock files, never durable state
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                state[path.as_posix()] = ("link", os.readlink(path))
            elif stat.S_ISREG(mode):
                state[path.as_posix()] = ("file", path.read_bytes())
            else:
                state[path.as_posix()] = ("other", stat.S_IFMT(mode))
    return state


@pytest.mark.parametrize(
    ("rel", "refusal"),
    [(".claude/apm-hooks.json", _HOOK_REFUSAL), (".mcp.json", _MCP_REFUSAL), (".mcp.json", None)],
    ids=["hook-sidecar", "mcp-config", "regular-control"],
)
def test_the_printed_chain_converges_past_a_fifo_where_apm_deploys(
    lifecycle_world: World,  # noqa: F811
    rel: str,
    refusal: str | None,
) -> None:
    """#7338: install refuses the FIFO by name within bounded time, writes nothing and
    prints a remedy; the remedy, then `apm install`, verbatim, ends at `audit --ci` rc 0."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("named pipes are unavailable")
    world = lifecycle_world
    _claude_package_world(world)
    path = world.project / rel
    assert path.is_file(), f"{rel} was not deployed"
    if refusal is None:  # control: a regular file reinstalls byte for byte, no refusal
        before = _lstat_tree(world.project)
        result = _apm(world, "install")
        assert result.returncode == 0, _evidence(result)
        assert "Refusing to" not in result.stdout + result.stderr, _evidence(result)
        assert _lstat_tree(world.project) == before
        return
    path.unlink()
    os.mkfifo(path)
    if rel.endswith("apm-hooks.json"):  # audit --ci at a FIFO .mcp.json is out of scope
        audited = _apm(world, "audit", "--ci")
        assert audited.returncode == 1, _evidence(audited)
        assert _RESYNC in " ".join((audited.stdout + audited.stderr).split()), _evidence(audited)
    before = _lstat_tree(world.project)

    started = time.monotonic()
    refused = _apm(world, "install")
    elapsed = time.monotonic() - started

    assert elapsed < 60, elapsed
    assert refused.returncode == 1, _evidence(refused)
    assert " ".join((refused.stdout + refused.stderr).split()).count(refusal) == 1, _evidence(
        refused
    )
    assert _lstat_tree(world.project) == before, "the refused install wrote"
    assert stat.S_ISFIFO(path.lstat().st_mode)

    # The printed remedy, verbatim: remove the named pipe, then run 'apm install'.
    path.unlink()
    installed = _apm(world, "install")
    assert installed.returncode == 0, _evidence(installed)
    assert path.is_file(), _evidence(installed)
    audited = _apm(world, "audit", "--ci")
    assert audited.returncode == 0, _evidence(audited)
