"""A skill folder name cut to the 64-character limit never deploys ending in a hyphen (#6006).

Normalization truncates a too-long folder name to the Agent Skills limit; the
cut must happen before trailing hyphens are stripped, or a hyphen at position
64 survives and the skill deploys under a name APM's own check rejects.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.integration.skill_integrator import validate_skill_name
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2"),
]

# 63 letters, then "-b": the 64th character is the hyphen.
_FOLDER = "a" * 63 + "-b"


def _skill_dirs(project: Path) -> list[str]:
    root = project / ".claude" / "skills"
    return sorted(path.name for path in root.iterdir() if path.is_dir()) if root.exists() else []


def test_a_too_long_skill_folder_deploys_under_a_valid_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    environment = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    package = environment.work_root / "long-skill-pkg"
    skill = package / "skills" / _FOLDER
    skill.mkdir(parents=True)
    (package / "apm.yml").write_text("name: long-skill-pkg\nversion: 1.0.0\n", encoding="utf-8")
    (skill / "SKILL.md").write_text(
        f"---\nname: {_FOLDER}\ndescription: Long name fixture\n---\n\nBody.\n", encoding="utf-8"
    )
    project = environment.work_root / "consumer"
    project.mkdir()
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(*args: str) -> str:
        result = runner.run(
            (*args, "--no-policy"),
            scenario_id="skill-name-truncation",
            cwd=project,
            env=environment.subprocess_env(),
        )
        text = f"{result.stdout}\n{result.stderr}"
        assert result.returncode == 0, text
        return text

    run("install", str(package), "--target", "claude")
    deployed = _skill_dirs(project)
    assert deployed == ["a" * 63], deployed
    assert validate_skill_name(deployed[0]) == (True, "")
    lock_bytes = (project / "apm.lock.yaml").read_bytes()

    # The same name on every later run: reinstall and frozen replay converge (I2).
    run("install", "--target", "claude")
    run("install", "--frozen", "--target", "claude")
    assert _skill_dirs(project) == deployed
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
