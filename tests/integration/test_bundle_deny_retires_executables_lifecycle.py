"""APMLifecycle: a deny retires every executable of an installed local bundle (RA-025, #3956).

PROMISE: P-INV-I4 -- deny, revoke and tightening never widen what is deployed.
After the deny, ``apm audit --ci`` flags the stale bundle and names the
remedy; once ``apm install`` retires it, ``install --frozen`` and
``audit --ci`` both pass (I3).
"""

from __future__ import annotations

import re
import shlex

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
    pytest.mark.promise("P-INV-I4"),
    pytest.mark.promise("P-INV-I3"),
]

_BUNDLE = "p-exec:bundle"
_SERVER = "p-exec-mcp"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _apm(world: World, *args: str) -> CommandResult:
    return driver.run(world, list(args), entry_point=driver.driver_command("binary"))


def _ok(world: World, *args: str) -> CommandResult:
    result = _apm(world, *args)
    assert result.returncode == 0, _evidence(result)
    return result


def _executables(world: World) -> dict[str, list[str]]:
    """Deployed hook files and the files that configure the bundle's MCP server."""
    root = world.project
    found: dict[str, list[str]] = {"hook": [], "mcp": []}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or {"apm_modules", ".git", ".apm"} & set(rel.parts):
            continue
        if rel.name in ("apm.yml", "apm.lock.yaml"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "echo p-exec" in text and "hooks" in rel.as_posix():
            found["hook"].append(rel.as_posix())
        if _SERVER in text:
            found["mcp"].append(rel.as_posix())
    return found


def test_deny_then_install_retires_every_bundle_executable(
    lifecycle_world: World,  # noqa: F811
) -> None:
    world = lifecycle_world
    spec = world.packages[_BUNDLE].spec
    first = _apm(world, "install", spec)
    key = re.search(r'"(p-exec#[^"]+@sha256:[0-9a-f]+)"', first.stdout)
    assert key, _evidence(first)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("executables", {}).setdefault("allow", {})[key.group(1)] = {
        "hooks": True,
        "mcp": True,
        "bin": True,
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _ok(world, "install", spec)
    deployed = _executables(world)
    assert deployed["hook"] and deployed["mcp"], deployed

    denied = _ok(world, "deny", key.group(1))
    # The deny names the command that retires the bundle's executables; run it.
    hint = " ".join(f"{denied.stdout} {denied.stderr}".split())
    assert "apm install" in hint, _evidence(denied)
    stale = _apm(world, "audit", "--ci")
    assert stale.returncode != 0, "I3: audit --ci passed a denied bundle\n" + _evidence(stale)
    assert "apm install" in " ".join(f"{stale.stdout} {stale.stderr}".split()), _evidence(stale)
    _ok(world, "install")

    assert _executables(world) == {"hook": [], "mcp": []}, _evidence(denied)
    _ok(world, "install", "--frozen")
    _ok(world, "audit", "--ci")

    # A reinstall of the denied bundle names the deny, not a pending approval (RA-041).
    again = _ok(world, "install", spec)
    text = " ".join(f"{again.stdout} {again.stderr}".split())
    assert f"mcp is denied for this exact bundle ({key.group(1)})" in text, _evidence(again)
    assert "To approve this exact local bundle's mcp" not in text, _evidence(again)
    assert f"hooks is denied for this exact bundle ({key.group(1)})" in text, _evidence(again)
    assert "To approve this exact local bundle's hooks" not in text, _evidence(again)
    assert "not approved for this exact bundle content" not in text, _evidence(again)
    assert _executables(world)["mcp"] == [], _evidence(again)


@pytest.mark.parametrize("store", ["project", "user"])
@pytest.mark.parametrize("named", ["name", "name#version"])
def test_a_deny_for_the_bundle_name_holds_against_its_content_key_grant(
    lifecycle_world: World,  # noqa: F811
    store: str,
    named: str,
) -> None:
    """A deny written for the bundle's name (or name#version) holds for the exact-content
    key that grants it: audit --ci and --frozen refuse, the install retires every
    executable, and a reinstall names the deny."""
    import json
    from pathlib import Path

    world = lifecycle_world
    spec = world.packages[_BUNDLE].spec
    first = _apm(world, "install", spec)
    key = re.search(r'"(p-exec#[^"]+@sha256:[0-9a-f]+)"', first.stdout)
    assert key, _evidence(first)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    grant = {"hooks": True, "mcp": True, "bin": True}
    data.setdefault("executables", {}).setdefault("allow", {})[key.group(1)] = grant
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _ok(world, "install", spec)
    deployed = _executables(world)
    assert deployed["hook"] and deployed["mcp"], deployed

    versioned = key.group(1).split("@sha256:", 1)[0]
    deny_key = versioned if named == "name#version" else versioned.split("#", 1)[0]
    if store == "project":
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["executables"]["deny"] = {deny_key: {"hooks": True, "mcp": True, "bin": True}}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    else:
        config = Path(world.env["APM_HOME"]) / "config.json"
        stored = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
        stored.setdefault("executables", {"allow": {}})["deny"] = {
            deny_key: {"hooks": True, "mcp": True, "bin": True}
        }
        config.write_text(json.dumps(stored) + "\n", encoding="utf-8")

    if store == "project":
        stale = _apm(world, "audit", "--ci")
        assert stale.returncode != 0, "I3: audit --ci passed a denied bundle\n" + _evidence(stale)
    retired = _ok(world, "install")
    assert _executables(world) == {"hook": [], "mcp": []}, _evidence(retired)
    _ok(world, "install", "--frozen")
    _ok(world, "audit", "--ci")
    # A reinstall names the deny, not a pending approval.
    again = _ok(world, "install", spec)
    text = " ".join(f"{again.stdout} {again.stderr}".split())
    assert _executables(world) == {"hook": [], "mcp": []}, _evidence(again)
    assert "hooks is denied for this exact bundle" in text, _evidence(again)
    assert "To approve this exact local bundle's hooks" not in text, _evidence(again)

    # The printed way out, run verbatim (and any step it prints in turn), lifts the
    # name deny: approving the content key lifts every deny for the bundle's names.
    step = re.search(r"(apm approve (?:--user )?'?p-exec#[^'\s)]+'?)", text)
    for _ in range(2):
        assert step, text
        lifted = _apm(world, *shlex.split(step.group(1))[1:])
        if lifted.returncode == 0:
            break
        printed = " ".join(f"{lifted.stdout} {lifted.stderr}".split())
        step = re.search(r"(apm approve (?:--user )?'?p-exec#[^'\s)]+'?)", printed)
    assert lifted.returncode == 0, _evidence(lifted)
    _ok(world, "install", spec)
    restored = _executables(world)
    assert restored["hook"] and restored["mcp"], _evidence(lifted)
    _ok(world, "audit", "--ci")
