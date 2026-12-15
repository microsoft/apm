"""Installed-CLI contract: onboarding asks, never guesses (T11, #5755, #5955).

"Onboarding an existing repo asks, never guesses. ``apm init`` shows which
harness folders it found and asks which are TEAM harnesses; unattended, it
records none." (oracle ``outcome.init_asks_never_guesses``)

``targets:`` in apm.yml is the team set. Unattended (``--yes``, or no
terminal to ask on), init writes no ``targets:`` key -- never ``targets: []``,
which says the team commits none -- and prints one line naming the folders
it found and the command to choose. A home harness (``~/.codex``) is the
developer's own and never enters the team set.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-manifest-target-declaration"),
]

_UNATTENDED = [pytest.param(("init", "--yes"), id="yes"), pytest.param(("init",), id="no-tty")]


def _repo(
    tmp_path: Path,
    apm_binary_path: Path,
    *,
    tracked: tuple[str, ...] = (),
    untracked: tuple[str, ...] = (),
    home: tuple[str, ...] = (),
) -> tuple[Path, dict, ApmLifecycleRunner]:
    """A git repo with harness folders git tracks, folders it does not, and home harnesses."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = dict(isolated.subprocess_env())
    env.pop("CI", None)
    project = isolated.work_root / "web"
    project.mkdir()
    git = ("git", "-C", str(project))
    subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
    for folder in (*tracked, *untracked):
        (project / folder).mkdir()
        (project / folder / "settings.json").write_text("{}\n", encoding="ascii")
    if tracked:
        subprocess.run([*git, "add", *tracked], check=True, env=env)
        subprocess.run([*git, "commit", "-q", "-m", "team harness"], check=True, env=env)
    for folder in home:
        (isolated.home / folder).mkdir()
    return project, env, ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)


def _no_team_targets(project: Path) -> None:
    manifest = load_yaml(project / "apm.yml")
    assert "targets" not in manifest and "target" not in manifest, manifest
    assert not (project / "apm.lock.yaml").exists(), "init created the lock"


@pytest.mark.parametrize("argv", _UNATTENDED)
def test_cell1_unattended_init_on_two_harness_folders_records_none(
    tmp_path: Path, apm_binary_path: Path, argv: tuple[str, ...]
) -> None:
    project, env, runner = _repo(
        tmp_path, apm_binary_path, tracked=(".claude",), untracked=(".cursor",)
    )

    init = runner.run(argv, cwd=project, env=env)

    assert init.returncode == 0, init.stdout + init.stderr
    _no_team_targets(project)
    named = [line for line in init.stdout.splitlines() if "apm targets add" in line]
    assert len(named) == 1, init.stdout
    assert named[0].startswith("[i]") and ".claude" in named[0] and ".cursor" in named[0], named


@pytest.mark.parametrize("argv", _UNATTENDED)
def test_cell5_unattended_init_on_one_harness_folder_records_none(
    tmp_path: Path, apm_binary_path: Path, argv: tuple[str, ...]
) -> None:
    project, env, runner = _repo(tmp_path, apm_binary_path, tracked=(".claude",))

    init = runner.run(argv, cwd=project, env=env)

    assert init.returncode == 0, init.stdout + init.stderr
    _no_team_targets(project)


def test_cell6_unattended_init_never_records_a_home_harness(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, runner = _repo(tmp_path, apm_binary_path, home=(".codex",))

    init = runner.run(("init", "--yes"), cwd=project, env=env)

    assert init.returncode == 0, init.stdout + init.stderr
    _no_team_targets(project)
    assert "apm targets add codex" not in init.stdout, init.stdout


def test_an_explicit_target_is_the_teams_choice(tmp_path: Path, apm_binary_path: Path) -> None:
    """Negative control: --target names the team set, and init records exactly it."""
    project, env, runner = _repo(tmp_path, apm_binary_path, untracked=(".cursor",))

    init = runner.run(("init", "--yes", "--target", "claude"), cwd=project, env=env)

    assert init.returncode == 0, init.stdout + init.stderr
    assert load_yaml(project / "apm.yml").get("targets") == ["claude"]
