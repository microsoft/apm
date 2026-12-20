"""``apm audit --ci`` remedies that name the user's real next step (#7230, #7234).

PROMISE: P-INV-I8 -- after ``apm compile --single-agents`` the ``agents-md-current``
finding names the persistent ``compilation: {strategy: single-file}`` setting, never
``apm compile`` (which would replace the single-file AGENTS.md), and following it
makes ``audit --ci`` pass; the detection keys on the root AGENTS.md (a stale nested
one stays its own drift line), sees the Spec Kit constitution the CLI writes, and
never offers the setting where the effective policy enforces another strategy; a
stale default compile keeps main's ``apm compile`` remedy byte for byte, and
``apm compile --check`` (which resolves no policy) keeps main's output byte for
byte (source: #7230 scope record 7882628423, QL ruling A).
PROMISE: P-INV-I8 -- ``apm audit --ci`` from the home directory after ``install -g``
says it audits a project and does not cover user-scope installs, with the same exit
code as before and no ``apm init`` suggestion, whether APM_HOME is inside HOME or
not; a non-home folder keeps main's advice byte for byte (source: #7234 scope record
7883083282).

CELL: OP=audit GATE=ci SCOPE=project|home APM_HOME=in-home|outside TGT=codex
POLICY=allow|admin-file|enforce-distributed COMPILE=default|single-file
CONSTITUTION=with|without NESTED=current|stale.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import Scenario
from tests.lifecycle.world import apm_home_outside_home, use_policy
from tests.lifecycle.world.services import policy_documents

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I8"),
]

_PACKAGE = "p-skill"
_ADMIN_ENV = "APM_TEST_ADMIN_POLICY_FILE"
_SETTING = (
    "AGENTS.md holds a single-file compile, which the default compile replaces."
    " To keep it, set 'compilation: {strategy: single-file}' in apm.yml."
)
# main's agents-md-current finding, byte for byte (the control).
_COMPILE_ROW = {
    "name": "agents-md-current",
    "passed": False,
    "message": "AGENTS.md is out of date with its sources. Run 'apm compile' to update AGENTS.md.",
    "details": ["AGENTS.md is out of date"],
    "remediation": {
        "id": "root-context-compile",
        "command": "apm compile",
        "fixes": "update AGENTS.md",
    },
    "remediations": [
        {"id": "root-context-compile", "command": "apm compile", "fixes": "update AGENTS.md"}
    ],
}
# main's manifest-missing finding outside the home directory, byte for byte.
_DELETED_MANIFEST_ROW = {
    "name": "manifest-missing",
    "passed": False,
    "message": (
        "apm.yml is missing but APM artifacts (.apm/ or apm.lock.yaml or apm.lock) were"
        " found -- this may indicate a deleted manifest. Run 'apm init --yes' to create"
        " apm.yml."
    ),
    "details": [],
    "remediation": {
        "id": "project-manifest-missing",
        "command": "apm init --yes",
        "fixes": "create apm.yml",
    },
    "remediations": [
        {"id": "project-manifest-missing", "command": "apm init --yes", "fixes": "create apm.yml"}
    ],
}
_ENFORCE_DISTRIBUTED = {
    "name": "enforce-distributed",
    "version": "1.0",
    "enforcement": "block",
    "compilation": {"strategy": {"enforce": "distributed"}},
}
_HOME_ROW = {
    "name": "manifest-missing",
    "passed": False,
    "message": (
        "No apm.yml in your home folder -- this audit checks a project and does not cover"
        " user-scope installs. Run 'apm audit --ci' from the project root that contains"
        " apm.yml (APM does not search parent directories)."
    ),
    "details": [],
}


def _admin_policy(world, document: dict) -> None:
    """An admin policy file that governs user-scope and project commands alike."""
    path = world.root / "admin" / "admin-policy.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    world.env[_ADMIN_ENV] = str(path)


def _compiled_project(world) -> Scenario:
    """A codex project with a root and a nested instruction, installed with policy on."""
    use_policy(world, "allow")
    scenario = Scenario(
        world, [_PACKAGE], kinds={_PACKAGE: ("skill",)}, targets=("codex",), policy="allow"
    )
    project = world.project
    (project / "src" / "api").mkdir(parents=True)
    (project / "src" / "api" / "app.py").write_text("x = 1\n", encoding="ascii")
    rules = project / ".apm" / "instructions"
    rules.mkdir(parents=True)
    for name, applies in (("root", "**"), ("api", "src/api/**")):
        (rules / f"{name}.instructions.md").write_text(
            f"---\ndescription: {name}\napplyTo: '{applies}'\n---\n\nRule {name}.\n",
            encoding="ascii",
        )
    scenario.run(f"install {_PACKAGE}")
    return scenario


def _set_single_file(world) -> None:
    """The setting the remedy names, as a user adds it to apm.yml."""
    manifest = world.project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "compilation:\n  strategy: single-file\n",
        encoding="utf-8",
    )


def _row(output: str, name: str) -> dict | None:
    """The *name* check of an ``audit --ci -f json`` report."""
    return next((c for c in json.loads(output)["checks"] if c["name"] == name), None)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _flat(output: str) -> str:
    """The report text with its table borders and wrapping removed."""
    return " ".join(part.strip(" |") for part in output.split())


# -- #7230 ---------------------------------------------------------------------


@pytest.mark.parametrize("constitution", ["without", "with"])
def test_audit_names_the_single_file_setting_after_a_single_file_compile(
    lifecycle_world, constitution
):
    if constitution == "with":
        memory = lifecycle_world.project / ".specify" / "memory"
        memory.mkdir(parents=True)
        (memory / "constitution.md").write_text("# Constitution\n\nBe kind.\n", encoding="ascii")
    scenario = _compiled_project(lifecycle_world)
    scenario.run("compile --single-agents")
    if constitution == "with":
        agents_md = (lifecycle_world.project / "AGENTS.md").read_text(encoding="utf-8")
        assert "Be kind." in agents_md, agents_md

    audited = scenario.run("audit --ci -f json", read_only=True, exit=1)

    assert _row(audited.result.stdout, "agents-md-current") == {
        "name": "agents-md-current",
        "passed": False,
        "message": _SETTING,
        "details": ["AGENTS.md is out of date"],
    }, audited.result.stdout
    # The printed remedy, executed: the setting keeps the single-file AGENTS.md current.
    _set_single_file(lifecycle_world)
    passed = scenario.run("audit --ci", read_only=True, exit=0)
    assert "agents-md-current" in _flat(passed.output), passed.output
    scenario.finish()


def test_a_stale_nested_agents_md_does_not_veto_a_single_file_root(lifecycle_world):
    """The root decides; the stale nested file from an earlier compile is its own line."""
    scenario = _compiled_project(lifecycle_world)
    scenario.run("compile")
    nested = lifecycle_world.project / "src" / "api" / "AGENTS.md"
    assert nested.is_file()
    rule = lifecycle_world.project / ".apm" / "instructions" / "api.instructions.md"
    rule.write_text(rule.read_text(encoding="ascii") + "More.\n", encoding="ascii")
    scenario.run("compile --single-agents")

    audited = scenario.run("audit --ci -f json", read_only=True, exit=1)

    assert _row(audited.result.stdout, "agents-md-current") == {
        "name": "agents-md-current",
        "passed": False,
        "message": _SETTING,
        "details": ["AGENTS.md is out of date", "src/api/AGENTS.md is out of date"],
    }, audited.result.stdout
    # The printed remedy, executed.
    _set_single_file(lifecycle_world)
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


def test_a_stale_default_compile_keeps_the_compile_remedy(lifecycle_world):
    """Control: a default AGENTS.md gone stale prints main's finding, byte for byte."""
    scenario = _compiled_project(lifecycle_world)
    scenario.run("compile")
    rule = lifecycle_world.project / ".apm" / "instructions" / "root.instructions.md"
    rule.write_text(rule.read_text(encoding="ascii") + "More.\n", encoding="ascii")

    audited = scenario.run("audit --ci -f json", read_only=True, exit=1)

    assert _row(audited.result.stdout, "agents-md-current") == _COMPILE_ROW, audited.output
    # The printed remedy, executed.
    scenario.run("compile")
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


def test_a_policy_enforcing_distributed_keeps_the_compile_remedy(lifecycle_world):
    """Under a blocking policy that enforces the distributed strategy, the setting would
    fail compilation-strategy, so the finding keeps main's remedy, which converges."""
    scenario = _compiled_project(lifecycle_world)
    _admin_policy(lifecycle_world, _ENFORCE_DISTRIBUTED)
    scenario.run("compile --single-agents")

    audited = scenario.run("audit --ci --no-fail-fast -f json", read_only=True, exit=1)

    report = json.loads(audited.result.stdout)
    assert report["policy"]["enforced"] is True, audited.result.stdout
    assert _row(audited.result.stdout, "compilation-strategy")["passed"] is True
    assert _row(audited.result.stdout, "agents-md-current") == _COMPILE_ROW, audited.output
    # The printed remedy, executed.
    scenario.run("compile")
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


# main's ``apm compile --check`` output for a stale root AGENTS.md (the control).
_COMPILE_CHECK_STDOUT = (
    "[i] AGENTS.md is out of date with its sources. Run 'apm compile' to update AGENTS.md.\n"
)
_COMPILE_CHECK_STDERR = "[x] AGENTS.md is out of date\n"


@pytest.mark.parametrize("policy", ["allow", "enforce-distributed"])
def test_compile_check_keeps_main_output_after_a_single_file_compile(lifecycle_world, policy):
    """Control: ``apm compile --check`` resolves no org policy, so after a single-file
    compile it prints main's lines byte for byte, with or without a strategy policy."""
    scenario = _compiled_project(lifecycle_world)
    if policy == "enforce-distributed":
        _admin_policy(lifecycle_world, _ENFORCE_DISTRIBUTED)
    scenario.run("compile --single-agents")

    checked = scenario.run("compile --check", read_only=True, exit=1)

    assert checked.result.stdout == _COMPILE_CHECK_STDOUT, checked.result.stdout
    assert checked.result.stderr == _COMPILE_CHECK_STDERR, checked.result.stderr
    # The printed remedy, executed.
    scenario.run("compile")
    scenario.run("compile --check", read_only=True, exit=0)
    scenario.finish()


# -- #7234 ---------------------------------------------------------------------


@pytest.mark.parametrize("apm_home", ["in-home", "outside-home"])
def test_audit_in_the_home_folder_after_a_user_install_names_project_scope(
    lifecycle_world, apm_home
):
    world = lifecycle_world if apm_home == "in-home" else apm_home_outside_home(lifecycle_world)
    _admin_policy(world, policy_documents()["deny-pkg"])
    user = Scenario(world, [_PACKAGE], kinds={_PACKAGE: ("skill",)}, scope="user")
    user.run(f"install {_PACKAGE}")
    user.finish()
    assert (world.apm_home / "apm.lock.yaml").is_file()
    at_home = replace(world, project=world.home)
    before = (_tree(world.home), _tree(world.apm_home))

    # Exit 1 as on main: a CI gate run where there is no project audits nothing (audit.md).
    audited = driver.run(at_home, "audit --ci")
    reported = driver.run(at_home, "audit --ci --no-fail-fast -f json")

    output = audited.stdout + audited.stderr
    assert audited.returncode == 1, output
    assert "apm init" not in _flat(output), output
    assert "does not cover user-scope installs" in _flat(output), output
    assert reported.returncode == 1, reported.stdout + reported.stderr
    assert _row(reported.stdout, "manifest-missing") == _HOME_ROW, reported.stdout
    policy = json.loads(reported.stdout)["policy"]
    assert policy["enforced"] is True and policy["enforcement"] == "block", policy
    assert (_tree(world.home), _tree(world.apm_home)) == before  # read-only (I5)

    # The printed hint, executed: from a project root that holds apm.yml, audit passes.
    use_policy(world, "allow")
    project = Scenario(
        world, [_PACKAGE], kinds={_PACKAGE: ("skill",)}, targets=("codex",), policy="allow"
    )
    project.run(f"install {_PACKAGE}")
    project.run("audit --ci", read_only=True, exit=0)
    project.finish()


def test_a_folder_with_apm_artifacts_and_no_manifest_keeps_the_init_advice(lifecycle_world):
    """Control: outside the home directory, .apm/ without apm.yml keeps main's finding."""
    _admin_policy(lifecycle_world, policy_documents()["deny-pkg"])
    checkout = lifecycle_world.root / "checkout"
    (checkout / ".apm").mkdir(parents=True)
    there = replace(lifecycle_world, project=checkout)

    audited = driver.run(there, "audit --ci -f json")

    assert audited.returncode == 1, audited.stdout + audited.stderr
    assert _row(audited.stdout, "manifest-missing") == _DELETED_MANIFEST_ROW, audited.stdout
    # The printed hint, executed: init creates apm.yml and the audit then passes.
    initialized = driver.run(there, "init --yes")
    assert initialized.returncode == 0, initialized.stdout + initialized.stderr
    assert (checkout / "apm.yml").is_file()
    passed = driver.run(there, "audit --ci")
    assert passed.returncode == 0, passed.stdout + passed.stderr
