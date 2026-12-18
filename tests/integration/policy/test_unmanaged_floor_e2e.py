"""Real-binary contract for #7084: a child policy's unmanaged_files.exclude never
suppresses its parent's check, in ``apm audit --ci`` and in ``apm install``.

The org policy denies unmanaged files under .github/instructions and secrets; the
child (the explicit APM_POLICY_SOURCE layer) extends it and excludes both roots.
The org's own rule still surfaces both files (OpenAPM 0.1.108, req-pl-015 (c)).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_e2e_mode,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.policy_refusal_parity"),
]

_ROGUE = (".github/instructions/rogue.instructions.md", "secrets/key.txt")


def _world(root: Path, env: dict[str, str], *, deploys: bool) -> tuple[Path, dict[str, str]]:
    org = root / "org.yml"
    org.write_text(
        "name: org\nversion: '1.0.0'\nenforcement: block\nunmanaged_files:\n  action: deny\n"
        "  directories: [.github/instructions, secrets, docs]\n  exclude: ['docs/**']\n",
        encoding="utf-8",
    )
    child = root / "child.yml"
    child.write_text(
        f"name: child\nversion: '1.0.0'\nextends: {org.as_posix()}\nunmanaged_files:\n"
        "  exclude: ['docs/**', 'secrets/**', '.github/**']\n",
        encoding="utf-8",
    )
    project = root / "project"
    project.mkdir()
    subprocess.run(("git", "init", "-q", "--initial-branch=main"), cwd=project, env=env, check=True)
    # install reaches its unmanaged gate only when it deploys; audit needs no lock.
    deps = "dependencies:\n  apm:\n    - ./packages/kit\n" if deploys else ""
    skill = project / "packages" / "kit" / ".apm" / "skills" / "kit"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: kit\ndescription: Kit\n---\nKit.\n")
    (project / "packages" / "kit" / "apm.yml").write_text("name: kit\nversion: 1.0.0\n")
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [copilot]\n" + deps,
        encoding="utf-8",
    )
    for rel in _ROGUE:
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("rogue\n", encoding="utf-8")
    return project, {**env, "APM_POLICY_SOURCE": str(child)}


def _argv(command: tuple[str, ...], source: str, env: dict[str, str]) -> tuple[str, ...]:
    """The child (or, for the control, the org alone) as env source or --policy flag."""
    policy = env["APM_POLICY_SOURCE"]
    if source == "single":
        policy = str(Path(policy).with_name("org.yml"))
    if source == "env":
        return command
    env.pop("APM_POLICY_SOURCE")
    return (*command, "--policy", policy)


# "single" is the control: the org policy alone keeps 0.42.0's verdict.
@pytest.mark.parametrize("source", ["env", "flag", "single"])
@pytest.mark.parametrize(
    "command", [("audit", "--ci", "--no-drift"), ("install",)], ids=["audit-ci", "install"]
)
def test_a_child_exclude_never_widens_the_org_unmanaged_check(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...], source: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    project, env = _world(tmp_path, isolated.subprocess_env(), deploys=command[0] == "install")
    runner = ApmLifecycleRunner(
        (str(apm_binary_path),), timeout_seconds=120, scenario_timeout_seconds=300
    )

    argv = _argv(command, source, env)

    result = runner.run(argv, scenario_id=f"7084-{command[0]}-{source}", cwd=project, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    for rel in _ROGUE:
        assert rel in output, (rel, output)


def test_install_prints_the_parent_warning_a_denying_child_excludes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T5: the org warns over secrets; the child escalates to deny and excludes
    secrets/**. The org floor still surfaces the file as a warning, so install
    exits 0 and prints it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    project, env = _world(tmp_path, isolated.subprocess_env(), deploys=True)
    org = tmp_path / "org.yml"
    org.write_text(
        org.read_text(encoding="utf-8").replace("action: deny", "action: warn"), encoding="utf-8"
    )
    child = Path(env["APM_POLICY_SOURCE"])
    child.write_text(
        child.read_text(encoding="utf-8").replace(
            "unmanaged_files:\n", "unmanaged_files:\n  action: deny\n"
        ),
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner(
        (str(apm_binary_path),), timeout_seconds=120, scenario_timeout_seconds=300
    )

    result = runner.run(("install",), scenario_id="7084-install-warn", cwd=project, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "secrets/key.txt" in output, output
