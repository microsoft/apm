"""End-to-end CLI tests for re-applied saved personal harness notices (#7072)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.lens.ci_scope import CI_ENV_VARS

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-INV-I5")]

TIMEOUT = 180
EXPECTED_NOTICE = (
    "Re-applied saved personal harness(es): cursor. "
    "To stop re-applying, run: apm targets remove cursor --local"
)


def _cli_env(home_dir: Path) -> dict[str, str]:
    """Return a non-CI environment with an isolated HOME so host harnesses never interfere."""
    env = os.environ.copy()
    for var in CI_ENV_VARS:
        env.pop(var, None)
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    return env


def _run(
    apm_binary_path: Path, cwd: Path, home_dir: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    """Run the installed APM CLI in *cwd* with a non-CI, isolated-HOME environment."""
    return subprocess.run(
        [str(apm_binary_path), *args],
        cwd=str(cwd),
        env=_cli_env(home_dir),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )


def _git_commit_all(repo: Path, message: str) -> None:
    """Stage and commit all tracked/untracked files in *repo*."""
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "Test User")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test User")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    subprocess.run(["git", "add", "."], cwd=repo, env=env, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", message],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
    )


def _git_init_and_commit(repo: Path) -> None:
    """Initialize a git repo with an initial commit so overlay state persists."""
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    _git_commit_all(repo, "init")


def _write_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """Create an isolated HOME and a harness-neutral consumer with a local dep."""
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True)
    workspace = tmp_path / "ws"
    dep = workspace / "dep"
    agents = dep / ".apm" / "agents"
    agents.mkdir(parents=True)
    (dep / "apm.yml").write_text(
        "name: dep\nversion: 1.0.0\ndescription: saved personal notice test dep\n",
        encoding="utf-8",
    )
    (agents / "helper.agent.md").write_text(
        "---\ndescription: Test agent\n---\n# Helper\nTest agent content.\n",
        encoding="utf-8",
    )

    consumer = workspace / "consumer"
    consumer.mkdir(parents=True)
    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../dep\n",
        encoding="utf-8",
    )
    _git_init_and_commit(consumer)
    return consumer, home_dir


def test_install_target_announces_saved_personal_and_clears_after_local_remove(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """CLI prints the saved-personal notice once, preserves deployment, and clears after remove."""
    consumer, home_dir = _write_workspace(tmp_path)

    # 1. With no saved personal harnesses, nothing new prints.
    clean_res = _run(apm_binary_path, consumer, home_dir, "install", "--target", "opencode")
    assert clean_res.returncode == 0, f"{clean_res.stdout}\n{clean_res.stderr}"
    clean_out = clean_res.stdout + clean_res.stderr
    assert "Re-applied saved personal" not in clean_out

    # Commit the lockfile so opencode is inferred as the team set (#7072 repro).
    _git_commit_all(consumer, "commit lockfile")

    # 2. Save a personal harness (cursor) in the local git overlay.
    add_res = _run(apm_binary_path, consumer, home_dir, "targets", "add", "cursor", "--local")
    assert add_res.returncode == 0, f"{add_res.stdout}\n{add_res.stderr}"

    # 3. Installing --target opencode deploys both harnesses and prints the notice once.
    saved_res = _run(apm_binary_path, consumer, home_dir, "install", "--target", "opencode")
    assert saved_res.returncode == 0, f"{saved_res.stdout}\n{saved_res.stderr}"
    saved_out = saved_res.stdout + saved_res.stderr
    assert saved_out.count(EXPECTED_NOTICE) == 1, saved_out
    assert (consumer / ".opencode").exists()
    assert (consumer / ".cursor").exists()

    # 4. Removing cursor locally removes that harness and clears the notice.
    rm_res = _run(apm_binary_path, consumer, home_dir, "targets", "remove", "cursor", "--local")
    assert rm_res.returncode == 0, f"{rm_res.stdout}\n{rm_res.stderr}"

    after_res = _run(apm_binary_path, consumer, home_dir, "install", "--target", "opencode")
    assert after_res.returncode == 0, f"{after_res.stdout}\n{after_res.stderr}"
    after_out = after_res.stdout + after_res.stderr
    assert "Re-applied saved personal" not in after_out
    assert not (consumer / ".cursor").exists()
