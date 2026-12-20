"""``apm audit --ci`` remedies that name the user's real next step (#7230, #7234).

PROMISE: P-INV-I8 -- after ``apm compile --single-agents`` the ``agents-md-current``
finding names the persistent ``compilation: {strategy: single-file}`` setting, never
``apm compile`` (which would replace the single-file AGENTS.md), and following it
makes ``audit --ci`` pass; a stale default compile keeps its ``apm compile`` remedy
(source: #7230 scope record).
PROMISE: P-INV-I8 -- ``apm audit --ci`` from the home folder after ``install -g``
says it audits a project and does not cover user-scope installs, with the same exit
code as before and no ``apm init`` suggestion (source: #7234 scope record).

CELL: OP=audit GATE=ci SCOPE=project|home TGT=codex POLICY=allow.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import Scenario
from tests.lifecycle.world import use_policy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I8"),
]

_PACKAGE = "p-skill"
_SETTING = "To keep it, set 'compilation: {strategy: single-file}' in apm.yml."
_COMPILE_REMEDY = (
    "AGENTS.md is out of date with its sources. Run 'apm compile' to update AGENTS.md."
)
_INIT = "apm init"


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


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _flat(output: str) -> str:
    """The report text with its table borders and wrapping removed."""
    return " ".join(part.strip(" |") for part in output.split())


def test_audit_names_the_single_file_setting_after_a_single_file_compile(lifecycle_world):
    scenario = _compiled_project(lifecycle_world)
    scenario.run("compile --single-agents")

    audited = scenario.run("audit --ci", read_only=True, exit=1)

    said = _flat(audited.output)
    assert "agents-md-current" in said and _flat(_SETTING) in said, audited.output
    assert "apm compile" not in said, audited.output
    # The printed remedy, executed: the setting keeps the single-file AGENTS.md current.
    manifest = lifecycle_world.project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "compilation:\n  strategy: single-file\n",
        encoding="utf-8",
    )
    passed = scenario.run("audit --ci", read_only=True, exit=0)
    assert "agents-md-current" in _flat(passed.output), passed.output
    scenario.finish()


def test_a_stale_default_compile_keeps_the_compile_remedy(lifecycle_world):
    """Control: a default AGENTS.md gone stale still prints main's remedy, byte for byte."""
    scenario = _compiled_project(lifecycle_world)
    scenario.run("compile")
    rule = lifecycle_world.project / ".apm" / "instructions" / "root.instructions.md"
    rule.write_text(rule.read_text(encoding="ascii") + "More.\n", encoding="ascii")

    audited = scenario.run("audit --ci", read_only=True, exit=1)

    said = _flat(audited.output)
    assert _flat(_COMPILE_REMEDY) in said, audited.output
    assert "single-file" not in said, audited.output
    # The printed remedy, executed.
    scenario.run("compile")
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


def test_audit_in_the_home_folder_after_a_user_install_names_project_scope(lifecycle_world):
    user = Scenario(lifecycle_world, [_PACKAGE], kinds={_PACKAGE: ("skill",)}, scope="user")
    user.run(f"install {_PACKAGE}")
    user.finish()
    at_home = replace(lifecycle_world, project=lifecycle_world.home)
    before = _tree(lifecycle_world.home)

    # Exit 1 as before: a CI gate run where there is no project audits nothing (audit.md).
    audited = driver.run(at_home, "audit --ci")

    output = audited.stdout + audited.stderr
    said = _flat(output)
    assert audited.returncode == 1, output
    assert "does not cover user-scope installs" in said, output
    assert _INIT not in said, output
    assert _tree(lifecycle_world.home) == before  # read-only (I5), HOME and APM_HOME alike
