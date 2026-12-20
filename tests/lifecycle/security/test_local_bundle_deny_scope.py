"""A ``dependencies.deny`` pattern applies to a local bundle alike at both scopes (#7341).

A packed bundle directory is declared in the project's ``apm.yml`` (project scope)
or installed by path with ``-g`` (user scope). The org policy names it by its
package name (``**/<name>``, ``_local/<name>``) or by its path. Under ``block``
each install is refused with exit code 1 before anything is written; under
``warn`` it reports the same match and installs. The policy reference documents
that a bundle's package name is matched as ``_local/<name>``.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-policy-outcome-routing", "P-INV-I7"),
]

_SKIPPED_PARTS = {"cache", "logs", ".cache"}


def _bundle_dir(world: World) -> tuple[Path, str]:
    """Unpack the world's packed bundle into a directory; return it and its package name."""
    staging = world.root / "bundle-src"
    shutil.unpack_archive(world.packages["p-pack:bundle"].spec, staging)
    (lock,) = staging.rglob("apm.lock.yaml")
    bundle = world.root / "bdl"
    shutil.move(str(lock.parent), bundle)
    manifest = next(
        path
        for path in (bundle / "plugin.json", bundle / ".claude-plugin" / "plugin.json")
        if path.is_file()
    )
    name = json.loads(manifest.read_text(encoding="utf-8"))["name"]
    return bundle, name


def _policy(world: World, enforcement: str, pattern: str) -> Path:
    path = world.root / "org-policy.yml"
    document = {
        "name": "org",
        "version": "1.0",
        "enforcement": enforcement,
        "dependencies": {"deny": [pattern]},
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _files(root: Path) -> dict[str, bytes]:
    """Every file under *root* with its bytes, caches and logs aside."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not _SKIPPED_PARTS & set(path.relative_to(root).parts)
    }


def _install(world: World, scope: str, enforcement: str, pattern_kind: str):
    """Arrange the bundle and policy for *scope*; return (result, pattern, before, root)."""
    bundle, name = _bundle_dir(world)
    if scope == "project":
        declared = os.path.relpath(bundle, world.project)
        path_pattern = declared
    else:
        declared = str(bundle)
        path_pattern = declared
    pattern = {"name": f"**/{name}", "local": f"_local/{name}", "path": path_pattern}[pattern_kind]
    policy = _policy(world, enforcement, pattern)
    if scope == "project":
        manifest = world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["dependencies"]["apm"] = [declared]
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        world.env["APM_POLICY_SOURCE"] = str(policy)
        root, argv = world.project, ["install"]
    else:
        configured = driver.run(world, ["config", "set", "policy-source", str(policy)])
        assert configured.returncode == 0, configured.stdout + configured.stderr
        root, argv = world.home, ["install", "-g", declared]
    before = _files(root)
    return driver.run(world, argv), pattern, name, before, root


def _output(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("pattern_kind", ["name", "local", "path"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_blocking_deny_refuses_a_local_bundle_and_writes_nothing(
    lifecycle_world: World, scope: str, pattern_kind: str
) -> None:
    """Under ``enforcement: block`` the install exits 1, names the match, and changes no
    file. Red on main e029bc00 for the two project-scope name patterns (exit 0, the
    bundle deployed)."""
    world = lifecycle_world
    result, pattern, name, before, root = _install(world, scope, "block", pattern_kind)

    output = _output(result)
    assert result.returncode == 1, output
    assert f"denied by pattern: {pattern}" in output, output
    if pattern_kind != "path":
        assert f"_local/{name} -- denied by pattern: {pattern}" in output, output
    assert _files(root) == before, output
    assert output.isascii(), output


@pytest.mark.parametrize("pattern_kind", ["name", "local", "path"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_warning_deny_reports_a_local_bundle_and_installs(
    lifecycle_world: World, scope: str, pattern_kind: str
) -> None:
    """Under ``enforcement: warn`` the same match is reported, with the same wording at
    both scopes, and the bundle installs."""
    world = lifecycle_world
    result, pattern, name, before, root = _install(world, scope, "warn", pattern_kind)

    output = _output(result)
    assert result.returncode == 0, output
    assert f"denied by pattern: {pattern}" in output, output
    if pattern_kind != "path":
        assert f"_local/{name} -- denied by pattern: {pattern}" in output, output
    assert _files(root) != before, output
    assert output.isascii(), output
