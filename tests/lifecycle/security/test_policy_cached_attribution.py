"""A cached policy chain names the policy that set a rule, as a fresh run does (#7210).

PROMISE: P-LAW-outcome.policy_refusal_parity -- when a parent policy's
unmanaged-files rule flags a file a child policy excludes, ``apm audit --ci``
names that parent's file in its next-action line. A second run that reads the
parent chain from the policy cache prints the same line (source: the #7210
scope record; #7091 for the named line).

CELL. OP=audit --ci x selected chain {ent.yml <- org.yml (URL, cached on the
second run)} + an added repo policy that excludes org's directory x cache
{cold, warm}. ent.yml denies docs/; org.yml extends it and warns on secrets/
(ent's deny wins); repo.yml excludes secrets/**. The secrets/ finding is ent's.
"""

from __future__ import annotations

import json

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.security.test_policy_source_selection import _serve
from tests.lifecycle.world import World
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-outcome.policy_refusal_parity"),
]

_NEXT = "Next: "
_CLOSED_PROXY = "http://127.0.0.1:9"


def _policy(name: str, unmanaged: dict, extends: str | None = None, **fields: str) -> bytes:
    document: dict = {"name": name, "version": "1.0", "unmanaged_files": unmanaged, **fields}
    if extends is not None:
        document["extends"] = extends
    return yaml.safe_dump(document).encode()


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _next_action(result: CommandResult) -> str:
    lines = [line.strip() for line in _output(result).splitlines() if _NEXT in line]
    assert len(lines) == 1, _output(result)
    return lines[0]


def _chain_world(world: World) -> list[str]:
    """ent.yml <- org.yml served by URL, a repo policy excluding org's directory, and
    a file only org's directory (with ent's deny) flags; returns the audit argv."""
    ent = _serve(world, "ent.yml", _policy("ent", {"action": "deny", "directories": ["docs"]}))
    org = _serve(
        world,
        "org.yml",
        _policy("org", {"action": "warn", "directories": ["secrets"]}, extends=ent),
    )
    repo = world.project / "repo-policy.yml"
    repo.write_bytes(_policy("repo", {"exclude": ["secrets/**"]}))
    (world.project / "secrets").mkdir()
    (world.project / "secrets" / "key.txt").write_text("x\n", encoding="ascii")
    return ["audit", "--ci", "--policy", org, "--policy-add", str(repo)]


def _offline(world: World) -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        world.env[name] = _CLOSED_PROXY
    world.env["NO_PROXY"] = world.env["no_proxy"] = ""


def test_a_cached_chain_names_the_parent_policy_as_a_fresh_run_does(
    lifecycle_world: World,
) -> None:
    """Red on main: the warm run, reading org.yml's chain from cache, drops the
    "(...ent.yml)" naming the fresh run prints. Verdict and exit code are equal."""
    world = lifecycle_world
    argv = _chain_world(world)

    fresh = driver.run(world, argv)
    cached = driver.run(world, argv)
    _offline(world)
    offline = driver.run(world, argv)

    # The composed chain's enforcement is warn: both runs report and exit 0, as on main.
    assert fresh.returncode == cached.returncode == 0, (_output(fresh), _output(cached))
    assert "secrets/key.txt" in _output(fresh), _output(fresh)
    assert "secrets/key.txt" in _output(cached), _output(cached)
    remedy = _next_action(fresh)
    assert "ent.yml" in remedy, remedy
    assert _next_action(cached) == remedy, (remedy, _output(cached))
    assert offline.returncode == 0, _output(offline)
    assert _next_action(offline) == remedy, (remedy, _output(offline))


def test_a_cache_entry_from_an_earlier_release_names_no_wrong_policy(
    lifecycle_world: World,
) -> None:
    """An entry an earlier release wrote (no recorded origin for the merged rule) reads
    cleanly: the same verdict and exit code, the generic line, never a guessed file."""
    world = lifecycle_world
    argv = _chain_world(world)
    fresh = driver.run(world, argv)
    assert fresh.returncode == 0, _output(fresh)
    stripped = 0
    for meta in world.root.rglob("*.meta.json"):
        data = json.loads(meta.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.pop("unmanaged_origin", None) is not None:
            meta.write_text(json.dumps(data), encoding="utf-8")
            stripped += 1
    assert stripped >= 1, "no cache entry recorded the rule's origin"

    earlier = driver.run(world, argv)

    output = _output(earlier)
    assert earlier.returncode == 0, output
    assert "secrets/key.txt" in output, output
    remedy = _next_action(earlier)
    assert "of the parent policy that checks it to suppress it" in remedy, remedy
    assert "org.yml" not in remedy, remedy


def test_the_record_chain_names_the_parent_and_its_remedy_works(lifecycle_world: World) -> None:
    """The #7210 record's chain: org.yml denies secrets/, child.yml extends it and
    excludes secrets/**. Fresh and cached runs exit 1 and print the same Next line
    naming org.yml; doing what it says (the glob in org.yml's exclude) clears it."""
    world = lifecycle_world
    org = world.project / "org.yml"
    org_rule = {"action": "deny", "directories": ["secrets"]}
    org.write_bytes(_policy("org", org_rule, enforcement="block"))
    child = world.project / "child.yml"
    child.write_bytes(_policy("child", {"exclude": ["secrets/**"]}, extends=str(org)))
    (world.project / "secrets").mkdir()
    (world.project / "secrets" / "key.txt").write_text("x\n", encoding="ascii")
    argv = ["audit", "--ci", "--policy", str(child)]

    fresh = driver.run(world, argv)
    cached = driver.run(world, argv)

    assert fresh.returncode == cached.returncode == 1, (_output(fresh), _output(cached))
    remedy = _next_action(fresh)
    assert "of the parent policy that checks it (file:" in remedy, remedy
    assert "org.yml" in remedy, remedy
    assert _next_action(cached) == remedy, (remedy, _output(cached))

    # The remedy: add a glob to unmanaged_files.exclude of the policy it names.
    org.write_bytes(_policy("org", {**org_rule, "exclude": ["secrets/**"]}, enforcement="block"))
    suppressed = driver.run(world, argv)

    assert suppressed.returncode == 0, _output(suppressed)
    assert "secrets/key.txt" not in _output(suppressed), _output(suppressed)
