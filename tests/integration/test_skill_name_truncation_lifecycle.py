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
from tests.utils.apm_launcher import apm_command, preloaded_env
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
# Valid at v0.40.1 as 64 letters: a leading "_" must not cost a character.
_LEADING = "_" + "a" * 64 + "b"


def _skill_dirs(project: Path) -> list[str]:
    root = project / ".claude" / "skills"
    return sorted(path.name for path in root.iterdir() if path.is_dir()) if root.exists() else []


_VALID = "a" * 63
_V0401 = _VALID + "-"


# v0.40.1's naming rule (strip, then cut), restored for one install so that the
# project, its lock and its install records are written by the real CLI exactly
# as that release wrote them. APM_PREVIOUS_BINARY_PATH runs the release itself.
_V0401_ENGINE = (
    "import re, sys\n"
    "import apm_cli.integration.skill_integrator as owner\n"
    "def to_hyphen_case(name):\n"
    "    name = name.split('/')[-1]\n"
    "    result = name.replace('_', '-').replace(' ', '-')\n"
    "    result = re.sub(r'([a-z])([A-Z])', r'\\1-\\2', result)\n"
    "    result = re.sub(r'[^a-z0-9-]', '', result.lower())\n"
    "    return re.sub(r'-+', '-', result).strip('-')[:64]\n"
    "owner.to_hyphen_case = to_hyphen_case\n"
)


def _v0401_command() -> tuple[str, ...]:
    previous = os.environ.get("APM_PREVIOUS_BINARY_PATH")
    return (previous,) if previous else apm_command(instrumented=True)


def _v0401_env(env: dict[str, str], preload: Path) -> dict[str, str]:
    """The release binary runs as is; the source engine gets v0.40.1's naming preloaded."""
    if os.environ.get("APM_PREVIOUS_BINARY_PATH"):
        return env
    return preloaded_env(env, _V0401_ENGINE, preload)


def _world(tmp_path: Path, apm_binary_path: Path, folder: str = _FOLDER):
    environment = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    package = environment.work_root / "long-skill-pkg"
    skill = package / "skills" / folder
    skill.mkdir(parents=True)
    (package / "apm.yml").write_text("name: long-skill-pkg\nversion: 1.0.0\n", encoding="utf-8")
    (skill / "SKILL.md").write_text(
        f"---\nname: {folder}\ndescription: Long name fixture\n---\n\nBody.\n", encoding="utf-8"
    )
    project = environment.work_root / "consumer"
    project.mkdir()
    runners = {
        "current": ApmLifecycleRunner((str(apm_binary_path),)),
        "v0.40.1": ApmLifecycleRunner(_v0401_command()),
    }

    def run(*args: str, expected: int = 0, release: str = "current") -> str:
        env = {**environment.subprocess_env(), "COLUMNS": "240"}
        result = runners[release].run(
            (*args, "--no-policy"),
            scenario_id="skill-name-truncation",
            cwd=project,
            # Wide enough that audit's table never cuts the two 64-character paths
            # to the same "aaa..." cell.
            env=env if release == "current" else _v0401_env(env, tmp_path / "v0401"),
        )
        text = " ".join(f"{result.stdout}\n{result.stderr}".split())
        assert result.returncode == expected, text
        return text

    return package, project, run


def test_a_too_long_skill_folder_deploys_under_a_valid_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    package, project, run = _world(tmp_path, apm_binary_path)
    run("install", str(package), "--target", "claude")
    deployed = _skill_dirs(project)
    assert deployed == [_VALID], deployed
    assert validate_skill_name(deployed[0]) == (True, "")
    lock_bytes = (project / "apm.lock.yaml").read_bytes()

    # The same name on every later run: reinstall and frozen replay converge (I2).
    run("install", "--target", "claude")
    run("install", "--frozen", "--target", "claude")
    assert _skill_dirs(project) == deployed
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
    # The CI gate agrees with --frozen on the truncated name (I3).
    run("audit", "--ci")
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes


def test_a_project_deployed_under_the_old_hyphen_name_upgrades_on_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """v0.40.1 deployed the skill as aaa...a-; the next install moves it, leaving no orphan."""
    package, project, run = _world(tmp_path, apm_binary_path)
    run("install", str(package), "--target", "claude", release="v0.40.1")
    lock = project / "apm.lock.yaml"
    assert _skill_dirs(project) == [_V0401]
    assert _V0401 in lock.read_text("utf-8")
    old_lock = lock.read_bytes()

    # --frozen and audit --ci agree: both refuse and name the remedy (I3).
    frozen = run("install", "--frozen", "--target", "claude", expected=1)
    assert "Run 'apm install --no-frozen'" in frozen, frozen
    assert lock.read_bytes() == old_lock
    assert _skill_dirs(project) == [_V0401]
    audit = run("audit", "--ci", expected=1)
    assert "Run 'apm install' to re-sync deployed files with the lockfile." in audit, audit
    assert lock.read_bytes() == old_lock

    # Both printed remedies converge: the old directory goes, the valid one is deployed.
    run("install", "--no-frozen", "--target", "claude")
    assert _skill_dirs(project) == [_VALID]
    converged = lock.read_bytes()
    run("install", "--target", "claude")
    assert _skill_dirs(project) == [_VALID]
    assert lock.read_bytes() == converged
    assert _V0401 not in lock.read_text("utf-8")
    run("audit", "--ci")
    run("install", "--frozen", "--target", "claude")


def test_a_name_valid_at_v0_40_1_keeps_its_folder_and_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Only the trailing-hyphen class moves: a v0.40.1-valid name deploys unchanged."""
    package, project, run = _world(tmp_path, apm_binary_path, _LEADING)
    run("install", str(package), "--target", "claude", release="v0.40.1")
    lock = project / "apm.lock.yaml"
    assert _skill_dirs(project) == ["a" * 64]
    old_lock = lock.read_bytes()

    run("install", "--frozen", "--target", "claude")
    run("audit", "--ci")
    run("install", "--target", "claude")
    assert _skill_dirs(project) == ["a" * 64]
    assert lock.read_bytes() == old_lock
