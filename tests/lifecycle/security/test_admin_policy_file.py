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

import os
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, routes
from tests.lifecycle.world.services import DENIED_PACKAGE, policy_documents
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


def _deployed(world: World, scope: str) -> bool:
    root = world.apm_home if scope == "user" else world.project
    lock = root / "apm.lock.yaml"
    return lock.is_file() and DENIED_PACKAGE in lock.read_text(encoding="utf-8")


@pytest.mark.parametrize("scope", ["user", "project"])
def test_an_admin_file_that_denies_the_package_refuses_it(
    lifecycle_world: World, scope: str
) -> None:
    world = lifecycle_world
    admin = _admin_file(world, _deny())

    result = _install(world, scope)

    assert result.returncode == 1, _output(result)
    assert admin.name in _output(result), _output(result)
    assert not _deployed(world, scope)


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
