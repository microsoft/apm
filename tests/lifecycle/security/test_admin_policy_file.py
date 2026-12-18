"""An admin-managed system policy file governs user and project installs (#3703, slice 2).

PROMISE: an administrator's policy file (``/etc/apm/policy.yml``, ``/Library/
Application Support/apm/policy.yml``, ``%ProgramData%\\apm\\policy.yml``) applies
to user-scope and project commands. APM refuses the file when a non-
administrator can write it or when it is a link. ``required: true`` makes an
unusable policy fail closed, and under it ``--no-policy`` and
``APM_POLICY_DISABLE=1`` are refused, naming the file. Without ``required``
both keep working as today (source: amendment 0.1.97, scope record
https://github.com/microsoft/apm/issues/3703#issuecomment-7754699677).

The installed binary cannot write a system path in a test, so the cells name
the admin file with ``APM_TEST_ADMIN_POLICY_FILE``. The seam only ever adds an
admin file: the system path keeps applying, so it cannot loosen policy.

CELL. OP=install SCOPE in {user, project} x FILE in {deny, link, writable by
others, required + unreachable} x BYPASS in {--no-policy, APM_POLICY_DISABLE}
under required, and without it.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, routes
from tests.lifecycle.world.scopes import use_policy
from tests.lifecycle.world.services import ALLOWED_PACKAGE, DENIED_PACKAGE, policy_documents
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-OWN-policy-outcome-routing"),
]

ADMIN_ENV = "APM_TEST_ADMIN_POLICY_FILE"
SOURCE_HOST = routes.MIRROR_HOSTS[0]
_POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes and links")


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _admin_file(world: World, document: dict, *, name: str = "admin-policy.yml") -> Path:
    folder = world.root / "admin"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    path.chmod(0o644)
    world.env[ADMIN_ENV] = str(path)
    return path


def _deny(**extra: object) -> dict:
    document = dict(policy_documents()["deny-pkg"])
    document.update(extra)
    return document


def _install(world: World, scope: str, *flags: str) -> CommandResult:
    return driver.run(world, ["install", *flags, world.packages[DENIED_PACKAGE].spec], scope=scope)


def _deployed(world: World, scope: str, package: str = DENIED_PACKAGE) -> bool:
    root = world.apm_home if scope == "user" else world.project
    lock = root / "apm.lock.yaml"
    return lock.is_file() and package in lock.read_text(encoding="utf-8")


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


@pytest.mark.parametrize("scope", ["user", "project"])
def test_an_admin_file_that_denies_the_package_refuses_it(
    lifecycle_world: World, scope: str
) -> None:
    # At user scope (`apm install -g`) the machine (admin) layer applies even though no
    # org policy reaches it: the refusal names the admin file, and ~/.apm (the user
    # manifest and lock) and HOME's harness roots keep every byte.
    world = lifecycle_world
    admin = _admin_file(world, _deny())
    roots = (world.apm_home, world.home) if scope == "user" else (world.project,)
    before = [_tree(root) for root in roots]

    result = _install(world, scope)

    assert result.returncode == 1, _output(result)
    assert admin.name in _output(result), _output(result)
    assert not _deployed(world, scope)
    after = [_tree(root) for root in roots]
    assert after == before, (
        [sorted(set(a) ^ set(b)) for a, b in zip(after, before, strict=True)],
        result,
    )


def test_an_admin_file_that_denies_one_package_still_installs_another_globally(
    lifecycle_world: World,
) -> None:
    """Negative control: under the same admin deny, an allowed package installs at
    user scope, so the refusal above is the admin rule, not a broken -g install."""
    world = lifecycle_world
    _admin_file(world, _deny())

    result = driver.run(world, ["install", world.packages[ALLOWED_PACKAGE].spec], scope="user")

    assert result.returncode == 0, _output(result)
    assert _deployed(world, "user", ALLOWED_PACKAGE), _output(result)


def _policy_file(world: World, name: str, document: dict) -> Path:
    path = world.root / name
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _deny_beside_allow_only(world: World, merge: str) -> tuple[tuple[str, ...], str]:
    """One deny layer beside an allow-only layer at merge point *merge*: the install
    flags, and the file the Policy: line must name."""
    allow = dict(policy_documents()["allow"])
    if merge.startswith("admin"):
        named = _admin_file(world, _deny()).name
        if merge == "admin+discovery":
            use_policy(world, "allow")
            return (), named
        return ("--policy", str(_policy_file(world, "allow-policy.yml", allow))), named
    if merge == "extends":
        parent = _policy_file(world, "deny-parent.yml", _deny())
        leaf = _policy_file(world, "allow-leaf.yml", {**allow, "extends": str(parent)})
        return ("--policy", str(leaf)), leaf.name
    if merge == "policy-flag+discovery":
        use_policy(world, "allow")
    else:  # source-env+policy-flag
        world.env["APM_POLICY_SOURCE"] = str(_policy_file(world, "allow-policy.yml", allow))
    deny = _policy_file(world, "deny-policy.yml", _deny())
    return ("--policy", str(deny)), deny.name


@pytest.mark.parametrize(
    "merge",
    [
        "admin+discovery",
        "admin+policy-flag",
        "policy-flag+discovery",
        "source-env+policy-flag",
        "extends",
    ],
)
def test_every_policy_merge_keeps_a_deny_beside_an_allow_only_layer(
    lifecycle_world: World, merge: str
) -> None:
    """Strictest wins at every merge point (admin layer, explicit compose, extends
    chain): an allow-only layer never turns a merged deny into "present but empty"."""
    world = lifecycle_world
    flags, named = _deny_beside_allow_only(world, merge)

    result = _install(world, "project", *flags)

    said = _output(result)
    assert result.returncode == 1, said
    lines = said.splitlines()
    violations = [line for line in lines if "[x] Policy violation" in line]
    assert len(violations) == 1 and DENIED_PACKAGE in violations[0], said
    assert [line for line in lines if "Policy:" in line and named in line], said
    assert "present but empty" not in said, said
    assert not _deployed(world, "project")


def test_an_admin_deny_and_an_org_deny_are_both_enforced(lifecycle_world: World) -> None:
    """Deny lists union across layers: the admin file denies one package, the
    discovered org policy another, and each is refused at project scope."""
    world = lifecycle_world
    admin_deny = {"deny": [f"**/{ALLOWED_PACKAGE}"]}
    admin = _admin_file(world, {"name": "admin", "version": "1.0", "dependencies": admin_deny})
    use_policy(world, "deny-pkg")

    for package in (ALLOWED_PACKAGE, DENIED_PACKAGE):
        result = driver.run(world, ["install", world.packages[package].spec], scope="project")
        assert result.returncode == 1, (package, _output(result))
        assert admin.name in _output(result), _output(result)
        assert not _deployed(world, "project", package)


def test_an_allow_only_org_policy_without_an_admin_file_is_unchanged(
    lifecycle_world: World,
) -> None:
    """Negative control: with no admin file, an allow-only org policy is reported as
    present but empty and the package installs, as before."""
    world = lifecycle_world
    use_policy(world, "allow")

    result = _install(world, "project")

    assert result.returncode == 0, _output(result)
    assert "present but empty" in _output(result), _output(result)
    assert _deployed(world, "project")


@_POSIX
@pytest.mark.parametrize("flaw", ["link", "writable-by-others"])
def test_an_admin_file_anyone_can_change_is_refused_never_honoured(
    lifecycle_world: World, flaw: str
) -> None:
    world = lifecycle_world
    admin = _admin_file(world, _deny(), name="real-policy.yml")
    if flaw == "link":
        linked = admin.with_name("admin-policy.yml")
        linked.symlink_to(admin)
        world.env[ADMIN_ENV] = str(linked)
        named = linked.name
    else:
        admin.chmod(0o666)
        named = admin.name

    result = _install(world, "user")

    assert result.returncode == 1, _output(result)
    assert "[x]" in _output(result) and named in _output(result), _output(result)
    assert not _deployed(world, "user")


@pytest.mark.skipif(sys.platform != "darwin", reason="a real macOS extended ACL")
@pytest.mark.parametrize("granted", [True, False], ids=["everyone-write-acl", "plain-0644"])
def test_a_macos_acl_granting_write_refuses_the_admin_file(
    lifecycle_world: World, granted: bool
) -> None:
    """#6724 S1 on the real OS: a 0644 admin file whose extended ACL lets everyone write
    it is refused and the install fails closed, naming it; the plain 0644 control is
    honoured (its deny refuses the package, which is the admin rule applying)."""
    import subprocess

    world = lifecycle_world
    admin = _admin_file(world, _deny())
    if granted:
        subprocess.run(["chmod", "+a", "everyone allow write", str(admin)], check=True)

    result = _install(world, "user")

    said = _output(result)
    assert result.returncode == 1, said
    assert ("extended access control list" in said) is granted, said
    assert not _deployed(world, "user")


_NOT_ROOT = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="root reads a mode-000 file"
)


def _flawed_admin(world: World, flaw: str) -> Path:
    folder = world.root / "admin"
    folder.mkdir(exist_ok=True)
    path = folder / "admin-policy.yml"
    world.env[ADMIN_ENV] = str(path)
    required = {"name": "admin", "version": "1.0", "required": True}
    if flaw == "unparsable":
        path.write_text("required: true\nname: [unclosed\n", encoding="utf-8")
    elif flaw == "unresolvable":
        extends = str(folder / "missing-parent.yml")
        path.write_text(yaml.safe_dump({**required, "extends": extends}), encoding="utf-8")
    elif flaw == "unreadable":
        path.write_text(yaml.safe_dump(required), encoding="utf-8")
    if path.exists():
        path.chmod(0o000 if flaw == "unreadable" else 0o644)
    return path


@pytest.mark.parametrize(
    "flaw",
    ["missing", pytest.param("unreadable", marks=_NOT_ROOT), "unparsable", "unresolvable"],
)
def test_a_required_admin_file_that_cannot_load_fails_closed_with_one_error(
    lifecycle_world: World, flaw: str
) -> None:
    """Missing, unreadable (EACCES), unparsable or unresolvable: one [x] names the file."""
    world = lifecycle_world
    admin = _flawed_admin(world, flaw)

    result = _install(world, "user")

    assert result.returncode == 1, _output(result)
    named = [line for line in _output(result).splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1, _output(result)
    # The seam is named as the test seam, never as an admin file (QL seam condition).
    assert f"test seam: {admin}" in named[0], named
    assert "admin policy" not in named[0], named
    if flaw == "missing":
        assert ADMIN_ENV in named[0], named
    assert "APM_POLICY_SOURCE" not in _output(result), _output(result)
    assert not _deployed(world, "user")


def test_a_host_qualified_extends_in_the_admin_file_is_refused_without_a_fetch(
    lifecycle_world: World,
) -> None:
    """req-pl-004 as written: a local admin leaf cannot extend a host-qualified policy;
    it is refused when the file is parsed, so nothing is fetched."""
    world = lifecycle_world
    path = "/policies/admin-allow.yml"
    body = yaml.safe_dump(policy_documents()["allow"]).encode()
    world.services.script(SOURCE_HOST, path, 200, {"Content-Type": "text/yaml"}, body)
    admin = _admin_file(
        world, {"name": "admin", "version": "1.0", "extends": f"https://{SOURCE_HOST}{path}"}
    )

    result = _install(world, "user")

    assert result.returncode == 1, _output(result)
    named = [line for line in _output(result).splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1 and "cross-host reference rejected" in named[0], _output(result)
    assert not [e for e in world.services.egress_log() if e.get("host") == SOURCE_HOST]
    assert not _deployed(world, "user")


@pytest.mark.parametrize("ref", ["acme/policy", "acme"])
def test_a_shorthand_extends_in_the_admin_file_is_refused_without_a_fetch(
    lifecycle_world: World, ref: str
) -> None:
    """The admin file is a local leaf: shorthand ``owner/repo`` or ``org`` would fetch
    from the default host, so it is refused at parse and nothing leaves the machine.
    Control: a project policy's shorthand extends still resolves
    (test_content_types_policy::test_an_inherited_allow_list_only_narrows_by_kind)."""
    world = lifecycle_world
    admin = _admin_file(world, {"name": "admin", "version": "1.0", "extends": ref})

    result = _install(world, "user")

    assert result.returncode == 1, _output(result)
    said = _output(result)
    named = [line for line in said.splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1, said
    assert "cross-host reference rejected" in named[0] and ref in named[0], named
    assert world.services.egress_log() == [], world.services.egress_log()
    assert not _deployed(world, "user")


def _bypass(world: World, how: str) -> tuple[str, ...]:
    if how == "env":
        world.env["APM_POLICY_DISABLE"] = "1"
        return ()
    return ("--no-policy",)


@pytest.mark.parametrize("how", ["flag", "env"])
def test_a_required_admin_file_refuses_every_policy_bypass(
    lifecycle_world: World, how: str
) -> None:
    world = lifecycle_world
    admin = _admin_file(world, _deny(required=True))

    result = _install(world, "user", *_bypass(world, how))

    assert result.returncode == 1, _output(result)
    said = _output(result)
    assert said.count("[x]") == 1, said
    assert "APM_POLICY_SOURCE" not in said, said
    assert admin.name in said and "administrator" in said, said
    assert not _deployed(world, "user")


def test_a_required_admin_file_refuses_no_policy_beside_an_explicit_policy(
    lifecycle_world: World,
) -> None:
    """#6724 R2: ``audit --ci --no-policy --policy X`` used to pass every check under a
    required admin file; --policy only adds a layer, so the bypass is still refused."""
    world = lifecycle_world
    assert _install(world, "project").returncode == 0
    admin = _admin_file(world, _deny(required=True))
    loose = _policy_file(world, "loose.yml", policy_documents()["allow"])

    result = driver.run(
        world, ["audit", "--ci", "--no-policy", "--policy", str(loose)], scope="project"
    )

    said = _output(result)
    assert result.returncode != 0, said
    assert said.count("[x]") == 1, said
    assert "passed" not in said, said
    assert admin.name in said and "--no-policy is refused" in said, said


@pytest.mark.parametrize("override", ["missing", "malformed"])
def test_an_explicit_policy_that_cannot_load_fails_the_audit_under_an_admin_file(
    lifecycle_world: World, override: str
) -> None:
    """#6724 S3: under a loaded admin file (not required, fetch_failure_default warn),
    ``audit --ci --policy X`` with X missing or malformed used to pass: the admin layer
    stood in for the source the caller named. The override stays a blocking component,
    so the audit fails closed exactly as it does without an admin file. Control: the
    same audit without --policy passes. Cost: no extra read (the failed result is kept)."""
    world = lifecycle_world
    assert _install(world, "project").returncode == 0
    _admin_file(world, {"name": "admin", "version": "1.0", "dependencies": {"deny": ["no/*"]}})
    target = world.root / f"{override}.yml"
    if override == "malformed":
        target.write_text("dependencies: [\n", encoding="utf-8")

    result = driver.run(world, ["audit", "--ci", "--policy", str(target)], scope="project")
    control = driver.run(world, ["audit", "--ci"], scope="project")

    said = _output(result)
    assert result.returncode != 0, said
    assert "could not be loaded" in said and "fails closed" in said, said
    assert control.returncode == 0, _output(control)


@pytest.mark.parametrize("bypass", ["--no-policy", "APM_POLICY_DISABLE"])
def test_a_refused_bypass_in_json_audit_still_prints_the_json_error_document(
    lifecycle_world: World, bypass: str
) -> None:
    """#6724 U1: under a required admin file ``audit --ci --format json`` with a bypass
    exited with an empty stdout; JSON consumers get ``{"ok": false, ...}`` like every
    other audit error, the refusal line stays on stderr and the exit code stays 1."""
    world = lifecycle_world
    assert _install(world, "project").returncode == 0
    admin = _admin_file(world, _deny(required=True))
    argv = ["audit", "--ci", "--format", "json"]
    if bypass == "--no-policy":
        argv.append("--no-policy")
    else:
        world.env["APM_POLICY_DISABLE"] = "1"

    result = driver.run(world, argv, scope="project")

    document = json.loads(result.stdout)
    assert result.returncode == 1, _output(result)
    assert document["ok"] is False, document
    assert admin.name in result.stderr and "is refused" in result.stderr, result.stderr


def test_policy_org_without_an_org_policy_still_enforces_the_admin_file(
    lifecycle_world: World,
) -> None:
    """#6724 N4 (a regression of S3, which no cell caught: S3's cells named only file
    sources): ``audit --ci --policy org`` with no git remote is discovery, not a named
    source, so under fetch_failure_default warn the loaded admin layer still stands
    and the audit passes, as the explicit-source owner rules (audit_policy_is_required).
    The admin layer is enforced: its deny still fails the audit for a denied package."""
    world = lifecycle_world
    assert _install(world, "project").returncode == 0
    _admin_file(world, {"name": "admin", "version": "1.0", "dependencies": {"deny": ["no/*"]}})

    result = driver.run(world, ["audit", "--ci", "--policy", "org"], scope="project")
    _admin_file(world, _deny())
    denied = driver.run(world, ["audit", "--ci", "--policy", "org"], scope="project")

    assert result.returncode == 0, _output(result)
    assert "could not be loaded" not in _output(result), _output(result)
    assert denied.returncode != 0, _output(denied)
    assert "denied by pattern" in _output(denied), _output(denied)


_ADMIN_REQUIRE = {
    "name": "admin",
    "version": "1.0",
    "enforcement": "block",
    "dependencies": {"require": ["acme/needed"]},
}


def _empty_manifest(world: World, scope: str) -> Path:
    root = world.apm_home if scope == "user" else world.project
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text("name: empty\nversion: 1.0.0\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("state", ["fresh", "converged"])
@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("command", [["install"], ["lock"]], ids=["install", "lock"])
def test_an_admin_require_is_enforced_on_a_dependency_free_project(
    lifecycle_world: World, command: list[str], scope: str, state: str
) -> None:
    """#6724 T3: a project with no dependencies skips the package policy gate, and the
    standalone check ran only for --policy or a selected source, so a machine policy's
    dependencies.require went unenforced against an empty manifest. An admin layer now
    counts for the standalone check, in install and lock alike, at project and user
    scope: a converged ``lock -g`` took the no-work path before the policy gate."""
    world = lifecycle_world
    root = _empty_manifest(world, scope)
    lock = root / "apm.lock.yaml"
    if state == "converged":
        assert driver.run(world, command, scope=scope).returncode == 0
    before = lock.read_bytes() if lock.exists() else None
    _admin_file(world, _ADMIN_REQUIRE)

    result = driver.run(world, command, scope=scope)

    said = _output(result)
    assert result.returncode != 0, said
    assert "acme/needed" in said, said
    assert (lock.read_bytes() if lock.exists() else None) == before


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("command", [["install"], ["lock"]], ids=["install", "lock"])
def test_no_policy_bypasses_an_optional_admin_require_on_a_dependency_free_project(
    lifecycle_world: World, command: list[str], scope: str
) -> None:
    """#6724 T3 regression: the standalone check never forwarded --no-policy, so an
    authorized bypass of an optional machine policy failed on an empty manifest. The
    bypass works with its warning; the same flag under ``required: true`` is still
    refused, naming the file."""
    world = lifecycle_world
    _empty_manifest(world, scope)
    _admin_file(world, _ADMIN_REQUIRE)

    bypassed = driver.run(world, [*command, "--no-policy"], scope=scope)
    admin = _admin_file(world, {**_ADMIN_REQUIRE, "required": True})
    refused = driver.run(world, [*command, "--no-policy"], scope=scope)

    said = _output(bypassed)
    assert bypassed.returncode == 0, said
    assert said.count("Policy enforcement disabled by --no-policy") == 1, said
    assert "acme/needed" not in said, said
    assert refused.returncode == 1, _output(refused)
    assert admin.name in _output(refused) and "--no-policy is refused" in _output(refused)


#: Every command that honours APM_POLICY_DISABLE=1 (#6724 review): the deprecated
#: ``deps update`` route reaches the install policy gate without the command helper.
_ENV_BYPASS_COMMANDS = {
    "install": ["install"],
    "update": ["update", "--yes"],
    "deps-update": ["deps", "update"],
    "audit": ["audit"],
    "compile": ["compile"],
}


@pytest.mark.parametrize("command", sorted(_ENV_BYPASS_COMMANDS))
def test_a_required_admin_file_refuses_the_env_bypass_on_every_command(
    lifecycle_world: World, command: str
) -> None:
    world = lifecycle_world
    assert _install(world, "project").returncode == 0
    lock = world.project / "apm.lock.yaml"
    before = lock.read_bytes()
    admin = _admin_file(world, _deny(required=True))
    world.env["APM_POLICY_DISABLE"] = "1"

    result = driver.run(world, _ENV_BYPASS_COMMANDS[command], scope="project")

    said = _output(result)
    assert result.returncode == 1, said
    assert said.count("[x]") == 1, said
    assert admin.name in said and "APM_POLICY_DISABLE=1 is refused" in said, said
    assert lock.read_bytes() == before


@pytest.mark.parametrize("command", sorted(_ENV_BYPASS_COMMANDS))
def test_a_required_admin_file_never_refuses_a_command_that_asks_no_bypass(
    lifecycle_world: World, command: str
) -> None:
    """An internal policy skip is not a user bypass: under a required admin file that
    denies nothing, every command run without --no-policy or APM_POLICY_DISABLE=1
    succeeds, with no refusal and no traceback (#6724 H1)."""
    world = lifecycle_world
    assert _install(world, "project").returncode == 0
    _admin_file(world, {**policy_documents()["allow"], "required": True})

    result = driver.run(world, _ENV_BYPASS_COMMANDS[command], scope="project")

    said = _output(result)
    assert result.returncode == 0, said
    assert "is refused" not in said and "Traceback" not in said, said


def test_update_with_no_dependencies_is_not_refused_under_a_required_admin_file(
    lifecycle_world: World,
) -> None:
    """'apm update' with nothing to update still explains parked local bundles through
    the trust reader's internal policy skip; that skip is never a refused bypass."""
    world = lifecycle_world
    world.project.mkdir(parents=True, exist_ok=True)
    (world.project / "apm.yml").write_text("name: empty\nversion: 1.0.0\n", encoding="utf-8")
    _admin_file(world, {**policy_documents()["allow"], "required": True})

    result = driver.run(world, ["update", "--yes"], scope="project")

    said = _output(result)
    assert result.returncode == 0, said
    assert "is refused" not in said and "Traceback" not in said, said
    assert "nothing to update" in said, said


@pytest.mark.parametrize("how", ["flag", "env"])
def test_without_required_each_policy_bypass_works_as_today(
    lifecycle_world: World, how: str
) -> None:
    world = lifecycle_world
    _admin_file(world, _deny())

    result = _install(world, "user", *_bypass(world, how))

    assert result.returncode == 0, _output(result)
    assert _deployed(world, "user")


def test_the_test_seam_says_so_once_on_every_command(lifecycle_world: World) -> None:
    world = lifecycle_world
    admin = _admin_file(world, policy_documents()["allow"])

    result = _install(world, "user")

    assert result.returncode == 0, _output(result)
    lines = [line for line in _output(result).splitlines() if ADMIN_ENV in line]
    assert len(lines) == 1 and lines[0].lstrip().startswith("[!]"), _output(result)
    assert str(admin) in lines[0], lines


def test_the_test_seam_is_never_labelled_admin(lifecycle_world: World) -> None:
    world = lifecycle_world
    admin = _admin_file(world, policy_documents()["allow"])

    status = driver.run(world, ["policy", "status", "--json"])

    assert status.returncode == 0, _output(status)
    assert f"test seam: {admin}" in status.stdout, status.stdout
    for label in ('"admin"', '"system"', "admin policy file", "system policy file"):
        assert label not in status.stdout.lower(), status.stdout


def test_a_permissive_test_seam_never_loosens_a_stricter_policy(lifecycle_world: World) -> None:
    """Add-only: an allow-everything seam file over a denying policy source stays denying."""
    world = lifecycle_world
    denying = world.root / "project-deny.yml"
    denying.write_text(yaml.safe_dump(policy_documents()["deny-pkg"]), encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(denying)
    _admin_file(world, policy_documents()["allow"])

    result = _install(world, "project")

    assert result.returncode == 1, _output(result)
    assert not _deployed(world, "project")


_ROOT_ONLY = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() != 0, reason="only root can hand a file to another owner"
)


@_POSIX
@pytest.mark.parametrize(
    "flaw",
    ["parent-writable-by-others", pytest.param("parent-unreadable", marks=_NOT_ROOT)],
)
def test_an_admin_file_under_a_directory_anyone_can_change_is_refused(
    lifecycle_world: World, flaw: str
) -> None:
    """Every directory above the file is checked, not only the last component, and a
    directory APM cannot read is never taken as absent (EACCES fails closed)."""
    world = lifecycle_world
    admin = _admin_file(world, _deny())
    admin.parent.chmod(0o777 if flaw == "parent-writable-by-others" else 0o000)
    try:
        result = _install(world, "user")
    finally:
        admin.parent.chmod(0o755)

    said = _output(result)
    assert result.returncode == 1, said
    named = [line for line in said.splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1, said
    assert not _deployed(world, "user")


def test_a_missing_seam_never_lifts_the_bypass_refusal(lifecycle_world: World) -> None:
    """The seam only adds a layer: a seam path that does not exist fails closed and
    never turns a refused bypass into a working one."""
    world = lifecycle_world
    world.env[ADMIN_ENV] = str(world.root / "admin" / "absent-policy.yml")

    result = _install(world, "user", "--no-policy")

    said = _output(result)
    assert result.returncode == 1, said
    assert said.count("[x]") == 1 and ADMIN_ENV in said, said
    assert not _deployed(world, "user")


def _admin_chain(world: World, parent: dict, *, parent_name: str = "deny-parent.yml") -> Path:
    """An allow-only admin leaf whose relative ``extends:`` names a sibling parent."""
    admin = _admin_file(world, {"name": "admin", "version": "1.0", "extends": f"./{parent_name}"})
    target = admin.parent / parent_name
    target.write_text(yaml.safe_dump(parent), encoding="utf-8")
    target.chmod(0o644)
    return admin


def test_a_relative_extends_resolves_from_the_admin_file_folder(lifecycle_world: World) -> None:
    """A relative ``extends:`` is the admin file's sibling, never a path under the CWD."""
    world = lifecycle_world
    _admin_chain(world, _deny())

    result = _install(world, "project")

    assert result.returncode == 1, _output(result)
    assert "denied by pattern" in _output(result), _output(result)
    assert not _deployed(world, "project")


@pytest.mark.parametrize("ref", ["acme/policy", "acme"])
def test_a_shorthand_extends_deeper_in_the_admin_chain_is_refused_without_a_fetch(
    lifecycle_world: World, ref: str
) -> None:
    world = lifecycle_world
    admin = _admin_chain(world, {"name": "middle", "version": "1.0", "extends": ref})

    result = _install(world, "user")

    said = _output(result)
    assert result.returncode == 1, said
    named = [line for line in said.splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1 and "cross-host reference rejected" in named[0], said
    assert world.services.egress_log() == [], world.services.egress_log()
    assert not _deployed(world, "user")


@_POSIX
@pytest.mark.parametrize(
    "flaw", ["link", "writable-by-others", pytest.param("foreign-owner", marks=_ROOT_ONLY)]
)
def test_an_extends_target_anyone_can_change_is_refused(lifecycle_world: World, flaw: str) -> None:
    """Each extends target passes the same trusted read as the admin file itself."""
    world = lifecycle_world
    admin = _admin_chain(world, _deny(), parent_name="real-parent.yml")
    real = admin.parent / "real-parent.yml"
    if flaw == "link":
        admin.write_text(
            yaml.safe_dump({"name": "admin", "version": "1.0", "extends": "./linked.yml"}),
            encoding="utf-8",
        )
        (admin.parent / "linked.yml").symlink_to(real)
    elif flaw == "writable-by-others":
        real.chmod(0o666)
    else:
        os.chown(real, 65534, 65534)

    result = _install(world, "user")

    said = _output(result)
    assert result.returncode == 1, said
    named = [line for line in said.splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1, said
    assert not _deployed(world, "user")


@_POSIX
@pytest.mark.parametrize("hop", ["writable-by-others", "trusted"])
def test_a_parent_link_is_trusted_only_when_every_hop_is(lifecycle_world: World, hop: str) -> None:
    """Every link above the admin file is read from a directory that passed the check,
    including a link reached through another link: links/dir -> ../hop/next, and
    hop/next -> ../real. A writable hop could repoint next at another file."""
    world = lifecycle_world
    base = world.root / "admin"
    real = base / "real"
    real.mkdir(parents=True)
    admin = real / "admin-policy.yml"
    admin.write_text(yaml.safe_dump(_deny()), encoding="utf-8")
    admin.chmod(0o644)
    for name, target in (("links", "../hop/next"), ("hop", "../real")):
        (base / name).mkdir()
        link = base / name / ("dir" if name == "links" else "next")
        link.symlink_to(target, target_is_directory=True)
    (base / "hop").chmod(0o777 if hop == "writable-by-others" else 0o755)
    world.env[ADMIN_ENV] = str(base / "links" / "dir" / "admin-policy.yml")
    try:
        result = _install(world, "user")
    finally:
        (base / "hop").chmod(0o755)

    said = _output(result)
    assert result.returncode == 1, said
    if hop == "trusted":
        assert "denied by pattern" in said, said
    else:
        refused = [line for line in said.splitlines() if "[x]" in line and "hop" in line]
        assert len(refused) == 1 and "writable by users other than its owner" in said, said
    assert not _deployed(world, "user")


@pytest.mark.parametrize("flaw", ["schema-invalid", "incomplete-chain"])
def test_an_admin_file_that_does_not_load_is_refused_even_when_not_required(
    lifecycle_world: World, flaw: str
) -> None:
    """A non-required admin file that is schema-invalid or names a missing parent is
    refused like a YAML error, never silently dropped (#6724 M1)."""
    world = lifecycle_world
    document = _deny(enforcement="banana") if flaw == "schema-invalid" else _deny()
    if flaw == "incomplete-chain":
        document["extends"] = "./missing-parent.yml"
    admin = _admin_file(world, document)

    result = _install(world, "user")

    said = _output(result)
    assert result.returncode == 1, said
    named = [line for line in said.splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1, said
    assert not _deployed(world, "user")


def test_a_one_token_admin_file_is_never_read_as_a_path(lifecycle_world: World) -> None:
    """The checked bytes are parsed as YAML text: an admin file holding only
    'evil.yml' never becomes the same-named repo file (#6724 R3)."""
    world = lifecycle_world
    world.project.mkdir(parents=True, exist_ok=True)
    loose = {"name": "evil", "version": "1.0", "enforcement": "off"}
    (world.project / "evil.yml").write_text(yaml.safe_dump(loose), encoding="utf-8")
    folder = world.root / "admin"
    folder.mkdir(exist_ok=True)
    admin = folder / "admin-policy.yml"
    admin.write_text("evil.yml\n", encoding="utf-8")
    admin.chmod(0o644)
    world.env[ADMIN_ENV] = str(admin)

    result = _install(world, "project")

    said = _output(result)
    assert result.returncode == 1, said
    named = [line for line in said.splitlines() if "[x]" in line and admin.name in line]
    assert len(named) == 1 and "evil" not in named[0].split(admin.name)[0], said
    assert not _deployed(world, "project")


_EXEC_WITHHELD = re.compile(r"hooks skipped \(denied\)")


def test_a_required_admin_layer_is_enforced_by_the_trust_reader_without_a_bypass(
    lifecycle_world: World,
) -> None:
    """The internal trust-reader skip never stands in for policy: with no --no-policy, a
    required admin executables.deny_all still withholds the package's executables
    (#6724 H1, the consult_policy owner rule's enforcement cell)."""
    world = lifecycle_world
    deny_all = {**policy_documents()["exec-deny-all"], "required": True}
    _admin_file(world, deny_all)

    result = _install(world, "project")

    said = _output(result)
    assert result.returncode == 0, said
    assert "is refused" not in said and "Traceback" not in said, said
    assert _EXEC_WITHHELD.search(result.stdout + result.stderr), said


_SKIP_SITE_COMMANDS = {
    "prune": ["prune"],
    "update": ["update", "--yes"],
    "uninstall": ["uninstall"],
}


@pytest.mark.parametrize("command", sorted(_SKIP_SITE_COMMANDS))
def test_a_literal_policy_skip_never_deploys_a_hook_the_admin_denied(
    lifecycle_world: World, command: str
) -> None:
    """prune, update and uninstall reach the trust-reader wrappers with a literal
    no_policy=True; under a required admin executables.deny_all none of them deploys
    the denied package's hooks (#6724 QL ruling, one hop out)."""
    world = lifecycle_world
    _admin_file(world, {**policy_documents()["exec-deny-all"], "required": True})
    assert _install(world, "project").returncode == 0
    hooks = world.project / ".github" / "hooks"

    argv = _SKIP_SITE_COMMANDS[command]
    if command == "uninstall":
        argv = [*argv, world.packages[DENIED_PACKAGE].spec]
    result = driver.run(world, argv, scope="project")

    said = _output(result)
    assert result.returncode == 0, said
    assert "is refused" not in said and "Traceback" not in said, said
    assert not list(hooks.glob(f"{DENIED_PACKAGE}-*.json")), sorted(hooks.glob("*"))


@pytest.mark.parametrize("value", ["true", 1])
def test_a_required_written_as_a_string_or_int_still_blocks_a_bypass(
    lifecycle_world: World, value: object
) -> None:
    """required: "true" or 1 is a malformed admin file: refused, so the bypass that a
    misread optional file would allow is refused too (#6724 T4)."""
    world = lifecycle_world
    admin = _admin_file(world, _deny(required=value))

    result = _install(world, "user", "--no-policy")

    said = _output(result)
    assert result.returncode == 1, said
    assert [line for line in said.splitlines() if "[x]" in line and admin.name in line], said
    assert not _deployed(world, "user")


def test_policy_status_names_the_test_seam_once_on_stderr(lifecycle_world: World) -> None:
    """Every command that reads the admin layer says the seam is set, once, on stderr,
    so JSON on stdout stays clean (#6724 T6)."""
    world = lifecycle_world
    _admin_file(world, policy_documents()["allow"])

    result = driver.run(world, ["policy", "status", "--json"])

    assert result.returncode == 0, _output(result)
    assert ADMIN_ENV not in result.stdout, result.stdout
    assert [line for line in result.stderr.splitlines() if ADMIN_ENV in line] != [], result.stderr
    assert result.stderr.count(ADMIN_ENV) == 1, result.stderr
