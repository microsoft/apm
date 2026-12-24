"""Upgrade from 1.0.0: a skill whose frontmatter declares hooks becomes a hooks item.

1.0.0 deployed such a skill whatever the executables gate said. After the
upgrade, with the gate on:

* a package approved on 1.0.0 with item pins (``apm approve``) keeps deploying
  the hook files it pinned; only the hooked skill, which no pin names, is
  parked and named with the approve remedy, and ``apm approve`` deploys it;
* a package approved without item pins (``hooks: true``) keeps deploying the
  hooked skill.
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration.test_skill_frontmatter_hooks_gate_lifecycle import _HOOKED, _PLAIN
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine
from tests.lifecycle.world.builder import WORLD_COLUMNS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

PREVIOUS = "1.0.0"
_SCRIPT = "guard.sh"


def _package(root: Path) -> None:
    hooks = root / ".apm" / "hooks"
    (hooks / "scripts").mkdir(parents=True)
    document = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": f"bash ./scripts/{_SCRIPT}"}],
                }
            ]
        }
    }
    (hooks / "guard.json").write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
    (hooks / "scripts" / _SCRIPT).write_text("#!/bin/bash\necho guard\n", encoding="ascii")
    for name, text in (("hooked", _HOOKED), ("plain", _PLAIN)):
        (root / ".apm" / "skills" / name).mkdir(parents=True)
        (root / ".apm" / "skills" / name / "SKILL.md").write_text(text, encoding="ascii")
    dump_yaml({"name": "skilled", "version": "1.0.0"}, root / "apm.yml")


def _claude_commands(project: Path) -> list[str]:
    data = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
    return [
        handler.get("command", "")
        for groups in data.get("hooks", {}).values()
        for group in groups
        for handler in group.get("hooks", [])
    ]


@pytest.mark.parametrize("pins", [True, False], ids=["item-pins", "type-grant"])
def test_a_package_approved_on_1_0_0_keeps_its_hooks_and_gates_only_the_hooked_skill(
    tmp_path: Path, pins: bool
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": str(WORLD_COLUMNS)})
    package = isolated.work_root / "skilled"
    _package(package)
    project = isolated.work_root / "consumer"
    project.mkdir()
    manifest = {
        "name": "consumer",
        "version": "0.1.0",
        "targets": ["claude"],
        "dependencies": {"apm": [str(package)]},
        "executables": {} if pins else {"allow": {str(package): {"hooks": True}}},
    }
    dump_yaml(manifest, project / "apm.yml")
    hooked = project / ".claude" / "skills" / "hooked" / "SKILL.md"
    plain = project / ".claude" / "skills" / "plain" / "SKILL.md"

    def run(engine, *args: str) -> str:
        result = ApmLifecycleRunner(engine.command, timeout_seconds=300).run(
            args, cwd=project, env=env
        )
        output = result.stdout + result.stderr
        assert result.returncode == 0, f"{engine.label}: apm {' '.join(args)}\n{output}"
        return " ".join(output.split())

    previous, candidate = producer_engine(PREVIOUS), candidate_engine()
    run(previous, "install", "--no-policy")
    if pins:
        run(previous, "approve", str(package))
        run(previous, "install", "--no-policy")
    assert hooked.read_text(encoding="ascii") == _HOOKED, "1.0.0 deploys the hooked skill"
    assert any(_SCRIPT in command for command in _claude_commands(project))

    upgraded = run(candidate, "install", "--no-policy")
    assert any(_SCRIPT in command for command in _claude_commands(project)), upgraded
    assert plain.read_text(encoding="ascii") == _PLAIN
    if not pins:
        assert hooked.read_text(encoding="ascii") == _HOOKED, upgraded
        assert "Parked" not in upgraded, upgraded
        return
    assert not hooked.exists(), upgraded
    assert "Parked skill '.apm/skills/hooked/SKILL.md'" in upgraded, upgraded
    assert f"apm approve {shlex.quote(str(package))}" in upgraded, upgraded
    assert "hook file" not in upgraded, upgraded

    run(candidate, "approve", str(package))
    approved = run(candidate, "install", "--no-policy")
    assert hooked.read_text(encoding="ascii") == _HOOKED, approved
    assert any(_SCRIPT in command for command in _claude_commands(project)), approved
    run(candidate, "audit", "--ci", "--no-policy")
