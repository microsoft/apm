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


# (chain, expected rc): D1 is enterprise warn + org deny + repo directories [docs];
# the control drops the enterprise layer; warn-only makes the org warn too; d2 is
# D1 with a real .claude/rules/rogue.md instead of the escaping link; reverse is
# enterprise deny -> org warn (a parent's deny never relaxes).
_REFUSAL_CHAINS = {"d1": 1, "control": 1, "warn-only": 0, "d2": 1, "reverse": 1}


def _refusal_world(root: Path, env: dict[str, str], chain: str) -> tuple[Path, Path]:
    enterprise = root / "enterprise.yml"
    ent_action = "deny" if chain == "reverse" else "warn"
    enterprise.write_text(
        f"name: ent\nversion: '1.0.0'\nunmanaged_files:\n  action: {ent_action}\n",
        encoding="utf-8",
    )
    org_action = "warn" if chain in ("warn-only", "reverse") else "deny"
    parent = "" if chain == "control" else f"extends: {enterprise.as_posix()}\n"
    org = root / "org.yml"
    org.write_text(
        f"name: org\nversion: '1.0.0'\n{parent}enforcement: block\n"
        f"unmanaged_files:\n  action: {org_action}\n",
        encoding="utf-8",
    )
    repo = root / "repo.yml"
    repo.write_text(
        f"name: repo\nversion: '1.0.0'\nextends: {org.as_posix()}\n"
        "unmanaged_files:\n  directories: [docs]\n",
        encoding="utf-8",
    )
    outside = root / "outside"
    outside.mkdir()
    (outside / "a.md").write_text("x\n", encoding="utf-8")
    project = root / "project"
    (project / "docs").mkdir(parents=True)
    subprocess.run(("git", "init", "-q", "--initial-branch=main"), cwd=project, env=env, check=True)
    skill = project / "packages" / "kit" / ".apm" / "skills" / "kit"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: kit\ndescription: Kit\n---\nKit.\n")
    (project / "packages" / "kit" / "apm.yml").write_text("name: kit\nversion: 1.0.0\n")
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - ./packages/kit\n",
        encoding="utf-8",
    )
    if chain == "d2":
        (project / ".claude" / "rules").mkdir(parents=True)
        (project / ".claude" / "rules" / "rogue.md").write_text("rogue\n", encoding="utf-8")
    else:
        (project / ".claude").symlink_to(outside, target_is_directory=True)
    return project, repo


@pytest.mark.parametrize("chain", sorted(_REFUSAL_CHAINS))
@pytest.mark.parametrize("source", ["env", "flag"])
@pytest.mark.parametrize(
    "command", [("audit", "--ci", "--no-drift"), ("install",)], ids=["audit-ci", "install"]
)
def test_a_refusal_two_floors_share_keeps_the_strictest_action_end_to_end(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...], source: str, chain: str
) -> None:
    """#7099 (H1c's spec): both floors refuse a .claude linked outside the project.
    D1 and its no-enterprise control deny (rc 1); a warn-only chain only warns."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    # A CI run finds no personal harness, so the untracked .claude never meets
    # install's symlink guard (overlay_choice.detects_personal).
    env = {**isolated.subprocess_env(), "CI": "true"}
    project, repo = _refusal_world(tmp_path, env, chain)
    if command[0] == "audit":  # audit --ci needs no lock: no dependency to lock
        (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [copilot]\n")
    argv = (*command, "--policy", str(repo)) if source == "flag" else command
    if source == "env":
        env["APM_POLICY_SOURCE"] = str(repo)
    runner = ApmLifecycleRunner(
        (str(apm_binary_path),), timeout_seconds=120, scenario_timeout_seconds=300
    )

    result = runner.run(
        argv, scenario_id=f"7099-{command[0]}-{source}-{chain}", cwd=project, env=env
    )

    output = result.stdout + result.stderr
    assert result.returncode == _REFUSAL_CHAINS[chain], output
    expected = ".claude/rules/rogue.md" if chain == "d2" else "links outside the project"
    assert expected in output, output


@pytest.mark.parametrize("narrowing", ["directories", "exclude"])
def test_install_explains_why_the_parent_still_checks_a_file(
    tmp_path: Path, apm_binary_path: Path, narrowing: str
) -> None:
    """#7100: the same refusal needs different advice for each child rule."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = {**isolated.subprocess_env(), "CI": "true"}
    project, repo = _refusal_world(tmp_path, env, "d2")
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text().replace("[copilot]", "[claude]"))
    (project / "docs/rogue.md").write_text("rogue\n", encoding="utf-8")
    if narrowing == "exclude":
        repo.write_text(repo.read_text().replace("directories: [docs]", "exclude: ['.claude/**']"))

    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    result = runner.run(("install", "--policy", str(repo)), cwd=project, env=env)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert ".claude/rules/rogue.md" in output, output
    if narrowing == "directories":
        assert "2 unmanaged file(s)" in output, output
        assert "docs/rogue.md" in output, output
        assert "unmanaged_files.directories" in output, output
        assert "unmanaged_files.exclude" not in output, output
    else:
        assert "1 unmanaged file(s)" in output, output
        assert "an exclusion only narrows its own policy" in output, output
        assert "unmanaged_files.directories" not in output, output
