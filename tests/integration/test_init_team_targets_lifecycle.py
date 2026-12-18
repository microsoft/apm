"""Installed-CLI contract: onboarding asks, never guesses (T11, #5755, #5955).

"Onboarding an existing repo asks, never guesses. ``apm init`` shows which
harness folders it found and asks which are TEAM harnesses; unattended, it
records none." (oracle ``outcome.init_asks_never_guesses``)

``targets:`` in apm.yml is the team set. Unattended (``--yes``, or no
terminal to ask on), init writes no ``targets:`` key -- never ``targets: []``,
which says the team commits none -- and prints one line naming the folders
it found and where to declare them. A home harness (``~/.codex``) is the
developer's own and never enters the team set.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.commands.init import _PROMPT_TARGETS_ORDERED
from apm_cli.core.target_detection import EXPLICIT_ONLY_TARGETS
from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-manifest-target-declaration"),
]

_PTY = pytest.mark.skipif(os.name == "nt", reason="drives the prompt through a POSIX pty")
# Project name, version, description and author keep their defaults.
_SETUP = "\n" * 4
_OFFERED = [t for t in _PROMPT_TARGETS_ORDERED if t not in EXPLICIT_ONLY_TARGETS]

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
    named = [line for line in init.stdout.splitlines() if "'targets:' in apm.yml" in line]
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
    assert "Found harness folders" not in init.stdout and ".codex" not in init.stdout, init.stdout


@pytest.mark.promise("P-LAW-outcome.unattended_commands_never_prompt")
def test_init_with_no_terminal_runs_unattended_instead_of_prompting(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No terminal and no --yes: init takes its defaults, it never fails at a prompt."""
    project, env, runner = _repo(tmp_path, apm_binary_path)

    init = runner.run(("init",), cwd=project, env=env)

    assert init.returncode == 0, init.stdout + init.stderr
    assert "Project name" not in init.stdout and "Is this OK?" not in init.stdout, init.stdout
    assert load_yaml(project / "apm.yml")["name"] == "web"


def test_an_explicit_target_is_the_teams_choice(tmp_path: Path, apm_binary_path: Path) -> None:
    """Negative control: --target names the team set, and init records exactly it."""
    project, env, runner = _repo(tmp_path, apm_binary_path, untracked=(".cursor",))

    init = runner.run(("init", "--yes", "--target", "claude"), cwd=project, env=env)

    assert init.returncode == 0, init.stdout + init.stderr
    assert load_yaml(project / "apm.yml").get("targets") == ["claude"]


def _interactive(
    apm_binary_path: Path, project: Path, env: dict, keys: str
) -> subprocess.CompletedProcess[str]:
    """Run ``apm init`` on a terminal and type *keys*, as a developer would."""
    controller, child = os.openpty()
    try:
        proc = subprocess.Popen(
            (str(apm_binary_path), "init"),
            cwd=project,
            env=env,
            stdin=child,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        os.close(child)
        os.write(controller, keys.encode("ascii"))
        output, _ = proc.communicate(timeout=180)
    finally:
        os.close(controller)
    return subprocess.CompletedProcess(proc.args, proc.returncode, output, "")


def _row(output: str, target: str) -> str:
    rows = [line for line in output.splitlines() if f"] {target}" in line]
    assert rows, output
    return rows[-1]


@_PTY
def test_cell2_interactive_init_records_the_chosen_team_harness(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, _ = _repo(tmp_path, apm_binary_path, tracked=(".claude",), untracked=(".cursor",))
    choose = f"{_OFFERED.index('claude') + 1}\n\n"

    result = _interactive(apm_binary_path, project, env, _SETUP + choose + "\n")

    assert result.returncode == 0, result.stdout
    assert load_yaml(project / "apm.yml").get("targets") == ["claude"], result.stdout
    assert (
        "(found .claude/, tracked)" in result.stdout
        and "(found .cursor/, not tracked)" in result.stdout
    )


@_PTY
def test_cell3_interactive_init_choosing_none_records_no_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, _ = _repo(tmp_path, apm_binary_path, tracked=(".claude",), untracked=(".cursor",))

    result = _interactive(apm_binary_path, project, env, _SETUP + "\n\n\n")

    assert result.returncode == 0, result.stdout
    _no_team_targets(project)


@_PTY
def test_cell4_interactive_init_on_one_folder_still_asks_with_nothing_selected(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, _ = _repo(tmp_path, apm_binary_path, tracked=(".claude",))

    result = _interactive(apm_binary_path, project, env, _SETUP + "\n\n\n")

    assert result.returncode == 0, result.stdout
    assert "Select targets" in result.stdout, result.stdout
    assert "[ ] claude  (found .claude/, tracked)" in _row(result.stdout, "claude"), result.stdout
    assert "[x]" not in result.stdout, result.stdout
    _no_team_targets(project)


@_PTY
def test_cell6_interactive_init_never_offers_a_home_harness_as_the_teams(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, _ = _repo(tmp_path, apm_binary_path, home=(".codex",))

    result = _interactive(apm_binary_path, project, env, _SETUP + "\n\n\n")

    assert result.returncode == 0, result.stdout
    assert "found" not in _row(result.stdout, "codex") and "[x]" not in result.stdout, result.stdout
    _no_team_targets(project)
