"""``audit --ci --policy org`` that replaces APM_POLICY_SOURCE and resolves nothing fails closed.

PROMISE: P-OWN-trust-policy-outcome -- a policy the operator selected with
``APM_POLICY_SOURCE`` is never silently dropped: when ``audit --ci --policy
org`` replaces it and resolves no org policy, the audit fails closed with a
named reason; plain ``--policy org`` keeps ``policy.fetch_failure_default``
routing, and a resolvable org policy is enforced
(source: docs/src/content/docs/reference/environment-variables.md).

CELL. OP=audit --ci SRC=--policy org x ENV in {selected file, unset} x
REMOTE in {none, org with policy}. The owner is
``policy/explicit_source.py`` ``audit_policy_is_required``.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import policy_org

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-INV-I7", "P-INV-I8"),
]

_SELECTED = {"name": "selected-block", "version": "1.0", "enforcement": "block"}
_AUDIT = ["audit", "--ci", "--policy", "org"]


def _select_file(world: World) -> str:
    policy = world.root / "selected-policy.yml"
    policy.write_text(yaml.safe_dump(_SELECTED), encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    return str(policy)


def _set_fetch_failure_default(world: World, value: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["policy"] = {**(data.get("policy") or {}), "fetch_failure_default": value}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("fetch_failure_default", [None, "warn", "block"])
def test_org_replacing_a_selection_without_a_remote_fails_closed(
    lifecycle_world: World, fetch_failure_default: str | None
) -> None:
    world = lifecycle_world
    if fetch_failure_default is not None:
        _set_fetch_failure_default(world, fetch_failure_default)
    _select_file(world)

    result = driver.run(world, _AUDIT)

    assert result.returncode == 1, _text(result)
    errors = [line for line in result.stderr.splitlines() if line.startswith("[x]")]
    assert len(errors) == 1, result.stderr
    assert "--policy org replaced APM_POLICY_SOURCE" in errors[0], errors
    assert "selected-policy.yml" in errors[0], errors
    assert "resolved no org policy" in errors[0], errors
    assert "Could not determine org from git remote" in errors[0], errors
    assert "check(s) passed" not in _text(result), _text(result)


def test_org_replacing_a_selection_fails_closed_in_json(lifecycle_world: World) -> None:
    world = lifecycle_world
    _select_file(world)

    result = driver.run(world, [*_AUDIT, "-f", "json"])

    assert result.returncode == 1, _text(result)
    assert "resolved no org policy" in result.stderr, result.stderr
    # The refusal precedes the report, as for any unloadable --policy: never a passing one.
    assert '"passed": true' not in result.stdout, result.stdout


def test_plain_policy_org_without_a_selection_keeps_its_routing(lifecycle_world: World) -> None:
    """Control: with no APM_POLICY_SOURCE, ``--policy org`` and no remote pass as before."""
    world = lifecycle_world
    world.env.pop("APM_POLICY_SOURCE", None)

    result = driver.run(world, _AUDIT)

    assert result.returncode == 0, _text(result)
    assert "resolved no org policy" not in _text(result), _text(result)


def test_org_replacing_a_selection_enforces_a_resolvable_org_policy(
    lifecycle_world: World,
) -> None:
    """Control: with a remote and an org policy, ``--policy org`` enforces that policy."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    _select_file(world)

    result = driver.run(world, [*_AUDIT, "-f", "json"])

    assert "resolved no org policy" not in _text(result), _text(result)
    assert "selected-block" not in result.stdout, result.stdout
    report = json.loads(result.stdout)
    enforcement = report["policy"]
    assert enforcement["enforced"] is True, report
    assert policy_org("deny-pkg") in (enforcement["source"] or ""), report


def test_an_addition_never_stands_in_for_the_unresolved_org_base(lifecycle_world: World) -> None:
    """``--policy-add`` on top of an unresolved ``--policy org`` still fails closed."""
    world = lifecycle_world
    _select_file(world)
    allow = world.project / "allow.yml"
    allow.write_text(yaml.safe_dump({"name": "added", "version": "1.0"}), encoding="utf-8")

    result = driver.run(world, [*_AUDIT, "--policy-add", "./allow.yml"])

    assert result.returncode == 1, _text(result)
    errors = [line for line in result.stderr.splitlines() if line.startswith("[x]")]
    assert len(errors) == 1, result.stderr
    assert "resolved no org policy" in errors[0], errors
    assert "check(s) passed" not in _text(result), _text(result)


def test_a_user_scope_audit_ignores_the_selection(lifecycle_world: World) -> None:
    """User scope ignores APM_POLICY_SOURCE: ``--policy org`` there keeps its routing."""
    world = lifecycle_world
    world.env.pop("APM_POLICY_SOURCE", None)
    package = world.packages["p-skill"].spec
    installed = driver.run(world, ["install", package], scope="user")
    assert installed.returncode == 0, _text(installed)
    assert (world.apm_home / "apm.yml").is_file()
    _select_file(world)

    result = driver.run(replace(world, project=world.apm_home), _AUDIT)

    assert result.returncode == 0, _text(result)
    assert "resolved no org policy" not in _text(result), _text(result)
