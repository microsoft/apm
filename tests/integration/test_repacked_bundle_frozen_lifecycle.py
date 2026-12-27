"""APMLifecycle: repacking an unchanged bundle keeps install --frozen honest (#7375).

PROMISE: P-INV-I3 -- ``apm install --frozen`` and ``apm audit --ci`` agree,
and a converged install writes nothing.
A repack records a new packing time in the bundle's packed ``apm.lock.yaml``
(reproducible packing is #5323), so a declared bundle no longer matches its
locked snapshot. ``--frozen`` and ``audit --ci`` refuse it honestly: they name
the bundle and its changed packed lockfile, write nothing, and the one remedy
they print converges when run as printed. A real content change is still
reported as a content change.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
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
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3"),
    pytest.mark.promise("P-INV-I7"),
]

_MANIFEST = {
    "name": "p-rep",
    "version": "1.0.0",
    "license": "MIT",
    "dependencies": {"apm": []},
}
_SKILL = "---\nname: rep-hello\ndescription: says hello\n---\nSay hello.\n"


def _evidence(result: CommandResult | subprocess.CompletedProcess[str]) -> str:
    return (
        f"command={result.args if isinstance(result, subprocess.CompletedProcess) else result.command!r}\n"
        f"exit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _apm(world: World, *args: str, scope: str = "project") -> CommandResult:
    return driver.run(world, list(args), scope=scope, entry_point=driver.driver_command("binary"))


def _audit_scope(scope: str) -> str:
    """``apm audit`` has no -g: at user scope it runs from APM_HOME."""
    return "apm-home" if scope == "user" else scope


def _ok(world: World, *args: str, scope: str = "project") -> CommandResult:
    result = _apm(world, *args, scope=scope)
    assert result.returncode == 0, _evidence(result)
    return result


def _text(result: CommandResult) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _source(world: World) -> Path:
    root = world.root / "authored" / "p-rep"
    (root / ".apm" / "skills" / "rep-hello").mkdir(parents=True)
    (root / "apm.yml").write_text(yaml.safe_dump(_MANIFEST), encoding="utf-8")
    (root / ".apm" / "skills" / "rep-hello" / "SKILL.md").write_text(_SKILL, encoding="ascii")
    return root


def _pack(world: World, source: Path, out: Path) -> Path:
    """``apm pack`` *source* into *out* (replaced); return the bundle directory."""
    shutil.rmtree(out, ignore_errors=True)
    packed = subprocess.run(
        [*driver.driver_command("binary"), "pack", "-o", str(out)],
        cwd=source,
        env=world.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert packed.returncode == 0, _evidence(packed)
    (bundle,) = sorted(out.iterdir())
    return bundle


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _state(root: Path) -> dict[str, bytes]:
    return {rel: data for rel, data in _tree(root).items() if ".git" not in rel.split("/")}


def _declare(world: World, bundle: Path, scope: str) -> Path:
    manifest = world.project / "apm.yml" if scope == "project" else world.apm_home / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {}).setdefault("apm", [])
    data["dependencies"]["apm"] = [*(data["dependencies"]["apm"] or []), str(bundle)]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return world.project if scope == "project" else world.apm_home


def _remedy(result: CommandResult) -> str:
    """The one ``apm install ...`` command the refusal prints."""
    text = _text(result)
    commands = {quoted for quoted in text.split("'")[1::2] if quoted.startswith("apm install")}
    assert len(commands) == 1, _evidence(result)
    return commands.pop()


def _repack(world: World, source: Path, out: Path) -> None:
    """Repack *source* unchanged; only the packed lockfile's packing time moves."""
    before = _tree(out)
    time.sleep(1.1)
    after = _tree(_pack(world, source, out).parent)
    changed = {rel for rel in before.keys() | after.keys() if before.get(rel) != after.get(rel)}
    assert {rel.rsplit("/", 1)[-1] for rel in changed} == {"apm.lock.yaml"}, changed


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_repack_is_refused_by_name_and_the_remedy_converges(
    lifecycle_world: World,  # noqa: F811
    scope: str,
) -> None:
    world = lifecycle_world
    source = _source(world)
    out = world.root / "dist"
    root = _declare(world, _pack(world, source, out), scope)
    _ok(world, "install", scope=scope)

    _repack(world, source, out)
    before = _state(root)
    frozen = _apm(world, "install", "--frozen", scope=scope)
    audit = _apm(world, "audit", "--ci", scope=_audit_scope(scope))
    assert frozen.returncode == 1, _evidence(frozen)
    assert audit.returncode == 1, _evidence(audit)
    assert _state(root) == before, "I7: a refused --frozen or audit changed durable state"
    for result in (frozen, audit):
        assert "p-rep" in _text(result), _evidence(result)
        assert "packed apm.lock.yaml changed" in _text(result), _evidence(result)
    remedy = _remedy(frozen)
    assert remedy == _remedy(audit), _evidence(audit)

    printed = shlex.split(remedy)
    # The driver adds --global at user scope; the printed remedy must carry it itself.
    assert ("-g" in printed or "--global" in printed) == (scope == "user"), _evidence(frozen)

    # The remedy, run exactly as printed, converges.
    _ok(world, *printed[1:], scope=scope)
    _ok(world, "install", "--frozen", scope=scope)
    _ok(world, "audit", "--ci", scope=_audit_scope(scope))
    settled = _state(root)
    _ok(world, "install", scope=scope)
    assert _state(root) == settled, "a converged repeat install wrote bytes"


def test_control_a_real_content_change_is_reported_as_a_content_change(
    lifecycle_world: World,  # noqa: F811
) -> None:
    world = lifecycle_world
    source = _source(world)
    out = world.root / "dist"
    _declare(world, _pack(world, source, out), "project")
    _ok(world, "install")

    skill = source / ".apm" / "skills" / "rep-hello" / "SKILL.md"
    skill.write_text(_SKILL + "Say it twice.\n", encoding="ascii")
    _pack(world, source, out)
    frozen = _apm(world, "install", "--frozen")
    audit = _apm(world, "audit", "--ci")
    for result in (frozen, audit):
        assert result.returncode == 1, _evidence(result)
        assert "content differs from its locked snapshot" in _text(result), _evidence(result)
        assert "packed apm.lock.yaml" not in _text(result), _evidence(result)


def test_a_repack_under_a_redirected_root_is_refused_by_name(
    lifecycle_world: World,  # noqa: F811
) -> None:
    world = lifecycle_world
    source = _source(world)
    out = world.root / "dist"
    _declare(world, _pack(world, source, out), "project")
    target = world.root / "target"
    _ok(world, "install", "--root", str(target))
    assert not (world.project / "apm_modules").exists()

    _repack(world, source, out)
    before = _state(target)
    frozen = _apm(world, "install", "--root", str(target), "--frozen")
    assert frozen.returncode == 1, _evidence(frozen)
    assert _state(target) == before, "I7: a refused --frozen changed durable state"
    assert "packed apm.lock.yaml changed" in _text(frozen), _evidence(frozen)


def test_control_a_source_package_lockfile_change_is_a_content_change(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """An APM source package with a plugin.json is no bundle: never called repacked."""
    world = lifecycle_world
    source = _source(world)
    (source / "plugin.json").write_text('{"name": "p-rep", "version": "1.0.0"}', encoding="ascii")
    lock = source / "apm.lock.yaml"
    lock.write_text("lockfile_version: '1'\ndependencies: []\n", encoding="ascii")
    _declare(world, source, "project")
    _ok(world, "install")
    assert (world.project / "apm_modules" / "_local" / "p-rep" / "apm.lock.yaml").is_file()

    lock.write_text(lock.read_text(encoding="ascii") + "# edited\n", encoding="ascii")
    frozen = _apm(world, "install", "--frozen")
    audit = _apm(world, "audit", "--ci")
    for result in (frozen, audit):
        assert result.returncode == 1, _evidence(result)
        assert "content differs from its locked snapshot" in _text(result), _evidence(result)
        assert "repacked" not in _text(result), _evidence(result)
