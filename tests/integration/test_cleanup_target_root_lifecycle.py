"""Installed-CLI proof: cleanup never removes a target root (#4132).

Retiring the last file APM deployed under a target root (``.github/``) must
leave that root in place: it existed before APM ran, and removing it makes
the next install recreate it, so the retiring install is not a fixed point.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-OWN-file-level-deploy-sync-cleanup", "P-LAW-idempotency.byte_stable"),
]

_RULE = "---\napplyTo: '**'\ndescription: Retired rule\n---\nRetire me.\n"


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
        if "apm_modules" not in path.relative_to(root).parts
    }


def test_retiring_the_last_deployed_file_keeps_the_target_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "roots", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.work_root)
    project = packages.create("root-consumer", targets=("copilot",))
    root = project.root
    (root / ".github").mkdir()
    dependencies = LocalPackageFactory(root / "packages")
    dependency = dependencies.create("retired-rules")
    dependencies.add_instruction(dependency, "retired", _RULE)
    packages.replace_apm_dependencies(
        project, ({"path": "./packages/retired-rules", "alias": dependency.name},)
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    env = isolated.subprocess_env()

    def install(label: str) -> CommandResult:
        result = runner.run(("install",), cwd=root, env=env, scenario_id=f"roots-{label}")
        assert result.returncode == 0, _evidence(result)
        return result

    install("deploy")
    assert (root / ".github/instructions/retired.instructions.md").is_file()

    packages.replace_apm_dependencies(project, ())
    before = LifecycleStateSnapshot.capture(root, targets=("copilot",))
    install("retire")
    after = LifecycleStateSnapshot.capture(root, targets=("copilot",))

    assert not (root / ".github/instructions/retired.instructions.md").exists()
    assert (root / ".github").is_dir(), "the pre-existing target root was removed"
    changed = {state.relative_path for state in after.files} ^ {
        state.relative_path for state in before.files
    }
    assert ".github" not in changed

    converged = _tree(root)
    install("repeat")
    assert _tree(root) == converged


def test_user_scope_removes_the_target_root_it_created(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """At user scope, a root APM created goes with its last deployed file."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "user-roots", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.work_root)
    dependency = packages.create("user-rules", targets=("claude",))
    packages.add_instruction(dependency, "retired", _RULE)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    env = isolated.subprocess_env()
    claude_root = isolated.home / ".claude"
    assert not claude_root.exists()

    installed = runner.run(
        ("install", "-g", str(dependency.root), "--target", "claude"),
        cwd=isolated.work_root,
        env=env,
        scenario_id="user-roots-install",
    )
    assert installed.returncode == 0, _evidence(installed)
    assert any(path.is_file() for path in claude_root.rglob("*")), _evidence(installed)

    removed = runner.run(
        ("uninstall", "-g", str(dependency.root)),
        cwd=isolated.work_root,
        env=env,
        scenario_id="user-roots-uninstall",
    )
    assert removed.returncode == 0, _evidence(removed)
    assert not claude_root.exists(), sorted(p.as_posix() for p in claude_root.rglob("*"))


def _undetected_root_target() -> tuple[str, str]:
    """A target whose root no target detects and that deploys more than skills.

    Its root is created by the first write, so retiring the last file must
    leave the next installs at a fixed point (registry data, no name literal).
    """
    from apm_cli.integration.targets import KNOWN_TARGETS

    detected = {p.root_dir for p in KNOWN_TARGETS.values() if p.detect_by_dir}
    name, profile = next(
        (name, profile)
        for name, profile in sorted(KNOWN_TARGETS.items())
        if not profile.skills_only
        and "skills" in profile.primitives
        and profile.root_dir not in detected
        and profile.capability.experimental_flag is None
    )
    return name, profile.root_dir


def test_retiring_the_last_file_of_an_undetected_root_is_a_fixed_point(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A root nothing detects goes with its last file and is not recreated empty."""
    target, root_dir = _undetected_root_target()
    isolated = IsolatedApmEnvironment.create(tmp_path / "lazy", base_env=dict(os.environ))
    packages = LocalPackageFactory(isolated.work_root)
    project = packages.create("lazy-consumer", targets=(target,))
    root = project.root
    dependencies = LocalPackageFactory(root / "packages")
    retired = dependencies.create("retired-skill")
    dependencies.add_skill(retired, "retired", "---\nname: retired\ndescription: r\n---\n\nGo.\n")
    kept = dependencies.create("kept-agent")
    dependencies.add_agent(kept, "kept", "---\nname: kept\ndescription: k\n---\n\nStay.\n")
    packages.replace_apm_dependencies(
        project,
        (
            {"path": "./packages/retired-skill", "alias": retired.name},
            {"path": "./packages/kept-agent", "alias": kept.name},
        ),
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    env = isolated.subprocess_env()

    def install(label: str) -> CommandResult:
        result = runner.run(("install",), cwd=root, env=env, scenario_id=f"lazy-{label}")
        assert result.returncode == 0, _evidence(result)
        return result

    install("deploy")
    assert any(path.is_file() for path in (root / root_dir).rglob("*")), root_dir

    packages.replace_apm_dependencies(
        project, ({"path": "./packages/kept-agent", "alias": kept.name},)
    )
    install("retire")
    assert not (root / root_dir).exists(), f"{root_dir} kept after its last file was retired"

    converged = _tree(root)
    install("repeat")
    assert _tree(root) == converged, f"the repeated install recreated {root_dir}"
