"""Installed-CLI proof of the recorded-target fallback and its scope (#5549 T9).

On a clean checkout whose harness directories are gitignored and whose apm.yml
declares no ``targets:``, install falls back to the targets the lockfile
records for its deployments, and says so. Everything that worked before wins
first: declared targets, a detected harness. An ambiguous harness and a
recorded name this APM does not know keep today's exit 2.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.integration._lockfile_compat_kit import (
    UNREADABLE,
    CompatProject,
    assert_no_move_aside,
    changed,
    collapsed,
    evidence,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-OWN-effective-install-target-selection",
        "P-COMPAT-bot-B5-no-targets-needed",
        "P-COMPAT-recorded-target-fallback",
    ),
]

RECORDED = ("claude", "copilot")
FALLBACK = "No harness detected; using targets recorded in apm.lock.yaml: claude, copilot."


def _deployed(project: CompatProject) -> list[str]:
    rows = project.data().get("deployments") or []
    return sorted(row["value"] for row in rows if row.get("kind") == "project-relative")


def _clean_checkout(tmp_path: Path, apm_binary_path: Path) -> CompatProject:
    """A clone of a repo that commits apm.yml + lockfile and ignores harness dirs."""
    project = CompatProject(tmp_path, apm_binary_path, packages=("pkg",), targets=None)
    project.seed("--target", ",".join(RECORDED))
    assert {row["target"] for row in project.data()["deployments"]} == set(RECORDED)
    for harness in (".claude", ".github"):
        shutil.rmtree(project.root / harness)
    return project


def test_clean_checkout_installs_to_the_recorded_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _clean_checkout(tmp_path, apm_binary_path)
    lock = project.lock.read_bytes()

    result = project.run("install")
    assert result.returncode == 0, evidence(result)
    assert collapsed(result.stdout + result.stderr).count(FALLBACK) == 1, evidence(result)
    for path in _deployed(project):
        assert (project.root / path).is_file(), path
    assert project.lock.read_bytes() == lock
    converged = project.tree()

    # The deployed dirs are now two harnesses: a rerun in the SAME checkout deploys
    # to their union (#6607 T3, never an ambiguity stop), which is the recorded set.
    again = project.run("install")
    assert again.returncode == 0, evidence(again)
    assert "recorded in apm.lock.yaml" not in collapsed(again.stdout + again.stderr)
    assert not changed(converged, project.tree())

    # I2: a rerun from a fresh checkout converges to the same bytes.
    for harness in (".claude", ".github"):
        shutil.rmtree(project.root / harness)
    fresh = project.run("install")
    assert fresh.returncode == 0, evidence(fresh)
    assert not changed(converged, project.tree())


@pytest.mark.parametrize(
    ("label", "args", "env"),
    [
        ("frozen", ("install", "--frozen"), {}),
        ("ci-default-frozen", ("install",), {"CI": "true"}),
        ("no-frozen", ("install", "--no-frozen"), {"CI": "true"}),
    ],
)
def test_frozen_and_ci_paths_use_the_same_fallback(
    tmp_path: Path, apm_binary_path: Path, label: str, args: tuple[str, ...], env: dict
) -> None:
    project = _clean_checkout(tmp_path, apm_binary_path)
    lock = project.lock.read_bytes()

    result = project.run(*args, env=env)
    assert result.returncode == 0, evidence(result)
    assert FALLBACK in collapsed(result.stdout + result.stderr), label
    for path in _deployed(project):
        assert (project.root / path).is_file(), (label, path)
    assert project.lock.read_bytes() == lock, label


def test_mcp_integrator_uses_the_recorded_targets(tmp_path: Path, apm_binary_path: Path) -> None:
    """``install --mcp`` resolves targets through the same owner (core/target_detection.py)."""
    project = _clean_checkout(tmp_path, apm_binary_path)

    result = project.run("install", "--mcp", "foo", "--", "echo", "hi")
    assert result.returncode == 0, evidence(result)
    assert FALLBACK in collapsed(result.stdout + result.stderr), evidence(result)
    config = json.loads((project.root / ".mcp.json").read_text("utf-8"))
    assert "foo" in config["mcpServers"], config


def test_several_detected_harnesses_deploy_their_union(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6607 T3 (QL rule (e); was test_ambiguous_harness_keeps_exit_two): two detected
    harnesses deploy to their union, never an exit-2 stop; detection still wins over
    the recorded fallback. Outside git no file can be staged, so nothing is personal."""
    project = _clean_checkout(tmp_path, apm_binary_path)
    (project.root / ".claude").mkdir()
    (project.root / ".cursor").mkdir()

    result = project.run("install")
    output = collapsed(result.stdout + result.stderr)
    assert result.returncode == 0, evidence(result)
    assert "recorded in apm.lock.yaml" not in output, evidence(result)
    assert "Targets: claude, cursor (source: auto-detect from" in output, evidence(result)
    assert "yours" not in output, evidence(result)
    assert {"claude", "cursor"} <= {row["target"] for row in project.data()["deployments"]}


def test_unknown_recorded_target_keeps_exit_two(tmp_path: Path, apm_binary_path: Path) -> None:
    """Recorded names are validated like ``--target``; an unknown one is never trusted."""
    project = _clean_checkout(tmp_path, apm_binary_path)
    data = project.data()
    for row in data["deployments"]:
        row["target"] = "future-harness"
    project.write_data(data)
    before = project.tree()

    result = project.run("install")
    assert result.returncode == 2, evidence(result)
    assert "recorded in apm.lock.yaml" not in collapsed(result.stdout + result.stderr)
    assert not changed(before, project.tree())


@pytest.mark.parametrize("winner", ["declared", "detected"])
def test_declared_and_detected_targets_win_first(
    tmp_path: Path, apm_binary_path: Path, winner: str
) -> None:
    project = _clean_checkout(tmp_path, apm_binary_path)
    if winner == "declared":
        project.targets = ("copilot",)
        project.write_manifest()
    else:
        (project.root / ".claude").mkdir()

    result = project.run("install")
    assert result.returncode == 0, evidence(result)
    assert "recorded in apm.lock.yaml" not in collapsed(result.stdout + result.stderr)
    expected = "copilot" if winner == "declared" else "claude"
    assert f"Targets: {expected} (source: " in collapsed(result.stdout), evidence(result)


@pytest.mark.parametrize("case", ["unsupported-version", "unknown-kind"])
def test_fallback_on_an_unreadable_lockfile_exits_one(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """Security fold 6: the fallback never trusts a lockfile it cannot read."""
    project = _clean_checkout(tmp_path, apm_binary_path)
    project.edit_lock(UNREADABLE[case])
    before = project.tree()

    result = project.run("install")
    assert result.returncode == 1, evidence(result)
    assert "using targets recorded in apm.lock.yaml" not in collapsed(result.stdout + result.stderr)
    assert_no_move_aside(result)
    assert not changed(before, project.tree())
