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


def test_a_required_admin_file_whose_policy_cannot_load_fails_closed(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    path = "/policies/gone.yml"
    world.services.script(SOURCE_HOST, path, 503, {"Content-Type": "text/yaml"}, b"down")
    admin = _admin_file(
        world,
        {
            "name": "admin",
            "version": "1.0",
            "required": True,
            "extends": f"https://{SOURCE_HOST}{path}",
        },
    )

    result = _install(world, "user")

    assert result.returncode == 1, _output(result)
    assert _output(result).count("[x]") >= 1 and admin.name in _output(result), _output(result)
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
