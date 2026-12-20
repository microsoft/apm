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
import re
import shlex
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


def _subject(pattern_kind: str, name: str, pattern: str) -> str:
    """The identity the policy line names: ``_local/<name>``, or the path as given."""
    return pattern if pattern_kind == "path" else f"_local/{name}"


@pytest.mark.parametrize("pattern_kind", ["name", "local", "path"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_blocking_deny_refuses_a_local_bundle_and_writes_nothing(
    lifecycle_world: World, scope: str, pattern_kind: str
) -> None:
    """Under ``enforcement: block`` the install exits 1, names the match, changes no file
    and offers no approval for the refused bundle. Red on main e029bc00: the two
    project-scope name patterns and the -g path pattern exit 0 with the bundle deployed,
    and a -g name refusal first prints an ``apm approve -g`` hint that cannot succeed."""
    world = lifecycle_world
    result, pattern, name, before, root = _install(world, scope, "block", pattern_kind)

    output = _output(result)
    subject = _subject(pattern_kind, name, pattern)
    assert result.returncode == 1, output
    assert output.count(f"{subject} -- denied by pattern: {pattern}") == 1, output
    assert "apm approve" not in output, output
    assert _files(root) == before, output
    assert output.isascii(), output


@pytest.mark.parametrize("pattern_kind", ["name", "local", "path"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_warning_deny_reports_a_local_bundle_and_installs(
    lifecycle_world: World, scope: str, pattern_kind: str
) -> None:
    """Under ``enforcement: warn`` the same match is reported once, with the same wording
    at both scopes, and the bundle installs. Red on main e029bc00 for the project-scope
    name patterns and the -g path pattern (no line)."""
    world = lifecycle_world
    result, pattern, name, before, root = _install(world, scope, "warn", pattern_kind)

    output = _output(result)
    subject = _subject(pattern_kind, name, pattern)
    assert result.returncode == 0, output
    assert output.count(f"[{subject}] denied by pattern: {pattern}") == 1, output
    assert _files(root) != before, output
    assert output.isascii(), output


def test_an_admitted_bundle_approval_hint_runs_as_printed(lifecycle_world: World) -> None:
    """Control for the refusal cells: when policy admits the bundle, the approval hint
    the -g install prints runs verbatim, and the rerun it names no longer skips."""
    world = lifecycle_world
    result, _pattern, _name, _before, _root = _install(world, "user", "warn", "name")
    output = _output(result)
    assert result.returncode == 0, output
    approvals = sorted(set(re.findall(r"apm approve -g '[^']+'", output)))
    assert approvals, output

    for command in approvals:
        approved = driver.run(world, shlex.split(command)[1:])
        assert approved.returncode == 0, _output(approved)

    bundle = world.root / "bdl"
    rerun = driver.run(world, ["install", "-g", str(bundle)])
    rerun_output = _output(rerun)
    assert rerun.returncode == 0, rerun_output
    assert "apm approve -g" not in rerun_output, rerun_output
    assert rerun_output.isascii(), rerun_output


_UNREADABLE = "cannot determine the bundle's name for dependencies.deny"


def _declare_bundle(world: World, bundle: Path, policy_document: dict) -> Path:
    """Declare *bundle* in the project's apm.yml and point APM_POLICY_SOURCE at a policy."""
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [os.path.relpath(bundle, world.project)]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    policy = world.root / "org-policy.yml"
    policy.write_text(yaml.safe_dump(policy_document), encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    return policy


@pytest.mark.parametrize("enforcement", ["block", "warn", "no-deny"])
def test_a_bundle_whose_name_cannot_be_read_fails_closed_under_a_blocking_deny(
    lifecycle_world: World, enforcement: str
) -> None:
    """A declared bundle whose apm.lock.yaml is a directory cannot present its name.
    Under a blocking deny the install is refused before any write and says why; under
    warn one line says the name was not checked; without a deny list nothing is said.
    Red on 9f3288fd: the blocking cell installs with no policy line."""
    world = lifecycle_world
    bundle, name = _bundle_dir(world)
    lock = bundle / "apm.lock.yaml"
    lock.unlink()
    lock.mkdir()
    document: dict = {"name": "org", "version": "1.0", "enforcement": "block"}
    if enforcement != "no-deny":
        document["enforcement"] = enforcement
        document["dependencies"] = {"deny": [f"**/{name}"]}
    _declare_bundle(world, bundle, document)
    before = _files(world.project)

    result = driver.run(world, ["install"])

    output = _output(result)
    assert output.isascii(), output
    if enforcement == "block":
        assert result.returncode == 1, output
        assert output.count(_UNREADABLE) == 1, output
        assert "apm approve" not in output, output
        assert _files(world.project) == before, output
    elif enforcement == "warn":
        assert output.count(_UNREADABLE) == 1, output
        assert output.count("its name was not checked") == 1, output
    else:
        assert _UNREADABLE not in output, output


def test_a_root_install_meets_the_name_deny_of_a_declared_bundle(lifecycle_world: World) -> None:
    """``apm install --root DIR`` reads the declared bundle next to apm.yml, not under
    DIR, so a blocking name deny refuses it and nothing is written in either place.
    Red on 9f3288fd: the bundle installs into DIR."""
    world = lifecycle_world
    bundle, name = _bundle_dir(world)
    _declare_bundle(
        world,
        bundle,
        {
            "name": "org",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"deny": [f"**/{name}"]},
        },
    )
    deploy = world.root / "deploy-root"
    deploy.mkdir()
    before = (_files(world.project), _files(deploy))

    result = driver.run(world, ["install", "--root", str(deploy)])

    output = _output(result)
    assert result.returncode == 1, output
    assert output.count(f"_local/{name} -- denied by pattern: **/{name}") == 1, output
    assert (_files(world.project), _files(deploy)) == before, output
    assert output.isascii(), output
