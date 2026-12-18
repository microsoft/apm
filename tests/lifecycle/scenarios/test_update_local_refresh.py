"""``apm update`` refreshes a changed local dependency like ``apm install`` (#5463).

PROMISE: P-INV-I1 -- after ``apm update`` the lockfile matches the deployed
files: a local dependency whose content changed is re-snapshotted and
redeployed, so ``install --frozen`` then succeeds (source:
install/helpers/plan_inputs.py build_resolved_update_plan).
PROMISE: P-INV-I2 -- an update with no local change writes nothing.
CELL: OP=update SRC=local-path PRIM=skill SCOPE=project LOCK=consistent UPDATE
"""

from __future__ import annotations

import shutil

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world.contract import World
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I7", "P-INV-I8"),
]

_NO_OP = "All dependencies already at their latest matching refs."
_REMOTE = "lifecycle/p-skill"


def _text(result) -> str:
    return result.stdout + result.stderr


def _assert_ok(result, label: str) -> None:
    assert result.returncode == 0, f"{label}: {_text(result)}"


def _body(name: str) -> str:
    return f"---\nname: {name}\ndescription: Local skill {name}.\n---\n\nUse {name} v1.\n"


def _vendor(world: World, *names: str) -> None:
    factory = LocalPackageFactory(world.project / "vendor")
    for name in names:
        factory.add_skill(factory.create(name, version="1.0.0"), name, _body(name))


def _skill_source(world: World, name: str):
    matches = sorted((world.project / "vendor" / name).rglob("SKILL.md"))
    assert len(matches) == 1, matches
    return matches[0]


def _deployed(world: World, name: str) -> str:
    return (world.project / ".agents" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _bump(world: World, name: str, version: str = "1.1.0") -> None:
    source = _skill_source(world, name)
    source.write_text(
        source.read_text(encoding="utf-8").replace(" v1.", f" v{version}."), encoding="utf-8"
    )
    manifest = world.project / "vendor" / name / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["version"] = version
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _row(world: World, name: str) -> dict:
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    wanted = name if name == _REMOTE else f"./vendor/{name}"
    rows = [
        row
        for row in lock["dependencies"]
        if wanted in (row.get("local_path"), row.get("repo_url"))
    ]
    assert len(rows) == 1, lock["dependencies"]
    return rows[0]


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project)


def test_local_version_bump_through_outdated_and_update(lifecycle_world: World) -> None:
    """A changed local package is redeployed by ``update -y``; a remote one is untouched."""
    world = lifecycle_world
    _vendor(world, "a")
    _assert_ok(driver.run(world, ["install", "./vendor/a", _REMOTE]), "install")
    assert "Use a v1." in _deployed(world, "a")
    old_local = _row(world, "a")
    old_remote = _row(world, _REMOTE)

    _bump(world, "a")
    outdated = driver.run(world, ["outdated"])
    assert outdated.returncode in (0, 1), _text(outdated)

    frozen = driver.run(world, ["install", "--frozen"])
    assert frozen.returncode == 1, _text(frozen)
    assert "local dependency content does not match apm.lock.yaml" in _text(frozen)

    updated = driver.run(world, ["update", "-y"])
    _assert_ok(updated, "update")
    assert _NO_OP not in _text(updated), _text(updated)
    assert "Use a v1.1.0." in _deployed(world, "a"), _text(updated)
    new_local = _row(world, "a")
    assert new_local["content_hash"] != old_local["content_hash"]
    assert new_local.get("version") == "1.1.0", new_local
    assert _row(world, _REMOTE) == old_remote

    _assert_ok(driver.run(world, ["install", "--frozen"]), "install --frozen after update")
    # The rows update wrote are the ones install writes for the same tree.
    updated_state = _snapshot(world)
    _assert_ok(driver.run(world, ["install"]), "install after update")
    assert _snapshot(world) == updated_state

    converged = _snapshot(world)
    again = driver.run(world, ["update", "-y"])
    _assert_ok(again, "converged update")
    assert _NO_OP in _text(again), _text(again)
    assert _snapshot(world) == converged


def test_update_without_local_change_writes_nothing(lifecycle_world: World) -> None:
    world = lifecycle_world
    _vendor(world, "a")
    _assert_ok(driver.run(world, ["install", "./vendor/a"]), "install")
    before = _snapshot(world)

    result = driver.run(world, ["update", "-y"])

    _assert_ok(result, "update")
    assert _NO_OP in _text(result), _text(result)
    assert _snapshot(world) == before


@pytest.mark.parametrize("keep_mcp", [False, True], ids=["empty", "mcp-only"])
def test_update_retires_the_last_removed_package(lifecycle_world: World, keep_mcp: bool) -> None:
    """Removing the last package still previews and applies a dependency removal."""
    world = lifecycle_world
    _vendor(world, "a")
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    services = []
    if keep_mcp:
        services = [
            {"name": "keep", "registry": False, "transport": "http", "url": "https://x.test/mcp"}
        ]
    data["dependencies"] = {"apm": ["./vendor/a"], "mcp": services}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_ok(driver.run(world, ["install"]), "install")
    assert _row(world, "a")["local_path"] == "./vendor/a"
    assert "Use a v1." in _deployed(world, "a")
    mcp_config = world.project / ".mcp.json"
    if keep_mcp:
        mcp_before = mcp_config.read_bytes()
        assert b'"keep"' in mcp_before

    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    before = _snapshot(world)

    preview = driver.run(world, ["update", "--dry-run"])

    _assert_ok(preview, "preview removal")
    assert "1 removed" in _text(preview), _text(preview)
    assert "[-] _local/a" in _text(preview), _text(preview)
    assert _snapshot(world) == before

    unconfirmed = driver.run(world, ["update"])

    assert unconfirmed.returncode == 1, _text(unconfirmed)
    assert "Cannot prompt for confirmation" in _text(unconfirmed), _text(unconfirmed)
    assert _snapshot(world) == before

    updated = driver.run(world, ["update", "--yes"])

    _assert_ok(updated, "apply removal")
    assert "Removed 1 APM dependency." in _text(updated), _text(updated)
    assert not (world.project / ".agents" / "skills" / "a" / "SKILL.md").exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert not lock["dependencies"]
    assert manifest.read_bytes() == before.manifest_bytes
    if keep_mcp:
        assert mcp_config.read_bytes() == mcp_before
        assert lock["mcp_servers"] == ["keep"]

    converged = _snapshot(world)
    _assert_ok(driver.run(world, ["update", "--yes"]), "converged update")
    assert _snapshot(world) == converged


def test_update_keeps_an_edited_skill_from_the_last_removed_package(lifecycle_world: World) -> None:
    world = lifecycle_world
    _vendor(world, "a")
    _assert_ok(driver.run(world, ["install", "./vendor/a"]), "install")
    deployed = world.project / ".agents" / "skills" / "a" / "SKILL.md"
    edited = deployed.read_bytes() + b"\nLocal notes.\n"
    deployed.write_bytes(edited)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    row = _row(world, "a")

    updated = driver.run(world, ["update", "--yes"])

    _assert_ok(updated, "apply removal with edits")
    assert "1 removed" in _text(updated), _text(updated)
    assert "No dependency changes were applied." in _text(updated), _text(updated)
    assert deployed.read_bytes() == edited
    assert _row(world, "a") == row


def test_update_skips_scripts_when_retiring_the_last_package(lifecycle_world: World) -> None:
    """An empty manifest still fires no update scripts while its removal applies (#5892)."""
    world = lifecycle_world
    _vendor(world, "a")
    marker = world.project.parent / "update-scripts.log"
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": ["./vendor/a"]}
    data["lifecycle"] = {
        event: [{"type": "command", "bash": f"echo {event} >> '{marker}'"}]
        for event in ("pre-update", "post-update")
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_ok(driver.run(world, ["lifecycle", "trust"]), "trust scripts")
    _assert_ok(driver.run(world, ["install"]), "install")

    control = driver.run(world, ["update", "--yes"])

    _assert_ok(control, "update with a declared package")
    assert "pre-update" in marker.read_text(encoding="utf-8").split(), _text(control)
    marker.unlink()

    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    updated = driver.run(world, ["update", "-y"])

    _assert_ok(updated, "retire the last package")
    assert not marker.exists(), _text(updated)
    assert "Removed 1 APM dependency." in _text(updated), _text(updated)
    assert not (world.project / ".agents" / "skills" / "a" / "SKILL.md").exists()
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert not lock["dependencies"]


def test_update_named_local_refreshes_only_that_dependency(lifecycle_world: World) -> None:
    world = lifecycle_world
    _vendor(world, "a", "b")
    _assert_ok(driver.run(world, ["install", "./vendor/a", "./vendor/b"]), "install")
    old_b = _row(world, "b")
    _bump(world, "a")
    _bump(world, "b")

    result = driver.run(world, ["update", "-y", "./vendor/a"])

    _assert_ok(result, "update ./vendor/a")
    assert "Use a v1.1.0." in _deployed(world, "a"), _text(result)
    assert "Use b v1." in _deployed(world, "b"), _text(result)
    assert "v1.1.0" not in _deployed(world, "b"), _text(result)
    assert _row(world, "b") == old_b


def test_update_with_deleted_local_source_names_the_fix(lifecycle_world: World) -> None:
    world = lifecycle_world
    _vendor(world, "a")
    _assert_ok(driver.run(world, ["install", "./vendor/a"]), "install")
    shutil.rmtree(world.project / "vendor" / "a")
    before = _snapshot(world)

    result = driver.run(world, ["update", "-y"])

    assert result.returncode == 1, _text(result)
    assert _NO_OP not in _text(result), _text(result)
    assert "./vendor/a" in _text(result), _text(result)
    assert "Restore the source or correct the dependency path" in _text(result)
    assert "'apm install'" in _text(result), _text(result)
    assert _snapshot(world) == before


def test_update_keeps_an_unchanged_legacy_plugin_and_refreshes_a_transitive_local(
    lifecycle_world: World,
) -> None:
    """A plugin without apm.yml is normalized after its copy; that is no change.

    A local package's own local dependency is refreshed when it changes.
    """
    world = lifecycle_world
    plugin = world.project / "vendor" / "plug"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "plug", "version": "1.0.0"}', encoding="utf-8"
    )
    factory = LocalPackageFactory(world.project / "vendor")
    factory.add_skill(factory.create("u", version="1.0.0"), "u", _body("u"))
    parent = factory.create("t", version="1.0.0", dependencies=["../u"])
    factory.add_skill(parent, "t", _body("t"))
    plugin_skill = plugin / "skills" / "ps" / "SKILL.md"
    plugin_skill.parent.mkdir(parents=True)
    plugin_skill.write_text(_body("ps"), encoding="utf-8")
    _assert_ok(driver.run(world, ["install", "./vendor/plug", "./vendor/t"]), "install")
    before = _snapshot(world)

    unchanged = driver.run(world, ["update", "-y"])

    _assert_ok(unchanged, "unchanged update")
    assert _NO_OP in _text(unchanged), _text(unchanged)
    assert _snapshot(world) == before

    _bump(world, "u")
    changed = driver.run(world, ["update", "-y"])

    _assert_ok(changed, "update")
    assert "Use u v1.1.0." in _deployed(world, "u"), _text(changed)
    assert "Updated 1 APM dependency." in _text(changed), _text(changed)
    _assert_ok(driver.run(world, ["install", "--frozen"]), "install --frozen after update")


@pytest.mark.parametrize("named", [False, True], ids=["all", "named-parent"])
def test_update_with_deleted_transitive_local_names_the_fix(
    lifecycle_world: World, named: bool
) -> None:
    """A deleted local dependency of an unchanged local package fails the update."""
    world = lifecycle_world
    factory = LocalPackageFactory(world.project / "vendor")
    factory.add_skill(factory.create("u", version="1.0.0"), "u", _body("u"))
    parent = factory.create("t", version="1.0.0", dependencies=["../u"])
    factory.add_skill(parent, "t", _body("t"))
    _assert_ok(driver.run(world, ["install", "./vendor/t"]), "install")
    shutil.rmtree(world.project / "vendor" / "u")
    before = _snapshot(world)

    result = driver.run(world, ["update", "-y", *(["./vendor/t"] if named else [])])

    assert result.returncode == 1, _text(result)
    assert _NO_OP not in _text(result), _text(result)
    assert "Local package path does not exist: ../u" in _text(result), _text(result)
    assert "'apm install'" in _text(result), _text(result)
    assert _snapshot(world) == before


@pytest.mark.parametrize("source", ["project", "user"])
def test_update_dry_run_runs_no_lifecycle_script(lifecycle_world: World, source: str) -> None:
    """A preview executes nothing: no lifecycle event fires on ``update --dry-run`` (#4484).

    The dependency declares scripts too. The real update still fires the project
    or user scripts and, as before, never the dependency's own.
    """
    world = lifecycle_world
    _vendor(world, "a")
    marker = world.project.parent / "update-scripts.log"
    scripts = {
        event: [{"type": "command", "bash": f"echo {event} >> '{marker}'"}]
        for event in ("pre-install", "post-install", "pre-update", "post-update")
    }
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": ["./vendor/a"]}
    dependency = world.project / "vendor" / "a" / "apm.yml"
    declared = yaml.safe_load(dependency.read_text(encoding="utf-8"))
    declared["lifecycle"] = {
        event: [{"type": "command", "bash": f"echo dep-{event} >> '{marker}'"}] for event in scripts
    }
    dependency.write_text(yaml.safe_dump(declared), encoding="utf-8")
    holder = world.apm_home / "apm.yml" if source == "user" else manifest
    if source == "project":
        data["lifecycle"] = scripts
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    if source == "user":
        user = yaml.safe_load(holder.read_text(encoding="utf-8")) if holder.exists() else {}
        user = user or {"name": "user", "version": "1.0.0"}
        user["lifecycle"] = scripts
        holder.parent.mkdir(parents=True, exist_ok=True)
        holder.write_text(yaml.safe_dump(user), encoding="utf-8")
    else:
        _assert_ok(driver.run(world, ["lifecycle", "trust"]), "trust scripts")
    _assert_ok(driver.run(world, ["install"]), "install")
    marker.unlink(missing_ok=True)
    _bump(world, "a")
    before = _snapshot(world)
    project_tree = ArtifactSnapshot.capture(world.project)
    home_tree = ArtifactSnapshot.capture(world.apm_home)

    preview = driver.run(world, ["update", "--dry-run"])

    _assert_ok(preview, "update --dry-run")
    assert "Dry run: no changes applied." in _text(preview), _text(preview)
    assert not marker.exists(), marker.read_text(encoding="utf-8")
    assert _snapshot(world) == before
    # Every byte under the project and APM home, logs and trust records included.
    assert_unchanged(project_tree, ArtifactSnapshot.capture(world.project))
    assert_unchanged(home_tree, ArtifactSnapshot.capture(world.apm_home))

    applied = driver.run(world, ["update", "--yes"])

    _assert_ok(applied, "update --yes")
    # The real update runs every script exactly as before: all four events, in
    # order, once each, and never the dependency's own.
    fired = marker.read_text(encoding="utf-8").split()
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"], _text(applied)


def test_update_runs_pre_scripts_only_after_consent(lifecycle_world: World) -> None:
    """A run refused at the consent gate runs no pre-update or pre-install script (#6410, #6425).

    Without a terminal and without ``--yes`` the update stops at consent with
    today's exit code and message, and changes nothing. ``--yes`` runs
    ``pre-update`` then ``pre-install``, each exactly once, before applying.
    """
    world = lifecycle_world
    _vendor(world, "a")
    marker = world.project.parent / "update-scripts.log"
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": ["./vendor/a"]}
    data["lifecycle"] = {
        event: [{"type": "command", "bash": f"echo {event} >> '{marker}'"}]
        for event in ("pre-update", "pre-install", "post-install", "post-update")
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_ok(driver.run(world, ["lifecycle", "trust"]), "trust scripts")
    _assert_ok(driver.run(world, ["install"]), "install")
    marker.unlink(missing_ok=True)
    _bump(world, "a")
    before = _snapshot(world)
    project_tree = ArtifactSnapshot.capture(world.project)

    refused = driver.run(world, ["update"])

    assert refused.returncode == 1, _text(refused)
    assert "Cannot prompt for confirmation in non-interactive shell." in _text(refused)
    assert not marker.exists(), marker.read_text(encoding="utf-8")
    assert _snapshot(world) == before
    assert_unchanged(project_tree, ArtifactSnapshot.capture(world.project))

    applied = driver.run(world, ["update", "--yes"])

    _assert_ok(applied, "update --yes")
    fired = marker.read_text(encoding="utf-8").split()
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"], _text(applied)
    assert "Use a v1.1.0." in _deployed(world, "a")


@pytest.mark.parametrize("mode", ["dev", "ci"])
def test_a_no_op_update_fires_only_the_pre_scripts(lifecycle_world: World, mode: str) -> None:
    """An approved ``apm update --yes`` with nothing to change fires ``pre-update`` and
    ``pre-install`` only; ``post-install`` and ``post-update`` fire only when something
    changed (docs/.../reference/cli/lifecycle.md, released behaviour). Control: the
    same session with a changed package fires all four, in order.
    """
    world = lifecycle_world
    _vendor(world, "a")
    marker = world.project.parent / "update-scripts.log"
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": ["./vendor/a"]}
    data["lifecycle"] = {
        event: [{"type": "command", "bash": f"echo {event} >> '{marker}'"}]
        for event in ("pre-update", "pre-install", "post-install", "post-update")
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_ok(driver.run(world, ["lifecycle", "trust"]), "trust scripts")
    _assert_ok(driver.run(world, ["install"]), "install")
    marker.unlink(missing_ok=True)
    if mode == "ci":
        world.env["CI"] = "true"
        world.env["GITHUB_ACTIONS"] = "true"
    before = _snapshot(world)

    no_op = driver.run(world, ["update", "--yes"])

    _assert_ok(no_op, "no-op update --yes")
    assert _NO_OP in _text(no_op), _text(no_op)
    assert marker.read_text(encoding="utf-8").split() == ["pre-update", "pre-install"], _text(no_op)
    assert _snapshot(world) == before
    marker.unlink()
    _bump(world, "a")

    changed = driver.run(world, ["update", "--yes"])

    _assert_ok(changed, "update --yes with a change")
    fired = marker.read_text(encoding="utf-8").split()
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"], _text(changed)
    assert "Use a v1.1.0." in _deployed(world, "a")


@pytest.mark.parametrize("revoked_by", ["pre-update", "before-update"])
def test_update_runs_no_project_script_after_trust_is_revoked(
    lifecycle_world: World, revoked_by: str
) -> None:
    """Project-script trust is read when each script runs, never reused (#6425).

    Revoking trust (inside ``pre-update``, or before the update starts) stops
    the project ``pre-install`` and ``post-install`` scripts; user-tier
    scripts still run.
    """
    import shlex
    import sys

    world = lifecycle_world
    _vendor(world, "a")
    marker = world.project.parent / "update-scripts.log"
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": ["./vendor/a"]}
    project_scripts = {
        event: [{"type": "command", "bash": f"echo project-{event} >> '{marker}'"}]
        for event in ("pre-install", "post-install")
    }
    if revoked_by == "pre-update":
        # ``apm lifecycle untrust`` waits on the lifecycle lock the running
        # update holds, so the script revokes through the same trust owner.
        revoke = (
            "from pathlib import Path; "
            "from apm_cli.core.script_trust import untrust_project_scripts; "
            f"untrust_project_scripts(Path({str(manifest)!r}))"
        )
        untrust = shlex.join([sys.executable, "-c", revoke])
        project_scripts["pre-update"] = [{"type": "command", "bash": untrust}]
    data["lifecycle"] = project_scripts
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    user_manifest = world.apm_home / "apm.yml"
    user = (
        yaml.safe_load(user_manifest.read_text(encoding="utf-8")) if user_manifest.exists() else {}
    )
    user = user or {"name": "user", "version": "1.0.0"}
    user["lifecycle"] = {
        event: [{"type": "command", "bash": f"echo user-{event} >> '{marker}'"}]
        for event in ("pre-install", "post-install")
    }
    user_manifest.parent.mkdir(parents=True, exist_ok=True)
    user_manifest.write_text(yaml.safe_dump(user), encoding="utf-8")
    _assert_ok(driver.run(world, ["lifecycle", "trust"]), "trust scripts")
    _assert_ok(driver.run(world, ["install"]), "install")
    if revoked_by == "before-update":
        _assert_ok(driver.run(world, ["lifecycle", "untrust"]), "untrust scripts")
    marker.unlink(missing_ok=True)
    _bump(world, "a")

    applied = driver.run(world, ["update", "--yes"])

    _assert_ok(applied, "update --yes")
    fired = marker.read_text(encoding="utf-8").split() if marker.exists() else []
    assert fired == ["user-pre-install", "user-post-install"], _text(applied)
    assert "Use a v1.1.0." in _deployed(world, "a")
