"""Gitignore exemption scope for ledger-recorded skill files (#7760).

Runs a real ``git init`` + ``git check-ignore``, so it lives in
tests/integration marked component, not tests/unit.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I8")]


def test_external_target_relative_file_not_suppressed_by_repo_gitignore(
    tmp_path: Path,
) -> None:
    """A repo ``skills/`` ignore rule cannot exempt an external file."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.policy.ci_checks import _check_deployed_files_present

    project = tmp_path / "repo"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True, timeout=30)
    (project / ".gitignore").write_text("skills/\n", encoding="utf-8")
    external_root = tmp_path / "claude-config"
    external_root.mkdir()
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        "  deployed_files: []\n"
        "deployments:\n"
        "- kind: target-relative\n"
        "  target: claude\n"
        "  value: 'skills/review/SKILL.md'\n"
        "  runtime: null\n"
        "  scope: user\n"
        "  owners: [owner/repo]\n"
        "  active_owner: owner/repo\n"
        "  content_hash: null\n",
        encoding="utf-8",
    )
    external = replace(KNOWN_TARGETS["claude"], resolved_deploy_root=external_root)

    lock = LockFile.read(get_lockfile_path(project))
    result = _check_deployed_files_present(project, lock, [external])

    assert not result.passed
    assert "skill 'review' is missing shipped file skills/review/SKILL.md" in result.message


def test_same_value_under_two_roots_gitignore_hides_only_the_repo_one(
    tmp_path: Path,
) -> None:
    """(Target, value) identity survives gitignore filtering (#8057 review).

    The same target-relative value under an in-repo root (gitignored)
    and an external root (missing) must still fail for the external
    file; value-only deduplication hid it behind the repo one.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.policy.ci_checks import _check_deployed_files_present

    project = tmp_path / "repo"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True, timeout=30)
    (project / ".gitignore").write_text("skills/\n", encoding="utf-8")
    external_root = tmp_path / "codex-config"
    external_root.mkdir()
    rows = "".join(
        f"- kind: target-relative\n"
        f"  target: {target}\n"
        "  value: 'skills/review/SKILL.md'\n"
        "  runtime: null\n"
        "  scope: user\n"
        "  owners: [owner/repo]\n"
        "  active_owner: owner/repo\n"
        "  content_hash: null\n"
        for target in ("claude", "codex")
    )
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        "  deployed_files: []\n"
        "deployments:\n" + rows,
        encoding="utf-8",
    )
    targets = [
        replace(KNOWN_TARGETS["claude"], resolved_deploy_root=project),
        replace(KNOWN_TARGETS["codex"], resolved_deploy_root=external_root),
    ]
    assert not (project / "skills" / "review" / "SKILL.md").exists()
    assert not (external_root / "skills" / "review" / "SKILL.md").exists()

    lock = LockFile.read(get_lockfile_path(project))
    result = _check_deployed_files_present(project, lock, targets)

    assert not result.passed
    assert "skill 'review' is missing shipped file skills/review/SKILL.md" in result.message
    assert result.details == ["skills/review/SKILL.md"]
