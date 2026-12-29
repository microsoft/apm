"""Org-policy field promises the generated corpus has no factor for yet (QL gap sweep).

PROMISE: P-INV-I4 -- an org policy restriction never widens what install deploys
(source: docs/src/content/docs/reference/policy-schema.md).
PROMISE: P-INV-I7 -- a refused or restricted install names its cause.
PROMISE: P-LAW-outcome.status_matches_state -- an install that policy refuses never
says apm.yml was updated (source: tests/fixtures/lifecycle_bug_ledger/property_catalog).

Each row authors its own packages and serves its own ``apm-policy.yml`` from a
unique org (``_serve_policy``), so the shared world variants stay untouched.
A promise row is paired with a control row that proves the fixture really
deploys what the promise restricts, so the promise row can never pass
vacuously. A promise row the CLI does not keep yet is a strict xfail citing its issue.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import registry, use_policy, use_registry
from tests.lifecycle.world.services import REGISTRY_SERVER
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I4", "P-INV-I7", "P-LAW-outcome.status_matches_state"),
]

_PRIVATE = "see private tracking"
_SERVER = "t-transitive-srv"
_MCP_CONFIGS = (".mcp.json", ".vscode/mcp.json", ".cursor/mcp.json")


def _serve_policy(world, org: str, document: dict) -> None:
    """Serve *document* as ``<org>/.github/apm-policy.yml`` and point the project at *org*."""
    tree = world.root / f"policy-src-{org}"
    tree.mkdir()
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    world.services.publish(f"{org}/.github", tree, tag=None)
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remotes = subprocess.run(
        (*git, "remote"), env=world.env, capture_output=True, text=True, check=True
    ).stdout.split()
    verb = "set-url" if "origin" in remotes else "add"
    url = f"https://github.com/{org}/consumer.git"
    subprocess.run((*git, "remote", verb, "origin", url), env=world.env, check=True)


def _skill(factory: LocalPackageFactory, package, name: str) -> None:
    factory.add_skill(
        package, name, f"---\nname: {name}\ndescription: {name}.\n---\n\nUse {name}.\n"
    )


# A transitive MCP server reaches a project three ways: the one-run flag admits a
# self-defined one, an approval pins it, or a plain registry server needs neither.
PATHS = ("flag", "approved", "registry")
_CONFIGURED_NAME = {"flag": _SERVER, "approved": _SERVER, "registry": "p-registry"}


def _author(world, path: str) -> tuple[str, Path, str]:
    """t-parent -> t-child; t-child declares the path's MCP server.

    Returns the parent spec, the child root and the server name the policy names.
    """
    factory = LocalPackageFactory(world.root / "g1")
    if path == "registry":
        server, name = REGISTRY_SERVER, REGISTRY_SERVER
    else:
        server = {
            "name": _SERVER,
            "registry": False,
            "transport": "stdio",
            "command": "apm-lifecycle-inert-server",
            "args": ["--stdio"],
        }
        name = _SERVER
    child = factory.create("t-child", version="1.0.0", mcp_dependencies=[server])
    _skill(factory, child, "t-child")
    parent = factory.create("t-parent", version="1.0.0", dependencies=["../t-child"])
    _skill(factory, parent, "t-parent")
    if path != "approved":
        _gate_off(world)
    return str(parent.root), Path(child.root).resolve(), name


def _gate_off(world) -> None:
    """A project with no ``executables`` block: the default executables gate is off."""
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("executables", None)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _install(world, path: str, parent: str, child: Path):
    """Reach the transitive server the path's way; return the deciding install."""
    if path == "flag":
        return driver.run(world, ["install", parent, "--trust-transitive-mcp"])
    if path == "registry":
        return driver.run(world, ["install", parent])
    first = driver.run(world, ["install", parent])
    assert first.returncode == 0, _text(first)
    approve = driver.run(world, ["approve", f"local:{child}"])
    assert approve.returncode == 0, _text(approve)
    return driver.run(world, ["install"])


def _install_under_policy(world, path: str, parent: str, child: Path, **mcp):
    """Serve the trust_transitive policy, then reach the server the path's way.

    An approval needs an install the policy has not yet refused, so the approved
    path pins the server first and meets the policy on the next install.
    """
    if path != "approved":
        _transitive_policy(world, path, **mcp)
        return _install(world, path, parent, child)
    first = driver.run(world, ["install", parent])
    assert first.returncode == 0, _text(first)
    approve = driver.run(world, ["approve", f"local:{child}"])
    assert approve.returncode == 0, _text(approve)
    _transitive_policy(world, path, **mcp)
    return driver.run(world, ["install"])


# An unrelated deny entry keeps the policy non-empty: a policy that only restates
# defaults is reported "present but empty" and is not enforced at all.
_UNRELATED_DENY = "io.github.unrelated/never-requested"


def _transitive_policy(world, path: str, **mcp) -> None:
    _serve_policy(
        world,
        f"policy-g1-{path}",
        {
            "name": "g1",
            "version": "1.0",
            "enforcement": "block",
            "mcp": {"deny": [_UNRELATED_DENY], **mcp},
        },
    )


def _configured(world, name: str) -> bool:
    return any(
        name in (world.project / rel).read_text(encoding="utf-8")
        for rel in _MCP_CONFIGS
        if (world.project / rel).is_file()
    )


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


# -- G1: mcp.trust_transitive (policy-schema.md, mcp section) ----------------------


@pytest.mark.parametrize("path", PATHS)
def test_transitive_mcp_without_org_policy_is_admitted(lifecycle_world, path) -> None:
    """Control: a project with no org policy reaches the server as before."""
    parent, child, _name = _author(lifecycle_world, path)
    result = _install(lifecycle_world, path, parent, child)
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, _CONFIGURED_NAME[path]), _text(result)


@pytest.mark.parametrize("path", PATHS)
def test_transitive_mcp_on_the_allow_list_is_admitted(lifecycle_world, path) -> None:
    """Control: trust_transitive false still admits a server mcp.allow names."""
    parent, child, name = _author(lifecycle_world, path)
    _transitive_policy(lifecycle_world, path, trust_transitive=False, allow=[name])
    result = _install(lifecycle_world, path, parent, child)
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, _CONFIGURED_NAME[path]), _text(result)


@pytest.mark.parametrize("path", PATHS)
def test_trust_transitive_false_refuses_an_unlisted_transitive_server(
    lifecycle_world, path
) -> None:
    """mcp.trust_transitive false: install refuses a transitive server mcp.allow does not name."""
    parent, child, _name = _author(lifecycle_world, path)
    result = _install_under_policy(lifecycle_world, path, parent, child, trust_transitive=False)
    assert result.returncode == 1, _text(result)
    assert "trust_transitive" in _text(result), _text(result)
    assert not _configured(lifecycle_world, _CONFIGURED_NAME[path]), _text(result)


@pytest.mark.parametrize("path", PATHS)
def test_trust_transitive_false_fails_audit_for_an_unlisted_transitive_server(
    lifecycle_world, path
) -> None:
    """A server installed before the policy applied fails ``audit --ci`` once it does."""
    parent, child, name = _author(lifecycle_world, path)
    installed = _install(lifecycle_world, path, parent, child)
    assert installed.returncode == 0, _text(installed)
    _transitive_policy(lifecycle_world, path, trust_transitive=False)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    assert audit.returncode == 1, _text(audit)
    # The policy names the cause: a one-run flag install already fails audit on
    # its own (the consumer trust check), so the server name alone proves nothing.
    assert "trust_transitive" in _text(audit), _text(audit)
    assert name in _text(audit), _text(audit)


@pytest.mark.parametrize("path", PATHS)
def test_a_transitive_server_in_both_allow_and_deny_is_refused_at_install(
    lifecycle_world, path
) -> None:
    """mcp.deny wins over mcp.allow for a transitive server: install refuses before any write."""
    parent, child, name = _author(lifecycle_world, path)
    project = lifecycle_world.project
    before = {
        rel: (project / rel).read_bytes() if (project / rel).exists() else None
        for rel in ("apm.yml", "apm.lock.yaml")
    }
    result = _install_under_policy(
        lifecycle_world, path, parent, child, trust_transitive=False, allow=[name], deny=[name]
    )
    text = _text(result)
    assert result.returncode == 1, text
    assert "mcp-denylist" in text or "denied by pattern" in text, text
    assert not _configured(lifecycle_world, _CONFIGURED_NAME[path]), text
    if path != "approved":
        after = {
            rel: (project / rel).read_bytes() if (project / rel).exists() else None
            for rel in before
        }
        assert after == before, "a refused install changed apm.yml or apm.lock.yaml"


@pytest.mark.parametrize("path", PATHS)
def test_audit_reports_a_transitive_server_in_both_allow_and_deny(lifecycle_world, path) -> None:
    """audit --ci fails a kept transitive server that mcp.deny names, even if mcp.allow lists it.

    A one-run flag install already fails audit on the consumer trust check
    (fail-fast), so that path asserts the failure and the server name.
    """
    parent, child, name = _author(lifecycle_world, path)
    installed = _install(lifecycle_world, path, parent, child)
    assert installed.returncode == 0, _text(installed)
    _transitive_policy(lifecycle_world, path, trust_transitive=False, allow=[name], deny=[name])
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    text = _text(audit)
    assert audit.returncode == 1, text
    assert name in text, text
    if path != "flag":
        assert "mcp-denylist" in text, text


def test_a_direct_dependency_server_is_not_transitive(lifecycle_world) -> None:
    """mcp.trust_transitive judges depth > 1 only: a direct dependency's server installs."""
    factory = LocalPackageFactory(lifecycle_world.root / "g1-direct")
    package = factory.create("t-direct", version="1.0.0", mcp_dependencies=[REGISTRY_SERVER])
    _skill(factory, package, "t-direct")
    _gate_off(lifecycle_world)
    _transitive_policy(lifecycle_world, "direct", trust_transitive=False)
    result = driver.run(lifecycle_world, ["install", str(package.root)])
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, "p-registry"), _text(result)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    assert audit.returncode == 0, _text(audit)


def test_a_root_redeclared_server_is_judged_as_a_direct_one(lifecycle_world) -> None:
    """A root re-declaration is the project's own server: mcp.deny governs it, not 10b."""
    parent, _child, name = _author(lifecycle_world, "registry")
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {}).setdefault("mcp", []).append(name)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _transitive_policy(lifecycle_world, "redeclared", deny=[name])
    result = driver.run(lifecycle_world, ["install", parent])
    assert result.returncode == 1, _text(result)
    assert "mcp-denylist" in _text(result), _text(result)
    assert not _configured(lifecycle_world, _CONFIGURED_NAME["registry"]), _text(result)


def test_a_dry_run_previews_the_trust_transitive_refusal(lifecycle_world) -> None:
    """--dry-run names the refused transitive server and writes nothing (#4455 convention)."""
    parent, _child, name = _author(lifecycle_world, "registry")
    _transitive_policy(lifecycle_world, "dry-run", trust_transitive=False)
    result = driver.run(lifecycle_world, ["install", parent, "--dry-run"])
    assert result.returncode == 0, _text(result)
    assert f"Would be blocked by policy: {name}" in _text(result), _text(result)
    assert not _configured(lifecycle_world, _CONFIGURED_NAME["registry"]), _text(result)


# Policy activation (regent ruling): an explicit ``trust_transitive: false`` counts
# as set; a policy that states nothing keeps no enforcement; any other non-default
# field makes the default ``false`` apply. Shown on the registry path.
_ACTIVATION = {
    "explicit-false-alone": {"trust_transitive": False},
    "default-under-another-field": {"deny": [_UNRELATED_DENY]},
}


def _activation_policy(world, case: str, mcp: dict | None) -> None:
    document = {"name": "g1", "version": "1.0", "enforcement": "block"}
    if mcp is not None:
        document["mcp"] = mcp
    _serve_policy(world, f"policy-g1-activation-{case}", document)


def test_a_policy_that_states_nothing_keeps_transitive_servers_admitted(lifecycle_world) -> None:
    """Control: a minimal policy is reported present but empty and enforces nothing."""
    parent, child, _name = _author(lifecycle_world, "registry")
    _activation_policy(lifecycle_world, "empty", None)
    result = _install(lifecycle_world, "registry", parent, child)
    assert result.returncode == 0, _text(result)
    assert "present but empty" in _text(result), _text(result)
    assert _configured(lifecycle_world, _CONFIGURED_NAME["registry"]), _text(result)


def test_an_empty_policy_that_starts_enforcing_is_judged_live_on_the_next_install(
    lifecycle_world,
) -> None:
    """#6616 (QL staleness control): the empty-policy banner never blocks a recorded
    outcome, so a converged install may replay; once the same org's policy starts
    enforcing, the next install re-judges it live instead of replaying a stale verdict."""
    world = lifecycle_world
    parent, child, _name = _author(world, "registry")
    _activation_policy(world, "turns-enforcing", None)
    for _ in range(2):
        result = _install(world, "registry", parent, child)
        assert result.returncode == 0, _text(result)
        assert "present but empty" in _text(result), _text(result)
    assert _configured(world, _CONFIGURED_NAME["registry"]), _text(result)

    enforcing = {"name": "g1", "version": "1.0", "enforcement": "block"}
    enforcing["mcp"] = _ACTIVATION["explicit-false-alone"]
    world.services.publish_revision(
        "policy-g1-activation-turns-enforcing/.github",
        {"apm-policy.yml": yaml.safe_dump(enforcing)},
    )
    shutil.rmtree((world.cache_root or world.root / "cache") / "policy_v1", ignore_errors=True)
    result = _install(world, "registry", parent, child)

    assert result.returncode == 1, _text(result)
    assert "trust_transitive" in _text(result), _text(result)
    assert "present but empty" not in _text(result), _text(result)


@pytest.mark.parametrize("case", sorted(_ACTIVATION))
def test_an_active_policy_refuses_an_unlisted_transitive_server(lifecycle_world, case) -> None:
    """An explicit false, or the default false under any other non-default field, refuses."""
    parent, child, _name = _author(lifecycle_world, "registry")
    _activation_policy(lifecycle_world, case, _ACTIVATION[case])
    result = _install(lifecycle_world, "registry", parent, child)
    assert result.returncode == 1, _text(result)
    assert "trust_transitive" in _text(result), _text(result)
    assert not _configured(lifecycle_world, _CONFIGURED_NAME["registry"]), _text(result)


# -- G2: manifest.content_types (policy-schema.md, manifest section) ---------------


def _skill_and_instruction(world) -> str:
    factory = LocalPackageFactory(world.root / "g2")
    package = factory.create("t-typed", version="1.0.0")
    _skill(factory, package, "t-typed")
    factory.add_instruction(
        package, "t-typed", '---\napplyTo: "**"\n---\n\nKeep the typed instruction.\n'
    )
    return str(package.root)


def _instruction_deployed(world) -> bool:
    return any(
        path.is_file() and "apm_modules" not in path.parts
        for path in world.project.rglob("t-typed.instructions.md")
    )


def test_content_types_control_an_instruction_deploys(lifecycle_world) -> None:
    """Control: with no content-type restriction the package's instruction deploys."""
    use_policy(lifecycle_world, "allow")
    spec = _skill_and_instruction(lifecycle_world)
    result = driver.run(lifecycle_world, ["install", spec])
    assert result.returncode == 0, _text(result)
    assert _instruction_deployed(lifecycle_world), _text(result)


def test_content_types_allow_list_keeps_other_types_out(lifecycle_world) -> None:
    """manifest.content_types {allow: [skill]} -- an instruction is never deployed."""
    _serve_policy(
        lifecycle_world,
        "policy-g2-skills-only",
        {
            "name": "g2",
            "version": "1.0",
            "enforcement": "block",
            "manifest": {"content_types": {"allow": ["skill"]}},
        },
    )
    spec = _skill_and_instruction(lifecycle_world)
    project = lifecycle_world.project
    before = {
        name: (project / name).read_bytes() if (project / name).exists() else None
        for name in ("apm.yml", "apm.lock.yaml")
    }
    result = driver.run(lifecycle_world, ["install", spec])
    assert result.returncode == 1, _text(result)
    assert not _instruction_deployed(lifecycle_world), _text(result)
    # A refusal before any deploy write: no skill either, and apm.yml and the lock unchanged.
    assert not (lifecycle_world.project / ".agents/skills/t-typed").exists(), _text(result)
    after = {
        name: (project / name).read_bytes() if (project / name).exists() else None
        for name in before
    }
    assert after == before, "a refused install changed apm.yml or apm.lock.yaml"
    text = _text(result)
    assert "content_types" in text and "policy-g2-skills-only" in text, text
    assert "instruction" in text, text


_SKILLS_ONLY = {
    "name": "g2",
    "version": "1.0",
    "enforcement": "block",
    "manifest": {"content_types": {"allow": ["skill"]}},
}


def test_content_types_refuse_a_plugin_root_agent(lifecycle_world) -> None:
    """A plugin-format agents/ directory is an agent: allow [skill] refuses it before deploy."""
    _serve_policy(lifecycle_world, "policy-g2-root-agent", _SKILLS_ONLY)
    factory = LocalPackageFactory(lifecycle_world.root / "g2-agent")
    package = factory.create("t-agent", version="1.0.0")
    _skill(factory, package, "t-agent")
    agents = Path(package.root) / "agents"
    agents.mkdir()
    (agents / "reviewer.md").write_text("---\nname: reviewer\n---\n\nReview.\n", encoding="utf-8")
    result = driver.run(lifecycle_world, ["install", str(package.root)])
    assert result.returncode == 1, _text(result)
    deployed = [
        p for p in lifecycle_world.project.rglob("reviewer*") if "apm_modules" not in p.parts
    ]
    assert not deployed, deployed
    assert "content_types" in _text(result) and "agent" in _text(result), _text(result)


def test_audit_ci_fails_a_lock_that_ships_a_disallowed_content_type(lifecycle_world) -> None:
    """A package installed outside the policy still fails audit --ci under it."""
    _serve_policy(lifecycle_world, "policy-g2-audit", _SKILLS_ONLY)
    spec = _skill_and_instruction(lifecycle_world)
    installed = driver.run(lifecycle_world, ["install", "--no-policy", spec])
    assert installed.returncode == 0, _text(installed)
    assert _instruction_deployed(lifecycle_world), _text(installed)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    assert audit.returncode != 0, _text(audit)
    assert "content-types" in _text(audit) and "instruction" in _text(audit), _text(audit)


def _hook_deployed(world) -> bool:
    return any(
        "apm_modules" not in path.parts and "t-first" in path.read_text(encoding="utf-8")
        for path in world.project.rglob("*.json")
        if ".github" in path.parts or ".claude" in path.parts
    )


def test_content_types_judge_a_local_source_not_its_stale_copy(lifecycle_world) -> None:
    """A local dependency whose source gained a disallowed kind after its apm_modules copy.

    Locked, a targeted install of another package leaves it untouched (nothing of it
    deploys). Unlocked (#4198), the targeted install redeploys it from source, so the
    install is refused and nothing deploys.
    """
    _serve_policy(lifecycle_world, "policy-g2-stale-copy", _SKILLS_ONLY)
    factory = LocalPackageFactory(lifecycle_world.root / "g2-stale")
    first = factory.create("t-first", version="1.0.0")
    _skill(factory, first, "t-first")
    assert driver.run(lifecycle_world, ["install", str(first.root)]).returncode == 0
    hooks = Path(first.root) / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    hook = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "t-first"}]}]}}
    (hooks / "t-first.json").write_text(json.dumps(hook), encoding="utf-8")
    second = factory.create("t-second", version="1.0.0")
    _skill(factory, second, "t-second")

    locked = driver.run(lifecycle_world, ["install", str(second.root)])
    assert locked.returncode == 0, _text(locked)
    assert not _hook_deployed(lifecycle_world), _text(locked)

    lock_path = lifecycle_world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    lock["dependencies"] = [d for d in lock["dependencies"] if d.get("name") != "t-first"]
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    third = factory.create("t-third", version="1.0.0")
    _skill(factory, third, "t-third")
    result = driver.run(lifecycle_world, ["install", str(third.root)])
    assert result.returncode == 1, _text(result)
    assert "content_types" in _text(result) and "hook" in _text(result), _text(result)
    assert not _hook_deployed(lifecycle_world), _text(result)
    assert not (lifecycle_world.project / ".agents/skills/t-third").exists(), _text(result)


# -- G11: manifest.scripts (policy-schema.md, manifest section) --------------------


def _scripts_deny(world) -> None:
    _serve_policy(
        world,
        "policy-g11-scripts-deny",
        {"name": "g11", "version": "1.0", "enforcement": "block", "manifest": {"scripts": "deny"}},
    )


def test_scripts_deny_accepts_a_manifest_without_scripts(lifecycle_world) -> None:
    """Control: under scripts: deny a manifest with no scripts block is compliant."""
    _scripts_deny(lifecycle_world)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    output = " ".join((audit.stdout + audit.stderr).split())
    assert "No scripts section (compliant with deny policy)" in output, output


def test_scripts_deny_fails_audit_for_a_scripts_block(lifecycle_world) -> None:
    """manifest.scripts: deny -- a scripts block in apm.yml fails ``apm audit --ci``, named."""
    _scripts_deny(lifecycle_world)
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["scripts"] = {"hello": "echo hello"}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    before = manifest.read_bytes()
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    assert audit.returncode == 1, _text(audit)
    assert "scripts-policy" in _text(audit), _text(audit)
    assert "Scripts section present but denied by policy" in _text(audit), _text(audit)
    assert manifest.read_bytes() == before


# -- G6: mcp.self_defined (policy-schema.md, mcp section) ---------------------------

_INLINE = ("install", "--mcp", "p-inline", "--", "apm-lifecycle-inert-server", "--stdio")


def _self_defined(world, level: str) -> None:
    mcp: dict[str, object] = {"self_defined": level}
    if level == "warn":
        # warn is the default: alone it leaves the policy empty and unenforced.
        mcp["transport"] = {"allow": ["stdio"]}
    _serve_policy(
        world,
        f"policy-g6-self-defined-{level}",
        {"name": "g6", "version": "1.0", "enforcement": "block", "mcp": mcp},
    )


def test_self_defined_allow_installs_an_inline_server(lifecycle_world) -> None:
    """Control: self_defined allow writes the inline server with no self-defined finding."""
    _self_defined(lifecycle_world, "allow")
    result = driver.run(lifecycle_world, list(_INLINE))
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)


def test_self_defined_warn_installs_an_inline_server_and_says_so(lifecycle_world) -> None:
    """mcp.self_defined: warn -- the inline server is written and the warning names it."""
    _self_defined(lifecycle_world, "warn")
    result = driver.run(lifecycle_world, list(_INLINE))
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)
    # The policy finding itself, not the "(self-defined, stdio)" progress label.
    text = _text(result)
    # Install reports warn findings in its summary: "[!] 1 policy warning" (#5070).
    warned = "policy warning" in text.lower()
    assert warned and "p-inline" in text, f"no policy warning names the self-defined server: {text}"


def test_self_defined_deny_refuses_an_inline_server(lifecycle_world) -> None:
    """mcp.self_defined: deny -- the inline server is refused and nothing is written."""
    _self_defined(lifecycle_world, "deny")
    manifest = lifecycle_world.project / "apm.yml"
    before = manifest.read_bytes()
    result = driver.run(lifecycle_world, list(_INLINE))
    assert result.returncode == 1, _text(result)
    assert "self-defined" in _text(result), _text(result)
    assert not _configured(lifecycle_world, "p-inline"), _text(result)
    assert manifest.read_bytes() == before


# -- G3: dependencies.max_depth (policy-schema.md, dependencies section) -----------


def _three_deep(world) -> str:
    """t-a -> t-b -> t-c (local packages); returns t-a."""
    factory = LocalPackageFactory(world.root / "g3")
    for name, child in (("t-c", None), ("t-b", "t-c"), ("t-a", "t-b")):
        package = factory.create(
            name, version="1.0.0", dependencies=[f"../{child}"] if child else []
        )
        _skill(factory, package, name)
    return str(world.root / "g3" / "t-a")


def _max_depth(world, depth: int) -> None:
    _serve_policy(
        world,
        f"policy-g3-max-depth-{depth}",
        {
            "name": "g3",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"max_depth": depth},
        },
    )


@pytest.mark.parametrize(("depth", "passes"), [(5, True), (1, False)], ids=["within", "exceeded"])
def test_max_depth_bounds_the_locked_graph_in_audit(lifecycle_world, depth, passes) -> None:
    """dependencies.max_depth -- audit --ci fails when the locked graph is deeper, naming the limit."""
    installed = driver.run(lifecycle_world, ["install", _three_deep(lifecycle_world)])
    assert installed.returncode == 0, _text(installed)
    _max_depth(lifecycle_world, depth)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    if passes:
        assert f"All dependencies within depth limit ({depth})" in _text(audit), _text(audit)
    else:
        assert audit.returncode == 1, _text(audit)
        assert f"exceed max depth {depth}" in _text(audit), _text(audit)


# -- G10: dependencies.require_resolution (policy-schema.md, dependencies section) --


@pytest.mark.parametrize(
    ("resolution", "fails"),
    [("project-wins", False), ("policy-wins", True), ("block", True)],
)
def test_require_resolution_decides_a_pinned_required_package_mismatch(
    lifecycle_world, resolution, fails
) -> None:
    """dependencies.require_resolution -- a required pin the lock does not match fails audit
    under policy-wins and block; project-wins keeps the project's ref."""
    spec = lifecycle_world.packages["p-skill:git"].spec
    installed = driver.run(lifecycle_world, ["install", spec])
    assert installed.returncode == 0, _text(installed)
    _serve_policy(
        lifecycle_world,
        f"policy-g10-{resolution}",
        {
            "name": "g10",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {
                "require": ["lifecycle/p-skill#v9.9.9"],
                "require_resolution": resolution,
            },
        },
    )
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    if fails:
        assert audit.returncode == 1, _text(audit)
        assert "version mismatch" in _text(audit), _text(audit)
    else:
        # The audit ran require_resolution and accepted the project's ref.
        assert audit.returncode == 0, _text(audit)
        assert "version mismatch" not in _text(audit), _text(audit)


# -- G5: compilation.source_attribution (policy-schema.md, compilation section) ----


@pytest.mark.parametrize("enabled", [True, False], ids=["enabled", "missing"])
def test_source_attribution_policy_requires_the_manifest_setting(lifecycle_world, enabled) -> None:
    """compilation.source_attribution: true -- audit --ci fails unless apm.yml enables it."""
    _serve_policy(
        lifecycle_world,
        f"policy-g5-attribution-{'on' if enabled else 'off'}",
        {
            "name": "g5",
            "version": "1.0",
            "enforcement": "block",
            "compilation": {"source_attribution": True},
        },
    )
    if enabled:
        manifest = lifecycle_world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["compilation"] = {"source_attribution": True}
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    if enabled:
        assert "Source attribution enabled" in _text(audit), _text(audit)
    else:
        assert audit.returncode == 1, _text(audit)
        assert "Source attribution required by policy but not enabled" in _text(audit), _text(audit)


# -- G7: unmanaged_files (policy-schema.md, unmanaged_files section) ----------------

_UNMANAGED = ".github/instructions/hand-written.instructions.md"


def _unmanaged_policy(world, case: str, **fields) -> None:
    _serve_policy(
        world,
        f"policy-g7-unmanaged-{case}",
        {"name": "g7", "version": "1.0", "enforcement": "block", "unmanaged_files": fields},
    )


def _hand_written_file(world) -> None:
    path = world.project / _UNMANAGED
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\napplyTo: "**"\n---\n\nWritten by hand.\n', encoding="utf-8")


@pytest.mark.parametrize(
    ("case", "fields", "fails", "reported"),
    [
        ("deny", {"action": "deny"}, True, True),
        ("warn", {"action": "warn"}, False, False),
        (
            "deny-excluded",
            {"action": "deny", "exclude": [".github/instructions/hand-*"]},
            False,
            False,
        ),
    ],
    ids=["deny", "warn", "deny-excluded"],
)
def test_unmanaged_files_policy_in_audit(lifecycle_world, case, fields, fails, reported) -> None:
    """unmanaged_files -- deny fails audit --ci on a file the lock does not record, warn
    reports it, and exclude suppresses it."""
    _unmanaged_policy(lifecycle_world, case, **fields)
    _hand_written_file(lifecycle_world)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    text = _text(audit)
    assert audit.returncode == (1 if fails else 0), text
    # deny names each file; warn reports only the count; exclude suppresses it.
    assert ("hand-written.instructions.md" in text) is reported, text
    if case == "warn":
        assert "1 unmanaged file(s) found (warn)" in text, text
    assert (lifecycle_world.project / _UNMANAGED).is_file()


def test_unmanaged_files_deny_blocks_an_install_that_would_leave_drift(lifecycle_world) -> None:
    """unmanaged_files.action: deny -- "deny blocks installs that would leave drift" (#4826)."""
    project = lifecycle_world.project
    _unmanaged_policy(lifecycle_world, "install-deny", action="deny")
    _hand_written_file(lifecycle_world)
    kept = {name: (project / name).read_bytes() for name in ("apm.yml", _UNMANAGED)}
    lock = project / "apm.lock.yaml"
    lock_before = lock.read_bytes() if lock.exists() else None
    result = driver.run(lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec])
    assert result.returncode == 1, _text(result)
    assert "unmanaged_files.action: deny" in _text(result), _text(result)
    assert "hand-written.instructions.md" in _text(result), _text(result)
    # A refused install rolls back (P-INV-I7): inputs, lock and the user's file unchanged.
    assert {name: (project / name).read_bytes() for name in kept} == kept, _text(result)
    assert (lock.read_bytes() if lock.exists() else None) == lock_before, _text(result)
    assert not (project / ".agents" / "skills" / "p-skill").exists(), _text(result)


@pytest.mark.parametrize(
    ("org_action", "via_env", "expected_rc", "expected_label"),
    [
        ("warn", True, 0, "unmanaged_files.action: warn"),
        ("warn", False, 0, "unmanaged_files.action: warn"),
        ("deny", False, 1, "unmanaged_files.action: deny"),
    ],
    ids=["warn-env", "warn-flag", "deny-flag"],
)
def test_unmanaged_files_warn_chain_labels_warning_as_warn(
    lifecycle_world,
    tmp_path,
    monkeypatch,
    org_action: str,
    via_env: bool,
    expected_rc: int,
    expected_label: str,
) -> None:
    """unmanaged_files.action: warn -- an all-warn policy chain whose child omits action
    reports a warning labeled warn (rc 0), while a deny chain keeps deny (rc 1) (#7105)."""
    project = lifecycle_world.project
    enterprise = tmp_path / "enterprise.yml"
    org = tmp_path / "org.yml"
    child = tmp_path / "child.yml"
    enterprise.write_text(
        "name: enterprise\nversion: '1'\nenforcement: block\nunmanaged_files:\n  action: warn\n",
        encoding="utf-8",
    )
    org.write_text(
        f"name: org\nversion: '1'\nextends: {enterprise}\nenforcement: block\n"
        f"unmanaged_files:\n  action: {org_action}\n",
        encoding="utf-8",
    )
    child.write_text(
        f"name: child\nversion: '1'\nextends: {org}\nunmanaged_files:\n  directories: [docs]\n",
        encoding="utf-8",
    )
    (project / "docs").mkdir(exist_ok=True)
    instr = project / ".apm" / "instructions" / "team.instructions.md"
    instr.parent.mkdir(parents=True, exist_ok=True)
    instr.write_text('---\napplyTo: "**"\n---\n\nTeam note.\n', encoding="utf-8")
    outside = tmp_path / "outside-claude"
    outside.mkdir()
    claude_link = project / ".claude"
    if not claude_link.exists() and not claude_link.is_symlink():
        claude_link.symlink_to(outside)

    if via_env:
        monkeypatch.setitem(lifecycle_world.env, "APM_POLICY_SOURCE", str(child))
        result = driver.run(lifecycle_world, ["install"])
    else:
        result = driver.run(lifecycle_world, ["install", "--policy", str(child)])
    text = _text(result)
    assert result.returncode == expected_rc, text
    assert expected_label in text, text
    other_label = (
        "unmanaged_files.action: deny"
        if expected_label.endswith("warn")
        else "unmanaged_files.action: warn"
    )
    assert other_label not in text, text


_LOCAL_SETTINGS = ".claude/settings.local.json"
_LOCAL_SETTINGS_NOTE = (
    "[i] Skipped .claude/settings.local.json: Claude Code's per-user local settings "
    "(excluded by default; name it in unmanaged_files.directories to govern it)"
)


@pytest.mark.parametrize(
    ("rel", "directories", "governed"),
    [
        pytest.param(_LOCAL_SETTINGS, None, False, id="harness-local"),
        pytest.param(
            ".claude/commands/mine.md",
            None,
            True,
            id="user-authored",
        ),
        pytest.param(
            ".claude/settings.json",
            None,
            True,
            id="sibling-settings",
        ),
        pytest.param(
            _LOCAL_SETTINGS,
            [".claude", _LOCAL_SETTINGS],
            True,
            id="named-by-policy",
        ),
    ],
)
def test_unmanaged_files_deny_skips_harness_owned_local_files(
    lifecycle_world, rel, directories, governed
) -> None:
    """unmanaged_files.action: deny -- Claude Code's per-user .claude/settings.local.json is
    skipped by default with one info line, while a user-authored file elsewhere under
    .claude/, or the local file a policy names, is refused with the fix to run next (#5472)."""
    project = lifecycle_world.project
    fields = {"action": "deny", **({"directories": directories} if directories else {})}
    _unmanaged_policy(lifecycle_world, f"harness-local-{len(rel)}-{governed}", **fields)
    path = project / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"permissions": {"allow": []}}\n', encoding="utf-8")
    before = path.read_bytes()
    result = driver.run(lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec])
    text = _text(result)
    assert path.read_bytes() == before, text
    assert text.isascii(), text
    if governed:
        assert result.returncode == 1, text
        assert rel in text, text
        assert "unmanaged_files.exclude" in text, text
        assert "apm install <ref>" in text, text
        assert "Skipped .claude/settings.local.json" not in text, text
        assert not (project / ".agents" / "skills" / "p-skill").exists(), text
        return
    assert result.returncode == 0, text
    assert text.count(_LOCAL_SETTINGS_NOTE) == 1, text
    assert "unmanaged file(s)" not in text, text
    assert (project / ".agents" / "skills" / "p-skill").is_dir(), text
    # A converged reinstall (fast or attested path) still prints the skip line once.
    again = driver.run(lifecycle_world, ["install"])
    assert again.returncode == 0, _text(again)
    assert _text(again).count(_LOCAL_SETTINGS_NOTE) == 1, _text(again)
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    assert audit.returncode == 0, _text(audit)
    assert _text(audit).count(_LOCAL_SETTINGS_NOTE) == 1, _text(audit)


def test_unmanaged_files_deny_refuses_an_edited_personal_copy(lifecycle_world) -> None:
    """QL (a), #5955 (c): a personal harness's copy APM wrote is APM's only while the
    clone's receipt proves its bytes; once the developer edits it, unmanaged_files: deny
    refuses it like any unmanaged file, and the edit is kept byte for byte."""
    project = lifecycle_world.project
    _unmanaged_policy(lifecycle_world, "personal-edited", action="deny")
    local = project / _LOCAL_SETTINGS  # an untracked .claude/ makes claude personal
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text('{"permissions": {"allow": []}}\n', encoding="utf-8")
    first = driver.run(lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec])
    assert first.returncode == 0, _text(first)
    skill = project / ".claude" / "skills" / "p-skill" / "SKILL.md"
    assert skill.is_file(), _text(first)
    assert ".claude" not in (project / "apm.lock.yaml").read_text(encoding="utf-8")
    edited = skill.read_bytes() + b"\nmy own edit\n"
    skill.write_bytes(edited)

    again = driver.run(lifecycle_world, ["install"])

    text = _text(again)
    assert again.returncode == 1, text
    assert ".claude/skills/p-skill/SKILL.md" in text, text
    assert "unmanaged_files.exclude" in text, text
    assert skill.read_bytes() == edited


_STALE_PROMOTED = {"stale.md": {"harness": "cursor", "owner": "o/gone", "digest": "sha256:0"}}


@pytest.mark.parametrize("refused", [True, False], ids=["refused", "allowed"])
def test_a_stale_promoted_claim_is_pruned_only_by_an_install_that_commits(
    lifecycle_world, refused: bool
) -> None:
    """Law C (#6980, QL): the install's personal-target selection prunes a promoted
    claim whose harness left the team. The prune waits for the commit: an install
    unmanaged_files: deny refuses leaves .git/apm/harness-overlay.json byte for byte,
    and an install that commits drops the stale claim."""
    project = lifecycle_world.project
    _unmanaged_policy(lifecycle_world, "personal-edited", action="deny")
    local = project / _LOCAL_SETTINGS  # an untracked .claude/ makes claude personal
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text('{"permissions": {"allow": []}}\n', encoding="utf-8")
    first = driver.run(lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec])
    assert first.returncode == 0, _text(first)
    state = project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["promoted"] = {"files": _STALE_PROMOTED}
    state.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    before = state.read_bytes()
    if refused:
        skill = project / ".claude" / "skills" / "p-skill" / "SKILL.md"
        skill.write_bytes(skill.read_bytes() + b"\nmy own edit\n")

    again = driver.run(lifecycle_world, ["install"])

    text = _text(again)
    if refused:
        assert again.returncode == 1, text
        assert state.read_bytes() == before, text
    else:
        assert again.returncode == 0, text
        promoted = json.loads(state.read_text(encoding="utf-8")).get("promoted") or {}
        assert "stale.md" not in (promoted.get("files") or {}), text


def test_unmanaged_files_warn_enforcement_audit_keeps_the_harness_local_skip_line(
    lifecycle_world,
) -> None:
    """enforcement: warn -- text audit --ci still prints the skip line for
    .claude/settings.local.json beside the downgraded deny report (#5472)."""
    _serve_policy(
        lifecycle_world,
        "policy-g7-unmanaged-harness-local-warn",
        {
            "name": "g7",
            "version": "1.0",
            "enforcement": "warn",
            "unmanaged_files": {"action": "deny"},
        },
    )
    _hand_written_file(lifecycle_world)
    local = lifecycle_world.project / _LOCAL_SETTINGS
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("{}\n", encoding="utf-8")
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    text = _text(audit)
    assert audit.returncode == 0, text
    assert "(enforcement: warn)" in text, text
    assert "hand-written.instructions.md" in text, text
    assert text.count(_LOCAL_SETTINGS_NOTE) == 1, text


# -- G8: security.audit.fail_on_drift (policy-schema.md, security section) ----------


@pytest.mark.parametrize("fail_on_drift", [True, False], ids=["on", "off"])
def test_fail_on_drift_decides_the_bare_audit_exit_code(lifecycle_world, fail_on_drift) -> None:
    """security.audit.fail_on_drift -- a bare ``apm audit`` exits non-zero on drift only when on."""
    installed = driver.run(
        lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec]
    )
    assert installed.returncode == 0, _text(installed)
    skill = lifecycle_world.project / ".agents/skills/p-skill/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\nEdited by hand.\n", encoding="utf-8")
    _serve_policy(
        lifecycle_world,
        f"policy-g8-drift-{'on' if fail_on_drift else 'off'}",
        {
            "name": "g8",
            "version": "1.0",
            "enforcement": "block",
            # mcp.self_defined keeps the off policy non-empty, so it is enforced too.
            "mcp": {"self_defined": "allow"},
            "security": {"audit": {"fail_on_drift": fail_on_drift}},
        },
    )
    audit = driver.run(lifecycle_world, ["audit"])
    assert (audit.returncode != 0) is fail_on_drift, _text(audit)
    assert "SKILL.md" in _text(audit), _text(audit)
    assert "Edited by hand." in skill.read_text(encoding="utf-8")


# -- G9: dependencies.require_pinned_constraint, manifest.require_explicit_includes -


@pytest.mark.parametrize(
    ("ref", "refused"),
    [("", True), ("#main", True), ("#v1.0.0", False)],
    ids=["no-ref", "bare-branch", "literal-tag"],
)
def test_require_pinned_constraint_refuses_an_unbounded_direct_dependency(
    lifecycle_world, ref, refused
) -> None:
    """require_pinned_constraint -- install refuses a direct dep without a bounded ref."""
    _serve_policy(
        lifecycle_world,
        f"policy-g9-pinned-{ref.strip('#') or 'none'}",
        {
            "name": "g9",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"require_pinned_constraint": True},
        },
    )
    manifest = lifecycle_world.project / "apm.yml"
    before = manifest.read_bytes()
    result = driver.run(lifecycle_world, ["install", f"lifecycle/p-skill{ref}"])
    if refused:
        assert result.returncode == 1, _text(result)
        assert "dependency-pinned-constraint" in _text(result), _text(result)
        assert "Nothing was changed" in _text(result), _text(result)
        assert manifest.read_bytes() == before
        assert not (lifecycle_world.project / ".agents/skills/p-skill").exists()
    else:
        assert result.returncode == 0, _text(result)


@pytest.mark.parametrize(
    ("includes", "fails"),
    [(None, True), ("auto", True), ([".apm/"], False)],
    ids=["absent", "auto", "explicit-list"],
)
def test_require_explicit_includes_in_audit(lifecycle_world, includes, fails) -> None:
    """manifest.require_explicit_includes -- audit --ci fails unless apm.yml lists includes."""
    _serve_policy(
        lifecycle_world,
        f"policy-g9-includes-{'none' if includes is None else 'auto' if includes == 'auto' else 'list'}",
        {
            "name": "g9",
            "version": "1.0",
            "enforcement": "block",
            "manifest": {"require_explicit_includes": True},
        },
    )
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("includes", None)
    if includes is not None:
        data["includes"] = includes
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    text = _text(audit)
    if fails:
        assert audit.returncode == 1, text
        assert "explicit-includes" in text, text
    else:
        assert "Manifest declares explicit includes paths" in text, text


# -- G9b: manifest.require_explicit_targets (#1882) --------------------------------

# apm.yml target declarations -> outcome under the requirement. A malformed
# declaration keeps audit's existing refusal (exit 2) before any policy runs.
_TARGET_DECLARATIONS = {
    "plural": ({"targets": ["copilot"]}, "satisfied"),
    "singular": ({"target": "copilot"}, "satisfied"),
    "singular-csv": ({"target": "copilot,claude"}, "satisfied"),
    "singular-list": ({"target": ["copilot"]}, "satisfied"),
    "absent": ({}, "violation"),
    "legacy-all": ({"targets": ["all"]}, "violation"),
    "empty-plural": ({"targets": []}, "satisfied"),  # the explicit empty team (req-mf-030)
    "empty-singular": ({"target": ""}, "malformed"),
    "invalid": ({"targets": ["not-a-harness"]}, "malformed"),
    "conflicting": ({"targets": ["copilot"], "target": "claude"}, "malformed"),
}


def _declare_targets(world, fields: dict) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("targets", None)
    data.pop("target", None)
    data.update(fields)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _explicit_targets_policy(world, org: str, *, enforcement: str = "block", **manifest) -> None:
    _serve_policy(
        world,
        org,
        {
            "name": "g9b",
            "version": "1.0",
            "enforcement": enforcement,
            # mcp.self_defined keeps a policy without the rule non-empty, so it is enforced.
            "mcp": {"self_defined": "allow"},
            **({"manifest": manifest} if manifest else {}),
        },
    )


def _ambient_target_signals(world) -> None:
    """Signals that must never stand in for a declared target: a marker and a saved default."""
    (world.project / ".claude").mkdir(exist_ok=True)
    saved = driver.run(world, ["config", "set", "target", "copilot"])
    assert saved.returncode == 0, _text(saved)


def _project_bytes(world) -> dict[str, bytes]:
    root = world.project
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def _audit_check(world, *args: str) -> tuple[object, dict | None]:
    audit = driver.run(world, ["audit", "--ci", "-f", "json", *args])
    checks = {c["name"]: c for c in json.loads(audit.stdout)["checks"]}
    return audit, checks.get("explicit-targets")


@pytest.mark.parametrize("shape", sorted(_TARGET_DECLARATIONS))
def test_require_explicit_targets_in_audit(lifecycle_world, shape) -> None:
    """manifest.require_explicit_targets -- audit --ci fails unless apm.yml declares targets.

    A harness marker and a saved default target never satisfy it, and audit
    changes no project byte.
    """
    fields, outcome = _TARGET_DECLARATIONS[shape]
    _explicit_targets_policy(lifecycle_world, f"policy-g9b-{shape}", require_explicit_targets=True)
    _ambient_target_signals(lifecycle_world)
    _declare_targets(lifecycle_world, fields)
    before = _project_bytes(lifecycle_world)
    if outcome == "malformed":
        # Audit's own refusal: a usage error (exit 2) or a failed manifest-parse check.
        audit = driver.run(lifecycle_world, ["audit", "--ci", "-f", "json"])
        assert audit.returncode in (1, 2), _text(audit)
        assert "apm.yml" in _text(audit), _text(audit)
        if audit.returncode == 1:
            checks = {c["name"]: c for c in json.loads(audit.stdout)["checks"]}
            assert not checks["manifest-parse"]["passed"], audit.stdout
            assert "explicit-targets" not in checks, audit.stdout
        assert _project_bytes(lifecycle_world) == before
        return
    audit, check = _audit_check(lifecycle_world)
    assert _project_bytes(lifecycle_world) == before
    if outcome == "satisfied":
        assert check is not None and check["passed"], (shape, audit.stdout)
        return
    assert audit.returncode == 1, _text(audit)
    assert check is not None and not check["passed"], (shape, audit.stdout)
    assert "apm.yml" in check["message"], check
    assert any("add 'targets: [" in detail for detail in check["details"]), check


def test_recorded_targets_do_not_satisfy_require_explicit_targets(lifecycle_world) -> None:
    """Targets an earlier install recorded in the lockfile never stand in for apm.yml."""
    installed = driver.run(
        lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec]
    )
    assert installed.returncode == 0, _text(installed)
    _explicit_targets_policy(lifecycle_world, "policy-g9b-recorded", require_explicit_targets=True)
    _declare_targets(lifecycle_world, {})
    before = _project_bytes(lifecycle_world)
    audit, check = _audit_check(lifecycle_world)
    assert audit.returncode == 1, _text(audit)
    assert check is not None and not check["passed"], audit.stdout
    assert _project_bytes(lifecycle_world) == before


def test_require_explicit_targets_never_changes_an_up_to_date_install(
    lifecycle_world, monkeypatch
) -> None:
    """Audit-only: with the rule on and no targets, a repeated install changes no byte."""
    _explicit_targets_policy(lifecycle_world, "policy-g9b-noop", require_explicit_targets=True)
    _declare_targets(lifecycle_world, {})
    (lifecycle_world.project / ".claude").mkdir(exist_ok=True)  # install autodetects claude
    first = driver.run(lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec])
    assert first.returncode == 0, _text(first)
    monkeypatch.setitem(lifecycle_world.env, "APM_INSTALL_FAST_PATH", "trace")
    before = _project_bytes(lifecycle_world)
    again = driver.run(lifecycle_world, ["install"])
    assert again.returncode == 0, _text(again)
    # Rule (e) (#6616, QL): the untracked .claude is personal (rule B), and #6608's guard
    # re-judges a personal harness under an org policy with a full run; bytes never change.
    assert "install fast path: full run" in again.stderr, _text(again)
    assert _project_bytes(lifecycle_world) == before


@pytest.mark.parametrize("rule", ["absent", "false"])
def test_require_explicit_targets_is_off_by_default(lifecycle_world, rule) -> None:
    """Without the opt-in, an apm.yml with no targets raises no explicit-targets violation."""
    manifest = {} if rule == "absent" else {"require_explicit_targets": False}
    _explicit_targets_policy(lifecycle_world, f"policy-g9b-off-{rule}", **manifest)
    _declare_targets(lifecycle_world, {})
    audit, check = _audit_check(lifecycle_world)
    assert audit.returncode == 0, _text(audit)
    assert check is None or check["passed"], check


def test_require_explicit_targets_under_warn_enforcement(lifecycle_world) -> None:
    """enforcement: warn reports the missing declaration without failing the audit."""
    _explicit_targets_policy(
        lifecycle_world, "policy-g9b-warn", enforcement="warn", require_explicit_targets=True
    )
    _declare_targets(lifecycle_world, {})
    audit, check = _audit_check(lifecycle_world)
    assert check is not None and check.get("warned"), audit.stdout
    assert "explicit-targets" not in [
        c["name"] for c in json.loads(audit.stdout)["checks"] if not c["passed"]
    ], audit.stdout


def test_require_explicit_targets_sarif_names_the_manifest(lifecycle_world) -> None:
    """A blocking violation is one SARIF error on apm.yml with the manifest remedy."""
    _explicit_targets_policy(lifecycle_world, "policy-g9b-sarif", require_explicit_targets=True)
    _declare_targets(lifecycle_world, {})
    audit = driver.run(lifecycle_world, ["audit", "--ci", "-f", "sarif"])
    assert audit.returncode == 1, _text(audit)
    results = [
        r
        for r in json.loads(audit.stdout)["runs"][0]["results"]
        if r["ruleId"] == "explicit-targets"
    ]
    assert results, audit.stdout
    assert {r["level"] for r in results} == {"error"}, results
    uris = {
        loc["physicalLocation"]["artifactLocation"]["uri"]
        for r in results
        for loc in r["locations"]
    }
    assert uris == {"apm.yml"}, results
    assert all("add 'targets: [" in r["message"]["text"] for r in results), results


# -- G4: registry_source (policy-schema.md, registry_source section) ---------------


def _registry_only(world) -> None:
    use_registry(world)
    _serve_policy(
        world,
        "policy-g4-registry-only",
        {
            "name": "g4",
            "version": "1.0",
            "enforcement": "block",
            "registry_source": {"allow_non_registry": False},
        },
    )


def test_registry_only_policy_admits_a_registry_package(lifecycle_world) -> None:
    """Control: registry_source allow_non_registry false installs a registry package."""
    _registry_only(lifecycle_world)
    result = driver.run(
        lifecycle_world, ["install", lifecycle_world.packages["p-skill:registry"].spec]
    )
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert (lifecycle_world.project / ".agents/skills/p-skill/SKILL.md").is_file(), output


def test_registry_only_policy_refuses_a_non_registry_package(lifecycle_world) -> None:
    """registry_source.allow_non_registry: false -- a local-path package is refused."""
    _registry_only(lifecycle_world)
    factory = LocalPackageFactory(lifecycle_world.root / "g4")
    package = factory.create("t-local", version="1.0.0")
    _skill(factory, package, "t-local")
    manifest = lifecycle_world.project / "apm.yml"
    before = manifest.read_bytes()
    result = driver.run(lifecycle_world, ["install", str(package.root)])
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "non-registry source not permitted" in output, output
    assert manifest.read_bytes() == before
    assert not (lifecycle_world.project / ".agents/skills/t-local").exists(), output


# -- G4b: registry_source.require on an MCP-only install (#5779) -------------------

# A registry name no world layer configures; only ``apm config`` may add it.
_CONFIG_ONLY_REGISTRY = "g4b-config-only"
_MISSING_REGISTRY = f"required registry '{_CONFIG_ONLY_REGISTRY}' is not configured"
_INLINE_SERVER = {
    "name": "p-inline",
    "registry": False,
    "transport": "stdio",
    "command": "apm-lifecycle-inert-server",
    "args": ["--stdio"],
}


def _require_registry(world, enforcement: str, *, configured: bool) -> None:
    """A policy requiring one registry; *configured* sets it in ``apm config`` only."""
    _serve_policy(
        world,
        f"policy-g4b-require-{enforcement}",
        {
            "name": "g4b",
            "version": "1.0",
            "enforcement": enforcement,
            "registry_source": {
                "require": [_CONFIG_ONLY_REGISTRY],
                "allow_non_registry": False,
            },
        },
    )
    if configured:
        for args in (
            ["experimental", "enable", "registries"],
            ["config", "set", f"registry.{_CONFIG_ONLY_REGISTRY}.url", registry.URL],
        ):
            result = driver.run(world, args)
            assert result.returncode == 0, _text(result)


def _mcp_only_install(world, entry: str):
    """Install one inline MCP server: ``install --mcp``, or a plain install of apm.yml."""
    if entry == "install-mcp":
        return driver.run(world, list(_INLINE))
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["mcp"] = [_INLINE_SERVER]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return driver.run(world, ["install"])


@pytest.mark.parametrize("entry", ["install-mcp", "install"])
@pytest.mark.parametrize("enforcement", ["warn", "block"])
def test_mcp_install_sees_a_required_registry_set_in_apm_config(
    lifecycle_world, enforcement, entry
) -> None:
    """A required registry configured only in apm config satisfies the MCP install."""
    _require_registry(lifecycle_world, enforcement, configured=True)
    result = _mcp_only_install(lifecycle_world, entry)
    assert result.returncode == 0, _text(result)
    assert _MISSING_REGISTRY not in _text(result), _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)


_V01_SCHEMA = "https://microsoft.github.io/apm/specs/schemas/manifest-v0.1.schema.json"


@pytest.mark.parametrize("entry", ["install-mcp", "install"])
@pytest.mark.parametrize("enforcement", ["warn", "block"])
def test_mcp_install_reads_v01_string_and_alias_registries(
    lifecycle_world, enforcement, entry
) -> None:
    """An OpenAPM v0.1 apm.yml's string-form entry and alias satisfy the MCP install."""
    _serve_policy(
        lifecycle_world,
        f"policy-g4b-v01-{enforcement}",
        {
            "name": "g4b",
            "version": "1.0",
            "enforcement": enforcement,
            "registry_source": {"require": ["g4b-string", "g4b-alias"]},
        },
    )
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["$schema"] = _V01_SCHEMA
    data["registries"] = {
        "g4b-string": registry.URL,
        "g4b-object": {"url": registry.URL, "aliases": ["g4b-alias"]},
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = _mcp_only_install(lifecycle_world, entry)
    assert result.returncode == 0, _text(result)
    assert "is not configured" not in _text(result), _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)


@pytest.mark.parametrize("enforcement", ["warn", "block"])
def test_mcp_install_still_flags_a_required_registry_that_is_absent(
    lifecycle_world, enforcement
) -> None:
    """With the required registry configured nowhere, the check stays fail-closed."""
    _require_registry(lifecycle_world, enforcement, configured=False)
    result = _mcp_only_install(lifecycle_world, "install-mcp")
    text = _text(result)
    assert _MISSING_REGISTRY in text, text
    if enforcement == "warn":
        assert result.returncode == 0, text
        assert _configured(lifecycle_world, "p-inline"), text
    else:
        assert result.returncode == 1, text
        assert not _configured(lifecycle_world, "p-inline"), text


@pytest.mark.parametrize("configured", [False, True], ids=["absent", "configured"])
@pytest.mark.parametrize("entry", ["install-mcp", "install"])
def test_a_registry_mcp_server_is_judged_before_the_mcp_registry_is_contacted(
    lifecycle_world, entry, configured
) -> None:
    """Block mode judges registry_source before any MCP registry request (#5779).

    With the required registry absent, an MCP-only install of a registry server exits
    1 before the MCP registry is contacted and writes nothing; configured, it installs.
    """
    from tests.lifecycle.world.services import REGISTRY_HOST

    _require_registry(lifecycle_world, "block", configured=configured)
    manifest = lifecycle_world.project / "apm.yml"
    if entry == "install":
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data.setdefault("dependencies", {})["mcp"] = [REGISTRY_SERVER]
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    manifest_before = manifest.read_bytes()
    seen = len(lifecycle_world.services.egress_log())

    argv = ["install"] if entry == "install" else ["install", "--mcp", REGISTRY_SERVER]
    result = driver.run(lifecycle_world, argv)

    text = _text(result)
    egress = lifecycle_world.services.egress_log()[seen:]
    reached = [e for e in egress if e["host"] == REGISTRY_HOST]
    if configured:
        assert result.returncode == 0, text
        assert _MISSING_REGISTRY not in text, text
        assert reached, text
        assert _configured(lifecycle_world, "p-registry"), text
        return
    assert result.returncode == 1, text
    assert _MISSING_REGISTRY in text, text
    assert reached == [], reached
    assert not _configured(lifecycle_world, "p-registry"), text
    assert manifest.read_bytes() == manifest_before
    assert not (lifecycle_world.project / "apm.lock.yaml").exists(), text


@pytest.mark.parametrize(
    ("entry", "enforcement"),
    [("install-mcp", "block"), ("install-mcp", "warn"), ("install", "block")],
    ids=["install-mcp-block", "install-mcp-warn", "install-block"],
)
def test_a_required_registry_configured_in_no_layer_is_still_a_violation(
    lifecycle_world, entry, enforcement
) -> None:
    """Fail-closed with an empty registry map (#5779): no layer configures any registry.

    The project apm.yml, the user apm.yml and config.json name no registry. Block
    exits 1, contacts no MCP registry and writes nothing; under warn, ``install --mcp``
    reports the violation once and installs.
    """
    from tests.lifecycle.world.services import REGISTRY_HOST

    _require_registry(lifecycle_world, enforcement, configured=False)
    config = lifecycle_world.apm_home / "config.json"
    settings = json.loads(config.read_text(encoding="utf-8"))
    settings.pop("registries", None)
    config.write_text(json.dumps(settings), encoding="utf-8")
    for manifest_root in (lifecycle_world.project, lifecycle_world.apm_home):
        layer = yaml.safe_load((manifest_root / "apm.yml").read_text(encoding="utf-8")) or {}
        assert "registries" not in layer, manifest_root
    manifest = lifecycle_world.project / "apm.yml"
    if entry == "install":
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data.setdefault("dependencies", {})["mcp"] = [REGISTRY_SERVER]
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    manifest_before = manifest.read_bytes()
    seen = len(lifecycle_world.services.egress_log())

    argv = ["install"] if entry == "install" else ["install", "--mcp", REGISTRY_SERVER]
    result = driver.run(lifecycle_world, argv)

    text = result.stdout + result.stderr
    egress = lifecycle_world.services.egress_log()[seen:]
    if enforcement == "warn":
        assert text.count(_MISSING_REGISTRY) == 1, text
        assert result.returncode == 0, _text(result)
        assert _configured(lifecycle_world, "p-registry"), _text(result)
        return
    assert result.returncode == 1, _text(result)
    assert _MISSING_REGISTRY in text, text
    assert [e for e in egress if e["host"] == REGISTRY_HOST] == [], egress
    assert not _configured(lifecycle_world, "p-registry"), _text(result)
    assert manifest.read_bytes() == manifest_before
    assert not (lifecycle_world.project / "apm.lock.yaml").exists(), _text(result)


def test_no_policy_installs_an_mcp_server_a_registry_policy_would_block(lifecycle_world) -> None:
    """``--no-policy`` is the bypass: the MCP-only install proceeds with no violation."""
    _require_registry(lifecycle_world, "block", configured=False)
    args = list(_INLINE)
    args.insert(args.index("--"), "--no-policy")

    result = driver.run(lifecycle_world, args)

    assert result.returncode == 0, _text(result)
    assert _MISSING_REGISTRY not in _text(result), _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)


def test_the_printed_registry_remedy_clears_the_mcp_violation(lifecycle_world) -> None:
    """Running the printed ``apm config set registry.<name>.url`` hint clears the warning."""
    _require_registry(lifecycle_world, "warn", configured=False)
    first = _mcp_only_install(lifecycle_world, "install-mcp")
    hint = f"apm config set registry.{_CONFIG_ONLY_REGISTRY}.url <url>"
    assert hint in _text(first), _text(first)

    for args in (
        ["experimental", "enable", "registries"],
        ["config", "set", f"registry.{_CONFIG_ONLY_REGISTRY}.url", registry.URL],
    ):
        step = driver.run(lifecycle_world, args)
        assert step.returncode == 0, _text(step)
    again = _mcp_only_install(lifecycle_world, "install-mcp")

    assert again.returncode == 0, _text(again)
    assert _MISSING_REGISTRY not in _text(again), _text(again)


# -- mcp.self_defined: warn reports at install (#5070) -------------------------------


def _self_defined_warnings(result) -> list[tuple[str, str]]:
    """(header, row) for each summary row naming the inline server."""
    lines = [line.strip() for line in (result.stdout + result.stderr).splitlines()]
    return [
        (lines[i - 1] if i else "", line)
        for i, line in enumerate(lines)
        if "p-inline" in line and "self-defined server" in line
    ]


_WARNED = [("[!] 1 policy warning", "+- [p-inline] self-defined server")]


@pytest.mark.parametrize("level", ["warn", "allow"])
def test_install_mcp_reports_a_self_defined_server_only_under_warn(lifecycle_world, level) -> None:
    """--mcp writes the inline server; only mcp.self_defined: warn names it in a [!] line."""
    _self_defined(lifecycle_world, level)
    result = driver.run(lifecycle_world, list(_INLINE))
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)
    expected = _WARNED if level == "warn" else []
    assert _self_defined_warnings(result) == expected, _text(result)


def test_install_reports_a_declared_self_defined_server_under_warn(lifecycle_world) -> None:
    """A plain install of an apm.yml declaring an inline server names it under warn."""
    _self_defined(lifecycle_world, "allow")
    assert driver.run(lifecycle_world, list(_INLINE)).returncode == 0
    _self_defined(lifecycle_world, "warn")
    result = driver.run(lifecycle_world, ["install"])
    assert result.returncode == 0, _text(result)
    assert _configured(lifecycle_world, "p-inline"), _text(result)
    assert _self_defined_warnings(result) == _WARNED, _text(result)


# -- dependencies.require at the MCP gate (#5964) ------------------------------------
# Every install path judges org ``dependencies.require`` against the APM dependencies
# it declares or resolved, including the MCP gate and ``install --mcp``.

_REQUIRED = "lifecycle/p-skill"
_UNDECLARED = "required by org policy but not declared"


def _require_policy(world, case: str, enforcement: str = "block") -> None:
    _serve_policy(
        world,
        f"policy-5964-{case}",
        {
            "name": "r5964",
            "version": "1.0",
            "enforcement": enforcement,
            "dependencies": {"require": [_REQUIRED]},
        },
    )


def _declare(world, *, required: bool) -> None:
    """apm.yml declares a dependency that ships one skill and one MCP server,
    and the required package when *required*."""
    factory = LocalPackageFactory(world.root / "r5964")
    package = factory.create("t-mcp", version="1.0.0", mcp_dependencies=[REGISTRY_SERVER])
    _skill(factory, package, "t-mcp")
    _gate_off(world)
    specs = [world.packages["p-skill:git"].spec] if required else []
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = [*specs, str(package.root)]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _project_files(world) -> dict[str, bytes]:
    root = world.project
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def test_a_declared_required_package_passes_the_mcp_gate(lifecycle_world) -> None:
    """A required package apm.yml declares is not reported missing once an MCP server joins."""
    _declare(lifecycle_world, required=True)
    _require_policy(lifecycle_world, "declared")
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text, text
    assert _configured(lifecycle_world, "p-registry"), text
    lock = yaml.safe_load((lifecycle_world.project / "apm.lock.yaml").read_text("utf-8"))
    assert REGISTRY_SERVER in lock.get("mcp_servers", []), text
    assert any(lifecycle_world.project.rglob("skills/t-mcp/SKILL.md")), text
    assert any(lifecycle_world.project.rglob("skills/p-skill/SKILL.md")), text


def test_a_dry_run_previews_no_missing_required_package(lifecycle_world) -> None:
    """--dry-run judges the same declared set: no false "Would be blocked" preview."""
    _declare(lifecycle_world, required=True)
    _require_policy(lifecycle_world, "dry-run")
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, ["install", "--dry-run"])
    text = _text(result)
    assert result.returncode == 0, text
    assert "Would be blocked" not in text, text
    assert _project_files(lifecycle_world) == before, text


@pytest.mark.parametrize("enforcement", ["block", "warn"])
def test_an_undeclared_required_package_is_still_reported_with_an_mcp_server(
    lifecycle_world, enforcement
) -> None:
    """A required package apm.yml does not declare is reported once; block writes nothing."""
    _declare(lifecycle_world, required=False)
    _require_policy(lifecycle_world, f"undeclared-{enforcement}", enforcement)
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    lines = (result.stdout + result.stderr).splitlines()
    assert sum(_UNDECLARED in line for line in lines) == 1, text
    if enforcement == "block":
        assert result.returncode == 1, text
        assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in text, text
        assert _project_files(lifecycle_world) == before, text
    else:
        assert result.returncode == 0, text
        assert f"[{_REQUIRED}] {_UNDECLARED}" in text, text
        assert _configured(lifecycle_world, "p-registry"), text


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
def test_install_mcp_judges_require_against_the_declared_packages(
    lifecycle_world, declared
) -> None:
    """``install --mcp`` judges dependencies.require against what apm.yml declares."""
    if declared:
        result = driver.run(
            lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec]
        )
        assert result.returncode == 0, _text(result)
    _require_policy(lifecycle_world, f"install-mcp-{declared}")
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, list(_INLINE))
    text = _text(result)
    if declared:
        assert result.returncode == 0, text
        assert _UNDECLARED not in text, text
        assert _configured(lifecycle_world, "p-inline"), text
    else:
        assert result.returncode == 1, text
        assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in text, text
        assert _project_files(lifecycle_world) == before, text


# A named install (``apm install <pkg>``) resolves only the named package's subtree,
# but dependencies.require is a promise about the whole project: the package gate
# judges what apm.yml declares plus the named package, never the subtree alone.


def _other(world) -> str:
    """A package apm.yml does not declare yet: one skill and one MCP server."""
    factory = LocalPackageFactory(world.root / "r5964-named")
    package = factory.create("t-other", version="1.0.0", mcp_dependencies=[REGISTRY_SERVER])
    _skill(factory, package, "t-other")
    return str(package.root)


def test_a_named_install_keeps_a_declared_required_package_satisfied(lifecycle_world) -> None:
    """``apm install <pkg>`` passes when apm.yml already declares the required package."""
    _gate_off(lifecycle_world)
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = [lifecycle_world.packages["p-skill:git"].spec]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, "named-declared")
    control = driver.run(lifecycle_world, ["install"])
    assert control.returncode == 0, _text(control)
    other = _other(lifecycle_world)
    result = driver.run(lifecycle_world, ["install", other])
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text, text
    assert any(lifecycle_world.project.rglob("skills/t-other/SKILL.md")), text
    assert any(lifecycle_world.project.rglob("skills/p-skill/SKILL.md")), text
    assert _configured(lifecycle_world, "p-registry"), text
    assert other in manifest.read_text(encoding="utf-8"), text
    lock = yaml.safe_load((lifecycle_world.project / "apm.lock.yaml").read_text("utf-8"))
    locked = " ".join(str(row) for row in lock.get("dependencies", []))
    assert "p-skill" in locked and "t-other" in locked, locked


@pytest.mark.parametrize("enforcement", ["block", "warn"])
def test_a_named_install_still_reports_an_undeclared_required_package(
    lifecycle_world, enforcement
) -> None:
    """A named install in a project that never declared the required package is
    reported once: block exits 1 and writes nothing, warn installs and says so."""
    _gate_off(lifecycle_world)
    _require_policy(lifecycle_world, f"named-undeclared-{enforcement}", enforcement)
    other = _other(lifecycle_world)
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, ["install", other])
    text = _text(result)
    lines = (result.stdout + result.stderr).splitlines()
    assert sum(_UNDECLARED in line for line in lines) == 1, text
    if enforcement == "block":
        assert result.returncode == 1, text
        assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in text, text
        assert _project_files(lifecycle_world) == before, text
    else:
        assert result.returncode == 0, text
        assert f"[{_REQUIRED}] {_UNDECLARED}" in text, text
        assert any(lifecycle_world.project.rglob("skills/t-other/SKILL.md")), text


def test_a_named_install_names_a_declared_required_package_not_yet_installed(
    lifecycle_world,
) -> None:
    """A required package apm.yml declares but nothing installed passes a named install
    with an [i] line; audit --ci fails it until the hinted ``apm install`` runs."""
    _gate_off(lifecycle_world)
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = [lifecycle_world.packages["p-skill:git"].spec]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, "named-unlocked")
    note = (
        f"[i] Required package {_REQUIRED} is declared but not installed. "
        "Run 'apm install' to record the required packages in the lockfile."
    )
    result = driver.run(lifecycle_world, ["install", _other(lifecycle_world)])
    text = _text(result)
    assert result.returncode == 0, text
    assert sum(note in line for line in result.stdout.splitlines()) == 1, result.stdout
    assert _UNDECLARED not in text, text
    assert any(lifecycle_world.project.rglob("skills/t-other/SKILL.md")), text
    deployed = [
        path
        for path in lifecycle_world.project.rglob("skills/p-skill/SKILL.md")
        if "apm_modules" not in path.parts
    ]
    assert deployed == [], text
    lock_text = (lifecycle_world.project / "apm.lock.yaml").read_text("utf-8")
    assert "p-skill" not in lock_text, lock_text
    # Plain audit stops at the baseline lockfile check; --no-fail-fast also reaches
    # the org require check, so both name the package and the same hinted fix.
    audit = driver.run(lifecycle_world, ["audit", "--ci"])
    audit_text = _text(audit)
    assert audit.returncode == 1, audit_text
    assert "lifecycle/p-skill: not found in lockfile" in audit_text, audit_text
    assert "run 'apm install'" in audit_text, audit_text
    full = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    full_text = _text(full)
    assert full.returncode == 1, full_text
    assert "required-packages-deployed" in full_text, full_text
    assert "Run 'apm install' to record the required packages in the lockfile" in full_text, (
        full_text
    )
    hinted = driver.run(lifecycle_world, ["install"])
    assert hinted.returncode == 0, _text(hinted)
    assert "is declared but not installed" not in _text(hinted), _text(hinted)
    assert "p-skill" in (lifecycle_world.project / "apm.lock.yaml").read_text("utf-8")
    green = driver.run(lifecycle_world, ["audit", "--ci"])
    assert green.returncode == 0, _text(green)


def test_install_mcp_leaves_package_deny_to_the_package_gate(lifecycle_world) -> None:
    """``install --mcp`` judges require only: a denied APM package apm.yml declares does
    not refuse the server, while a plain install still refuses the package."""
    _gate_off(lifecycle_world)
    seeded = driver.run(lifecycle_world, ["install", lifecycle_world.packages["p-skill:git"].spec])
    assert seeded.returncode == 0, _text(seeded)
    _serve_policy(
        lifecycle_world,
        "policy-5964-mcp-deny",
        {
            "name": "d5964",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"deny": ["**/p-skill"]},
        },
    )
    result = driver.run(lifecycle_world, list(_INLINE))
    text = _text(result)
    assert result.returncode == 0, text
    assert "denied by pattern" not in text, text
    assert _configured(lifecycle_world, "p-inline"), text
    before = _project_files(lifecycle_world)
    plain = driver.run(lifecycle_world, ["install"])
    plain_text = _text(plain)
    assert plain.returncode == 1, plain_text
    assert "p-skill -- denied by pattern: **/p-skill" in plain_text, plain_text
    assert _project_files(lifecycle_world) == before, plain_text


_REPLACE_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)


def test_install_mcp_judges_require_against_the_replace_selected_source(lifecycle_world) -> None:
    """A required package apm.yml reaches through ``replace:`` satisfies require at the
    MCP gate of ``install --mcp``, as it does at the package gate of a plain install."""
    _gate_off(lifecycle_world)
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["$schema"] = _REPLACE_SCHEMA
    data.setdefault("dependencies", {})["apm"] = ["lifecycle/p-lsp#v1.0.0"]
    data["replace"] = [
        {
            "for": {"git": "https://github.com/lifecycle/p-lsp.git"},
            "with": {"git": "https://github.com/lifecycle/p-skill.git", "ref": "v1.0.0"},
        }
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, "replace")
    control = driver.run(lifecycle_world, ["install"])
    assert control.returncode == 0, _text(control)
    assert _UNDECLARED not in _text(control), _text(control)
    result = driver.run(lifecycle_world, list(_INLINE))
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text, text
    assert _configured(lifecycle_world, "p-inline"), text


def test_mcp_gates_leave_pinned_constraints_to_the_package_gate(lifecycle_world) -> None:
    """With require_pinned_constraint, a root whose own dependency tracks a branch
    passes the package gate; no MCP gate (pipeline, fast path, ``install --mcp``)
    judges that transitive as if it were direct."""
    _gate_off(lifecycle_world)
    factory = LocalPackageFactory(lifecycle_world.root / "r5964-pin")
    root = factory.create(
        "t-pinned-root",
        version="1.0.0",
        dependencies=["lifecycle/p-skill#main"],
        mcp_dependencies=[REGISTRY_SERVER],
    )
    _skill(factory, root, "t-pinned-root")
    _serve_policy(
        lifecycle_world,
        "policy-5964-pinned",
        {
            "name": "p5964",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"require_pinned_constraint": True},
        },
    )
    for argv in (["install", str(root.root)], ["install"], list(_INLINE)):
        result = driver.run(lifecycle_world, argv)
        text = _text(result)
        assert result.returncode == 0, text
        assert "Policy violation" not in text, text
    assert _configured(lifecycle_world, "p-registry"), text
    assert _configured(lifecycle_world, "p-inline"), text
    assert any(lifecycle_world.project.rglob("skills/p-skill/SKILL.md")), text


# -- dependencies.require is met anywhere in the resolved graph (#5991) ----------------
# A required package a declared root brings in transitively satisfies require, on
# install, install --mcp, --dry-run, --frozen and audit --ci alike. One absent from the
# whole graph still blocks under block and warns once under warn; a lock row no
# declared root reaches never counts.

_MISSING = "missing from the resolved graph"


def _carrier(world, name: str, *, carries: bool) -> str:
    """A local package that depends on the required package when *carries*."""
    factory = LocalPackageFactory(world.root / f"r5991-{name}")
    package = factory.create(
        name, version="1.0.0", dependencies=[f"{_REQUIRED}#v1.0.0"] if carries else []
    )
    _skill(factory, package, name)
    return str(package.root)


def _declare_only(world, *specs: str) -> None:
    _gate_off(world)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = list(specs)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _locked(world) -> dict[str, dict]:
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text("utf-8"))
    return {str(row.get("repo_url")): row for row in lock.get("dependencies", [])}


def test_a_transitive_required_package_satisfies_install_and_audit(lifecycle_world) -> None:
    """apm.yml declares only D; D brings the required package. install, install
    --frozen and audit --ci all pass and agree."""
    _declare_only(lifecycle_world, _carrier(lifecycle_world, "t-carrier", carries=True))
    _require_policy(lifecycle_world, "5991-transitive")
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text and _MISSING not in text, text
    assert any(lifecycle_world.project.rglob("skills/p-skill/SKILL.md")), text
    row = _locked(lifecycle_world)[_REQUIRED]
    assert row["depth"] == 2 and row.get("resolved_by"), row
    assert _REQUIRED not in (lifecycle_world.project / "apm.yml").read_text("utf-8")
    for argv in (["audit", "--ci"], ["audit", "--ci", "--no-fail-fast"]):
        audit = driver.run(lifecycle_world, argv)
        audit_text = _text(audit)
        assert audit.returncode == 0, audit_text
        assert _MISSING not in audit_text, audit_text
        assert "match no package" not in audit_text, audit_text
    frozen = driver.run(lifecycle_world, ["install", "--frozen"])
    assert frozen.returncode == 0, _text(frozen)
    assert _UNDECLARED not in _text(frozen), _text(frozen)
    converged = _project_files(lifecycle_world)
    again = driver.run(lifecycle_world, ["install"])
    assert again.returncode == 0, _text(again)
    assert _project_files(lifecycle_world) == converged, _text(again)


@pytest.mark.parametrize("entry", ["named", "mcp", "dry-run"])
def test_every_install_entry_accepts_a_transitive_required_package(lifecycle_world, entry) -> None:
    """A named install, ``install --mcp`` and ``--dry-run`` judge the same graph."""
    carrier = _carrier(lifecycle_world, "t-carrier", carries=True)
    if entry == "named":
        _gate_off(lifecycle_world)
        _require_policy(lifecycle_world, f"5991-{entry}")
        argv = ["install", carrier]
    else:
        _declare_only(lifecycle_world, carrier)
        seeded = driver.run(lifecycle_world, ["install"])
        assert seeded.returncode == 0, _text(seeded)
        _require_policy(lifecycle_world, f"5991-{entry}")
        argv = list(_INLINE) if entry == "mcp" else ["install", "--dry-run"]
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, argv)
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text and "Would be blocked" not in text, text
    if entry == "mcp":
        assert _configured(lifecycle_world, "p-inline"), text
    elif entry == "named":
        assert _locked(lifecycle_world)[_REQUIRED]["depth"] == 2, text
    else:
        assert _project_files(lifecycle_world) == before, text


@pytest.mark.parametrize("enforcement", ["block", "warn"])
def test_a_required_package_absent_from_the_whole_graph_still_fails(
    lifecycle_world, enforcement
) -> None:
    """No root reaches the required package: block refuses and writes nothing, warn
    installs with exactly one warning, and audit --ci fails naming it."""
    _declare_only(lifecycle_world, _carrier(lifecycle_world, "t-bare", carries=False))
    _require_policy(lifecycle_world, f"5991-absent-{enforcement}", enforcement)
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    lines = (result.stdout + result.stderr).splitlines()
    assert sum(_UNDECLARED in line for line in lines) == 1, text
    if enforcement == "block":
        assert result.returncode == 1, text
        assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in text, text
        assert _project_files(lifecycle_world) == before, text
        return
    assert result.returncode == 0, text
    assert any(lifecycle_world.project.rglob("skills/t-bare/SKILL.md")), text
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    audit_text = _text(audit)
    assert _REQUIRED in audit_text and _MISSING in audit_text, audit_text


def test_an_orphan_lock_row_does_not_satisfy_require(lifecycle_world) -> None:
    """A lock row for the required package that no declared root reaches never counts:
    audit --ci fails naming it, and install drops the orphan and refuses."""
    carrier = _carrier(lifecycle_world, "t-carrier", carries=True)
    bare = _carrier(lifecycle_world, "t-bare", carries=False)
    _declare_only(lifecycle_world, carrier)
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    assert _REQUIRED in _locked(lifecycle_world), _locked(lifecycle_world)
    _declare_only(lifecycle_world, bare)
    _require_policy(lifecycle_world, "5991-orphan")
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    audit_text = _text(audit)
    assert audit.returncode == 1, audit_text
    assert _REQUIRED in audit_text and _MISSING in audit_text, audit_text
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode == 1, text
    assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in text, text


def test_a_denied_carrier_of_a_required_package_still_fails_the_deny_check(
    lifecycle_world,
) -> None:
    """Deny precedence is unchanged: D carries the required package, so require passes,
    yet D is denied, audit --ci fails and no uninstall that drops require is advised."""
    carrier = _carrier(lifecycle_world, "t-carrier", carries=True)
    _declare_only(lifecycle_world, carrier)
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    _serve_policy(
        lifecycle_world,
        "policy-5991-uninstall",
        {
            "name": "u5991",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"deny": ["**/t-carrier"], "require": [_REQUIRED]},
        },
    )
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    text = _text(audit)
    assert audit.returncode == 1, text
    assert "dependency-denylist" in text and "t-carrier" in text, text
    assert _MISSING not in text, text
    assert "apm uninstall" not in text, text


@pytest.mark.parametrize(("pin", "passes"), [("v1.0.0", True), ("v9.9.9", False)])
def test_a_pinned_require_entry_judges_the_transitive_ref(lifecycle_world, pin, passes) -> None:
    """``require: [R#ref]`` met only transitively is judged on the locked ref of that node,
    under require_resolution exactly as a direct one (policy-wins blocks a mismatch)."""
    _declare_only(lifecycle_world, _carrier(lifecycle_world, "t-carrier", carries=True))
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    _serve_policy(
        lifecycle_world,
        f"policy-5991-pin-{passes}",
        {
            "name": "p5991",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {
                "require": [f"{_REQUIRED}#{pin}"],
                "require_resolution": "policy-wins",
            },
        },
    )
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    text = _text(audit)
    assert _MISSING not in text, text
    if passes:
        assert audit.returncode == 0, text
    else:
        assert audit.returncode == 1, text
        assert f"expected ref '{pin}', got 'v1.0.0'" in text, text


def test_a_required_package_reached_through_a_dev_root_counts_at_install(
    lifecycle_world,
) -> None:
    """A dev root's transitive required package satisfies install, exactly as a directly
    declared dev required package does (install judges production and dev roots)."""
    _gate_off(lifecycle_world)
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["devDependencies"] = {"apm": [_carrier(lifecycle_world, "t-dev", carries=True)]}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, "5991-dev")
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text, text
    assert _locked(lifecycle_world)[_REQUIRED]["depth"] == 2, text


def test_a_required_package_reached_through_a_replaced_source_counts(lifecycle_world) -> None:
    """Identity follows the ``replace:``-selected source: a declared package replaced by
    a carrier of the required package satisfies require at install and audit."""
    carrier = _carrier(lifecycle_world, "t-carrier", carries=True)
    _declare_only(lifecycle_world, "lifecycle/p-lsp#v1.0.0")
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["$schema"] = _REPLACE_SCHEMA
    data["replace"] = [
        {"for": {"git": "https://github.com/lifecycle/p-lsp.git"}, "with": {"path": carrier}}
    ]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, "5991-replace")
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text, text
    assert any(lifecycle_world.project.rglob("skills/p-skill/SKILL.md")), text
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    assert _MISSING not in _text(audit), _text(audit)
    mcp = driver.run(lifecycle_world, list(_INLINE))
    assert mcp.returncode == 0, _text(mcp)
    assert _UNDECLARED not in _text(mcp), _text(mcp)
    assert _configured(lifecycle_world, "p-inline"), _text(mcp)
    # R-I3-OWNER (c): install --mcp, install --frozen and audit --ci reach one verdict.
    frozen = driver.run(lifecycle_world, ["install", "--frozen"])
    strict = driver.run(lifecycle_world, ["audit", "--ci"])
    verdicts = [
        (run.returncode, _UNDECLARED in _text(run) or _MISSING in _text(run))
        for run in (mcp, frozen, strict)
    ]
    assert verdicts == [(0, False)] * 3, [_text(run) for run in (frozen, strict)]


def test_a_transitive_package_on_another_host_does_not_satisfy_require(lifecycle_world) -> None:
    """A require entry names one host: the same path brought in from github.com does not
    satisfy an entry for another host, and the wrong-host fix is named."""
    _declare_only(lifecycle_world, _carrier(lifecycle_world, "t-carrier", carries=True))
    _serve_policy(
        lifecycle_world,
        "policy-5991-host",
        {
            "name": "h5991",
            "version": "1.0",
            "enforcement": "block",
            "dependencies": {"require": ["gitlab.example.com/lifecycle/p-skill"]},
        },
    )
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode == 1, text
    assert "gitlab.example.com/lifecycle/p-skill" in text, text
    assert "not gitlab.example.com" in text, text
    assert _project_files(lifecycle_world) == before, text


def test_a_required_transitive_that_fails_to_fetch_fails_the_install(lifecycle_world) -> None:
    """Present means materialized: a required transitive whose fetch fails never leaves an
    install that exits 0."""
    factory = LocalPackageFactory(lifecycle_world.root / "r5991-broken")
    package = factory.create("t-broken", version="1.0.0", dependencies=[f"{_REQUIRED}#v9.9.9"])
    _skill(factory, package, "t-broken")
    _declare_only(lifecycle_world, str(package.root))
    _require_policy(lifecycle_world, "5991-broken")
    before = _project_files(lifecycle_world)
    result = driver.run(lifecycle_world, ["install"])
    text = _text(result)
    assert result.returncode != 0, text
    assert _project_files(lifecycle_world) == before, text


@pytest.mark.parametrize("argv", ["named", "plain", "update"])
def test_a_carrier_that_drops_the_required_package_is_refused(lifecycle_world, argv) -> None:
    """Carrier v1 brought the required package; v2 drops it. The install judges this
    run's resolution, not the lock rows v1 left: it refuses and writes nothing, and
    --frozen and audit --ci on that lock also refuse."""
    carrier = _carrier(lifecycle_world, "t-carrier", carries=True)
    _declare_only(lifecycle_world, carrier)
    _require_policy(lifecycle_world, f"5991-drop-{argv}")
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    assert _locked(lifecycle_world)[_REQUIRED]["depth"] == 2, _text(seeded)
    manifest = Path(carrier) / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["version"] = "2.0.0"
    data.pop("dependencies", None)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    before = _project_files(lifecycle_world)
    command = {"named": ["install", carrier], "plain": ["install"], "update": ["update", "--yes"]}[
        argv
    ]
    result = driver.run(lifecycle_world, command)
    text = _text(result)
    assert result.returncode == 1, text
    assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in text, text
    assert _project_files(lifecycle_world) == before, text
    for replay in (["install", "--frozen"], ["audit", "--ci"]):
        replayed = driver.run(lifecycle_world, replay)
        assert replayed.returncode != 0, _text(replayed)
        assert _project_files(lifecycle_world) == before, _text(replayed)


def test_a_selective_update_judges_the_whole_resolution(lifecycle_world) -> None:
    """``apm update <other>`` resolves only other's subtree for writing, yet require is
    met by the carrier's transitive package elsewhere in the graph."""
    carrier = _carrier(lifecycle_world, "t-carrier", carries=True)
    _declare_only(lifecycle_world, carrier, lifecycle_world.packages["p-lsp:git"].spec)
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    _require_policy(lifecycle_world, "5991-update")
    result = driver.run(lifecycle_world, ["update", "lifecycle/p-lsp"])
    text = _text(result)
    assert result.returncode == 0, text
    assert _UNDECLARED not in text, text
    assert _locked(lifecycle_world)[_REQUIRED]["depth"] == 2, text


@pytest.mark.parametrize("carrier", ["transitive", "direct"])
def test_uninstalling_the_only_carrier_matches_uninstalling_a_direct_required_package(
    lifecycle_world, carrier
) -> None:
    """AUD V2(b): removing the only carrier of the required package behaves exactly as
    removing a directly declared one does today, and is never silent: the next
    audit --ci fails naming the package until it is declared again."""
    root = (
        _carrier(lifecycle_world, "t-carrier", carries=True)
        if carrier == "transitive"
        else lifecycle_world.packages["p-skill:git"].spec
    )
    _declare_only(lifecycle_world, root)
    _require_policy(lifecycle_world, f"5991-uninstall-{carrier}")
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    assert _REQUIRED in _locked(lifecycle_world), _text(seeded)
    removed = driver.run(
        lifecycle_world, ["uninstall", root if carrier == "transitive" else _REQUIRED]
    )
    assert removed.returncode == 0, _text(removed)
    lock = lifecycle_world.project / "apm.lock.yaml"
    assert not lock.exists() or _REQUIRED not in _locked(lifecycle_world), _text(removed)
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    audit_text = _text(audit)
    assert audit.returncode == 1, audit_text
    assert _REQUIRED in audit_text and _MISSING in audit_text, audit_text


@pytest.mark.parametrize("shape", ["no-root-row", "root-row-without-commit"])
def test_a_child_row_under_an_undeployed_root_does_not_satisfy_require(
    lifecycle_world, shape
) -> None:
    """Fail closed: the lock keeps the required package's row under a github.com carrier,
    but the carrier has no row, or a row without a resolved commit (the pre-#5552 shape),
    so nothing proves the child was deployed. audit --ci and install --mcp refuse and
    write nothing; install --frozen writes nothing."""
    factory = LocalPackageFactory(lifecycle_world.root / "r5991-git")
    package = factory.create("t-gcarrier", version="1.0.0", dependencies=[f"{_REQUIRED}#v1.0.0"])
    _skill(factory, package, "t-gcarrier")
    lifecycle_world.services.publish("lifecycle/t-gcarrier", package.root)
    _declare_only(lifecycle_world, "lifecycle/t-gcarrier#v1.0.0")
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    lock_path = lifecycle_world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text("utf-8"))
    rows = lock["dependencies"]
    child = next(row for row in rows if str(row.get("repo_url")) == _REQUIRED)
    assert child["resolved_by"] == "lifecycle/t-gcarrier", child
    if shape == "no-root-row":
        lock["dependencies"] = [row for row in rows if row is child]
    else:
        root = next(row for row in rows if str(row.get("repo_url")) == "lifecycle/t-gcarrier")
        root.pop("resolved_commit")
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, f"5991-undeployed-{shape}")
    before = _project_files(lifecycle_world)
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    audit_text = _text(audit)
    assert audit.returncode == 1, audit_text
    assert _REQUIRED in audit_text and _MISSING in audit_text, audit_text
    mcp = driver.run(lifecycle_world, list(_INLINE))
    mcp_text = _text(mcp)
    assert mcp.returncode == 1, mcp_text
    assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in mcp_text, mcp_text
    assert _project_files(lifecycle_world) == before, mcp_text
    frozen = driver.run(lifecycle_world, ["install", "--frozen"])
    assert frozen.returncode != 0, _text(frozen)
    assert _project_files(lifecycle_world) == before, _text(frozen)


def test_a_legacy_lock_child_of_an_unreached_same_repo_parent_is_not_adopted(
    lifecycle_world,
) -> None:
    """Fail closed (Copilot #6018): a legacy lock records the required package at depth 3
    under ``resolved_by: lifecycle/t-gcarrier``; the only row of that path one level up is
    an unreached package of the same repository, so the declared depth-1 carrier does not
    adopt it. audit --ci names it missing and install --mcp refuses, writing nothing."""
    factory = LocalPackageFactory(lifecycle_world.root / "r6018-git")
    package = factory.create("t-gcarrier", version="1.0.0", dependencies=[f"{_REQUIRED}#v1.0.0"])
    _skill(factory, package, "t-gcarrier")
    lifecycle_world.services.publish("lifecycle/t-gcarrier", package.root)
    _declare_only(lifecycle_world, "lifecycle/t-gcarrier#v1.0.0")
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    lock_path = lifecycle_world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text("utf-8"))
    rows = lock["dependencies"]
    carrier = next(row for row in rows if str(row.get("repo_url")) == "lifecycle/t-gcarrier")
    child = next(row for row in rows if str(row.get("repo_url")) == _REQUIRED)
    assert "replacements" not in lock and child["resolved_by"] == "lifecycle/t-gcarrier", lock
    shadow = {
        "repo_url": "lifecycle/t-gcarrier",
        "virtual_path": "skills/t-gcarrier",
        "is_virtual": True,
        "resolved_commit": carrier["resolved_commit"],
        "depth": 2,
        "resolved_by": "lifecycle/gone",
        **{key: carrier[key] for key in ("host", "port") if key in carrier},
    }
    child["depth"] = 3
    rows.append(shadow)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    _require_policy(lifecycle_world, "6018-legacy-adoption")
    before = _project_files(lifecycle_world)
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    audit_text = _text(audit)
    assert audit.returncode == 1, audit_text
    assert _REQUIRED in audit_text and _MISSING in audit_text, audit_text
    mcp = driver.run(lifecycle_world, list(_INLINE))
    mcp_text = _text(mcp)
    assert mcp.returncode == 1, mcp_text
    assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in mcp_text, mcp_text
    assert _project_files(lifecycle_world) == before, mcp_text


@pytest.mark.parametrize("carrier", ["root", "transitive"])
def test_a_fresh_checkout_audit_judges_require_without_installed_packages(
    lifecycle_world, carrier
) -> None:
    """``apm audit --ci`` on a fresh checkout (lock committed, no apm_modules): the lock is
    the evidence, so a required package apm.yml declares, or one a declared carrier
    brings in, satisfies require; no new failure appears before the first install."""
    import shutil

    if carrier == "root":
        _declare_only(lifecycle_world, lifecycle_world.packages["p-skill:git"].spec)
    else:
        _declare_only(lifecycle_world, _carrier(lifecycle_world, "t-carrier", carries=True))
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    shutil.rmtree(lifecycle_world.project / "apm_modules")
    _require_policy(lifecycle_world, f"6018-fresh-{carrier}")
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    text = _text(audit)
    rows = [line for line in audit.stdout.splitlines() if "| required-packages " in line]
    assert len(rows) == 1, audit.stdout
    assert "[+]" in rows[0], rows[0]
    assert _MISSING not in text, text


def test_a_fresh_checkout_without_the_transitive_outputs_converges_with_apm_install(
    lifecycle_world,
) -> None:
    """Known limit (#6018): when a transitive required package's deployed outputs are not
    committed (gitignored), a fresh checkout has no evidence it was deployed, so audit
    --ci reports it missing; the remedy, apm install then apm audit --ci, converges."""
    import shutil

    _declare_only(lifecycle_world, _carrier(lifecycle_world, "t-carrier", carries=True))
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    row = _locked(lifecycle_world)[_REQUIRED]
    assert row.get("deployed_files"), row
    shutil.rmtree(lifecycle_world.project / "apm_modules")
    for rel in row["deployed_files"]:
        target = lifecycle_world.project / rel
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    _require_policy(lifecycle_world, "6018-gitignored")
    fresh = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    fresh_rows = [line for line in fresh.stdout.splitlines() if "| required-packages " in line]
    assert len(fresh_rows) == 1 and "[x]" in fresh_rows[0], fresh.stdout
    assert _REQUIRED in _text(fresh), _text(fresh)
    remedy = driver.run(lifecycle_world, ["install"])
    assert remedy.returncode == 0, _text(remedy)
    after = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    after_rows = [line for line in after.stdout.splitlines() if "| required-packages " in line]
    assert len(after_rows) == 1 and "[+]" in after_rows[0], after.stdout
    assert _MISSING not in _text(after), _text(after)


# -- R-WIDENED-GATE: install --mcp needs deployment evidence for require (#6018) ------
# v0.40.1 refused install --mcp in each of these projects: its gate counted only the
# declared production dependencies. The graph-wide require (#6011) must not admit a lock
# row with no deployment evidence, nor a root reached only through devDependencies,
# which audit --ci also refuses. Each shape is judged with apm_modules installed and on
# a fresh checkout (apm_modules absent, the lock is the only evidence). install
# --frozen on the dev-only shape is a tracked, pre-existing gap (#5991 comment
# 7641928892) and is not judged here.

_GCARRIER = "lifecycle/t-gcarrier"


def _row_of(rows: list[dict], repo: str) -> dict:
    return next(row for row in rows if str(row.get("repo_url")) == repo)


def _forged_child_row(rows: list[dict], world) -> None:
    root = _row_of(rows, _GCARRIER)
    rows.append(
        {
            "repo_url": _REQUIRED,
            "resolved_ref": "v1.0.0",
            "resolved_commit": root["resolved_commit"],
            "depth": 2,
            "resolved_by": _GCARRIER,
            "package_type": "apm_package",
        }
    )


def _forged_child_with_borrowed_files(rows: list[dict], world) -> None:
    """The forged child claims the files the carrier deployed."""
    _forged_child_row(rows, world)
    root = _row_of(rows, _GCARRIER)
    rows[-1]["deployed_files"] = list(root["deployed_files"])
    rows[-1]["deployed_file_hashes"] = dict(root.get("deployed_file_hashes") or {})


def _proxy_root_row(rows: list[dict], world) -> None:
    root = _row_of(rows, _GCARRIER)
    root.pop("resolved_commit", None)
    root["registry_prefix"] = "artifactory/github"
    root["content_hash"] = "sha256:" + "0" * 64


def _dev_only_root(rows: list[dict], world) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["devDependencies"] = {"apm": data["dependencies"]["apm"]}
    data["dependencies"]["apm"] = []
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


_NO_EVIDENCE = {
    # shape: (carrier brings the required package, tamper, judge install --frozen)
    "forged-child-row": (False, _forged_child_row, True),
    "forged-child-row-borrowed-files": (False, _forged_child_with_borrowed_files, True),
    "proxy-root-row": (True, _proxy_root_row, True),
    "dev-dependencies-only": (True, _dev_only_root, False),
}


def _seed_carrier(world, label: str, *, carries: bool) -> None:
    factory = LocalPackageFactory(world.root / f"r6018-{label}")
    package = factory.create(
        "t-gcarrier", version="1.0.0", dependencies=[f"{_REQUIRED}#v1.0.0"] if carries else []
    )
    _skill(factory, package, "t-gcarrier")
    world.services.publish(_GCARRIER, package.root)
    _declare_only(world, f"{_GCARRIER}#v1.0.0")


def _tamper_lock(world, tamper, *, fresh: bool) -> None:
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text("utf-8"))
    tamper(lock["dependencies"], world)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    if fresh:
        shutil.rmtree(world.project / "apm_modules")


@pytest.mark.parametrize("state", ["installed", "fresh"])
@pytest.mark.parametrize("shape", sorted(_NO_EVIDENCE))
def test_install_mcp_refuses_require_without_deployment_evidence(
    lifecycle_world, shape, state
) -> None:
    """Restores v0.40.1: install --mcp refuses with the require violation and writes
    nothing when the required package has no deployment evidence (a forged child row
    under the carrier's commit, with or without the carrier's files, or a proxy root row
    with no commit) or is reached only through devDependencies; audit --ci refuses the
    same project."""
    carries, tamper, judge_frozen = _NO_EVIDENCE[shape]
    _seed_carrier(lifecycle_world, f"{shape}-{state}", carries=carries)
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    _tamper_lock(lifecycle_world, tamper, fresh=state == "fresh")
    _require_policy(lifecycle_world, f"6018-evidence-{shape}-{state}")
    before = _project_files(lifecycle_world)
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    assert audit.returncode == 1, _text(audit)
    mcp = driver.run(lifecycle_world, list(_INLINE))
    mcp_text = _text(mcp)
    assert mcp.returncode == 1, mcp_text
    assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in mcp_text, mcp_text
    assert not _configured(lifecycle_world, "p-inline"), mcp_text
    assert _project_files(lifecycle_world) == before, mcp_text
    if judge_frozen and state == "installed":
        frozen = driver.run(lifecycle_world, ["install", "--frozen"])
        assert frozen.returncode != 0, _text(frozen)
        assert _project_files(lifecycle_world) == before, _text(frozen)


# -- R-FRESH-EVIDENCE: on a fresh checkout a transitive row counts only through its own,
# contained, present deployed_files (#6018). The carrier really brings the required
# package; only the child row's deployed_files are changed, then apm_modules is removed.

_CHILD_SKILL = ".agents/skills/p-skill/SKILL.md"


def _outside_copy(world) -> Path:
    """A copy of the child's deployed skill outside the project."""
    outside = world.project.parent / "outside-6018" / "p-skill"
    outside.mkdir(parents=True, exist_ok=True)
    shutil.copy2(world.project / _CHILD_SKILL, outside / "SKILL.md")
    return outside


def _claim(paths):
    def tamper(rows: list[dict], world) -> None:
        child = _row_of(rows, _REQUIRED)
        child["deployed_files"] = paths(world) if callable(paths) else list(paths)
        child.pop("deployed_file_hashes", None)

    return tamper


def _no_deployed_files_field(rows: list[dict], world) -> None:
    child = _row_of(rows, _REQUIRED)
    child.pop("deployed_files", None)
    child.pop("deployed_file_hashes", None)


def _absolute_path(world) -> list[str]:
    return [str((world.project / _CHILD_SKILL).resolve())]


def _dotdot_path(world) -> list[str]:
    _outside_copy(world)
    return ["../outside-6018/p-skill/SKILL.md"]


def _symlinked_file(world) -> list[str]:
    outside = _outside_copy(world)
    target = world.project / _CHILD_SKILL
    target.unlink()
    target.symlink_to(outside / "SKILL.md")
    return [_CHILD_SKILL]


def _symlinked_parent(world) -> list[str]:
    outside = _outside_copy(world)
    folder = world.project / ".agents" / "skills" / "p-skill"
    shutil.rmtree(folder)
    folder.symlink_to(outside, target_is_directory=True)
    return [_CHILD_SKILL]


def _claimed_by_two_rows(rows: list[dict], world) -> None:
    """The carrier's skill file is claimed by the carrier and by the child."""
    carrier = _row_of(rows, _GCARRIER)
    child = _row_of(rows, _REQUIRED)
    child["deployed_files"] = [".agents/skills/t-gcarrier/SKILL.md"]
    child.pop("deployed_file_hashes", None)
    assert ".agents/skills/t-gcarrier/SKILL.md" in carrier["deployed_files"], carrier


_FRESH_REFUSED = {
    "empty-deployed-files": _claim([]),
    "no-deployed-files-field": _no_deployed_files_field,
    "absolute-path": _claim(_absolute_path),
    "dotdot-path": _claim(_dotdot_path),
    "symlink-escaping-project": _claim(_symlinked_file),
    "symlinked-parent-dir": _claim(_symlinked_parent),
    "path-claimed-by-two-rows": _claimed_by_two_rows,
}


@pytest.mark.parametrize("shape", sorted(_FRESH_REFUSED))
def test_a_fresh_transitive_row_without_its_own_contained_files_does_not_satisfy_require(
    lifecycle_world, shape
) -> None:
    """Fail closed on a fresh checkout: an empty or missing deployed_files, a path outside
    the project (absolute, ``..``, an escaping symlink or a symlinked parent folder), or
    a path another row also claims is no evidence. install --mcp refuses with the require
    violation and writes nothing; audit --ci refuses the same project."""
    _seed_carrier(lifecycle_world, f"fresh-{shape}", carries=True)
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    _tamper_lock(lifecycle_world, _FRESH_REFUSED[shape], fresh=True)
    _require_policy(lifecycle_world, f"6018-fresh-{shape}")
    before = _project_files(lifecycle_world)
    audit = driver.run(lifecycle_world, ["audit", "--ci", "--no-fail-fast"])
    assert audit.returncode == 1, _text(audit)
    mcp = driver.run(lifecycle_world, list(_INLINE))
    mcp_text = _text(mcp)
    assert mcp.returncode == 1, mcp_text
    assert f"Policy violation: {_REQUIRED} -- {_UNDECLARED}" in mcp_text, mcp_text
    assert not _configured(lifecycle_world, "p-inline"), mcp_text
    assert _project_files(lifecycle_world) == before, mcp_text


@pytest.mark.parametrize("satisfied_by", ["transitive", "root"])
def test_require_is_satisfied_on_a_fresh_checkout_with_committed_outputs(
    lifecycle_world, satisfied_by
) -> None:
    """Control: on a fresh checkout (apm_modules absent, deployed outputs committed) a
    real transitive row with its own present files satisfies require, and so does a
    directly declared required package, as in v0.40.1. install --mcp configures the
    server and leaves every deployed output byte-identical."""
    if satisfied_by == "transitive":
        _seed_carrier(lifecycle_world, "fresh-control", carries=True)
    else:
        _declare_only(lifecycle_world, lifecycle_world.packages["p-skill:git"].spec)
    seeded = driver.run(lifecycle_world, ["install"])
    assert seeded.returncode == 0, _text(seeded)
    shutil.rmtree(lifecycle_world.project / "apm_modules")
    _require_policy(lifecycle_world, f"6018-fresh-control-{satisfied_by}")
    skill = lifecycle_world.project / _CHILD_SKILL
    skill_bytes = skill.read_bytes()
    mcp = driver.run(lifecycle_world, list(_INLINE))
    mcp_text = _text(mcp)
    assert mcp.returncode == 0, mcp_text
    assert _UNDECLARED not in mcp_text, mcp_text
    assert _configured(lifecycle_world, "p-inline"), mcp_text
    assert skill.read_bytes() == skill_bytes, mcp_text


# -- #8014: the "Updated apm.yml" line waits for the policy verdict -----------------

_UPDATED = "Updated apm.yml with 1 new package(s)"


def _publish_skill(world, spec: str) -> None:
    """Serve *spec* (``owner/repo``) as a remote package with one skill."""
    name = spec.partition("/")[2]
    factory = LocalPackageFactory(world.root / "g8014")
    package = factory.create(name, version="1.0.0")
    _skill(factory, package, name)
    world.services.publish(spec, package.root, tag=None)


@pytest.mark.parametrize(
    "restriction",
    [
        pytest.param({"dependencies": {"deny": ["g8014/denied"]}}, id="dependency-denylist"),
        pytest.param({"compilation": {"target": {"allow": ["windsurf"]}}}, id="target-allowlist"),
    ],
)
def test_a_policy_blocked_add_never_says_apm_yml_was_updated(lifecycle_world, restriction) -> None:
    """The refused add leaves apm.yml byte-equal and claims no update (#8014)."""
    world = lifecycle_world
    _publish_skill(world, "g8014/denied")
    _serve_policy(
        world,
        "policy-g8014",
        {"name": "g8014", "version": "1.0", "enforcement": "block", **restriction},
    )
    manifest = world.project / "apm.yml"
    before = manifest.read_bytes()

    result = driver.run(world, ["install", "g8014/denied"])

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "blocked by org policy" in output.lower(), output
    assert "Updated apm.yml" not in output, output
    assert manifest.read_bytes() == before
    assert output.isascii(), output


def test_an_add_refused_for_its_mcp_server_never_says_apm_yml_was_updated(lifecycle_world) -> None:
    """The MCP policy check runs after the packages deploy; the line waits for it too (#8014)."""
    world = lifecycle_world
    parent, child, _name = _author(world, "registry")
    before = (world.project / "apm.yml").read_bytes()

    result = _install_under_policy(world, "registry", parent, child, trust_transitive=False)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "trust_transitive" in output, output
    assert "Updated apm.yml" not in output, output
    assert (world.project / "apm.yml").read_bytes() == before


def test_an_add_that_fails_never_says_apm_yml_was_updated(lifecycle_world) -> None:
    """A plugin with a missing component path fails the add; only the restore shows (#8014)."""
    world = lifecycle_world
    plugin = world.root / "g8014" / "broken-paths"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "broken-paths", "version": "1.0.0", "commands": ["./missing-commands/"]}\n',
        encoding="utf-8",
    )
    world.services.publish("g8014/broken-paths", plugin, tag=None)
    manifest = world.project / "apm.yml"
    before = manifest.read_bytes()

    result = driver.run(world, ["install", "g8014/broken-paths"])

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "missing-commands" in output, output
    assert "Updated apm.yml" not in output, output
    assert "apm.yml restored to its previous state." in output, output
    assert manifest.read_bytes() == before


@pytest.mark.parametrize("with_policy", [True, False], ids=["policy", "no-policy"])
def test_an_allowed_add_says_once_that_apm_yml_was_updated(lifecycle_world, with_policy) -> None:
    """Control: an add nothing refuses still reports the update, once (#8014)."""
    world = lifecycle_world
    _publish_skill(world, "g8014/allowed")
    if with_policy:
        _serve_policy(
            world,
            "policy-g8014",
            {
                "name": "g8014",
                "version": "1.0",
                "enforcement": "block",
                "dependencies": {"deny": ["g8014/denied"]},
            },
        )

    result = driver.run(world, ["install", "g8014/allowed"])

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.count(_UPDATED) == 1, output
    assert "g8014/allowed" in (world.project / "apm.yml").read_text(encoding="utf-8")
    assert output.isascii(), output
