"""Regression tests for BaseIntegrator.check_collision() -- managed_files=None semantics.

Covers the latent defect where managed_files=None bypassed collision detection
entirely, silently overwriting user-authored governance files on first install.

After the fix, None is treated as an empty set: no file is managed, so any
pre-existing file at the target path is a collision (protected from overwrite).

Scenarios:
    1. managed_files=None + file exists + force=False  -> collision (True)
    2. managed_files=None + file absent               -> no collision (False)
    3. managed_files=set() + file exists + force=False -> collision (True)
    4. managed_files contains rel_path + file exists  -> no collision (False)
    5. Integration: integrate_instructions_for_target skips hand-rolled file
       when managed_files=None and the file already exists on disk.
"""

import os
from datetime import datetime
from pathlib import Path

import pytest

from apm_cli.integration.base_integrator import BaseIntegrator
from apm_cli.integration.instruction_integrator import InstructionIntegrator
from apm_cli.models.apm_package import APMPackage, GitReferenceType, PackageInfo, ResolvedReference
from apm_cli.utils.path_security import PathTraversalError

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_package_info(package_dir: Path, name: str = "test-pkg") -> PackageInfo:
    """Build a minimal PackageInfo for use in integration-level tests."""
    package = APMPackage(
        name=name,
        version="1.0.0",
        package_path=package_dir,
        source=f"github.com/test/{name}",
    )
    resolved_ref = ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit="abc123",
        ref_name="main",
    )
    return PackageInfo(
        package=package,
        install_path=package_dir,
        resolved_reference=resolved_ref,
        installed_at=datetime.now().isoformat(),
    )


# ---------------------------------------------------------------------------
# Unit-level: check_collision seam
# ---------------------------------------------------------------------------


class TestCheckCollisionNoneSemantics:
    """managed_files=None must behave identically to managed_files=set()."""

    def test_none_with_existing_file_no_force_is_collision(self, tmp_path: Path) -> None:
        """managed_files=None + file exists + force=False -> collision detected."""
        target = tmp_path / "handrolled.instructions.md"
        target.write_text("# hand-rolled content")

        result = BaseIntegrator.check_collision(
            target, ".github/instructions/handrolled.instructions.md", None, False
        )

        assert result is True, "None managed_files must NOT bypass collision detection"

    def test_none_with_absent_file_no_collision(self, tmp_path: Path) -> None:
        """managed_files=None + file absent -> safe to deploy (no collision)."""
        target = tmp_path / "new.instructions.md"
        # File intentionally not created

        result = BaseIntegrator.check_collision(
            target, ".github/instructions/new.instructions.md", None, False
        )

        assert result is False

    def test_empty_set_with_existing_file_is_collision(self, tmp_path: Path) -> None:
        """managed_files=set() + file exists -> collision.

        Verifies that None-as-empty-set behavior matches an explicit empty set.
        """
        target = tmp_path / "handrolled.instructions.md"
        target.write_text("# hand-rolled content")

        result = BaseIntegrator.check_collision(
            target, ".github/instructions/handrolled.instructions.md", set(), False
        )

        assert result is True

    def test_none_matches_empty_set_for_existing_file(self, tmp_path: Path) -> None:
        """None and set() produce identical results for an existing file."""
        target = tmp_path / "file.instructions.md"
        target.write_text("# content")
        rel = ".github/instructions/file.instructions.md"

        result_none = BaseIntegrator.check_collision(target, rel, None, False)
        result_empty = BaseIntegrator.check_collision(target, rel, set(), False)

        assert result_none == result_empty

    def test_managed_file_in_set_no_collision(self, tmp_path: Path) -> None:
        """File exists AND rel_path is in managed_files -> not a collision (can update)."""
        target = tmp_path / "apm-managed.instructions.md"
        target.write_text("# APM-managed content")
        rel = ".github/instructions/apm-managed.instructions.md"

        result = BaseIntegrator.check_collision(target, rel, {rel}, False)

        assert result is False

    def test_none_force_true_no_collision(self, tmp_path: Path) -> None:
        """force=True always suppresses the collision, even when managed_files=None."""
        target = tmp_path / "handrolled.instructions.md"
        target.write_text("# hand-rolled content")

        result = BaseIntegrator.check_collision(
            target, ".github/instructions/handrolled.instructions.md", None, True
        )

        assert result is False

    def test_empty_directory_is_still_collision_for_generic_callers(self, tmp_path: Path) -> None:
        """#3441 scopes empty-tree tolerance to skills; the generic contract is unchanged."""
        target_dir = tmp_path / "empty_dir"
        target_dir.mkdir()
        result = BaseIntegrator.check_collision(
            target_dir, ".github/agents/empty_dir", set(), False
        )
        assert result is True

    def test_non_empty_directory_is_collision(self, tmp_path: Path) -> None:
        """A directory containing files is a collision when not managed."""
        target_dir = tmp_path / "user_dir"
        target_dir.mkdir()
        (target_dir / "user_file.txt").write_text("user content")
        result = BaseIntegrator.check_collision(target_dir, ".agents/skills/user_dir", set(), False)
        assert result is True


# ---------------------------------------------------------------------------
# Integration-level: instruction integrator flow
# ---------------------------------------------------------------------------


class TestIntegrateInstructionsNoneManagedFiles:
    """End-to-end: hand-rolled file is NOT overwritten when managed_files=None."""

    def test_handrolled_file_skipped_when_managed_files_none(self, tmp_path: Path) -> None:
        """integrate_instructions_for_target must skip a pre-existing file.

        Scenario:
          - Package ships handrolled.instructions.md
          - A hand-rolled copy already exists at .github/instructions/handrolled.instructions.md
          - managed_files=None (first install, no lockfile yet)
          - Expected: the hand-rolled file is NOT in target_paths (not overwritten)
        """
        from apm_cli.integration.targets import KNOWN_TARGETS

        # Set up package with one instruction file
        pkg_dir = tmp_path / "pkg"
        inst_dir = pkg_dir / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "handrolled.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n# APM-provided rules"
        )

        # Pre-existing hand-rolled file at the deploy target
        github_instructions = tmp_path / ".github" / "instructions"
        github_instructions.mkdir(parents=True)
        handrolled_path = github_instructions / "handrolled.instructions.md"
        handrolled_path.write_text("# user-authored content -- must not be overwritten")

        pkg_info = _make_package_info(pkg_dir)
        integrator = InstructionIntegrator()
        copilot = KNOWN_TARGETS["copilot"]

        result = integrator.integrate_instructions_for_target(
            copilot,
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        # The hand-rolled file must NOT appear in target_paths
        assert handrolled_path not in result.target_paths, (
            "Hand-rolled file must be skipped when managed_files=None (treated as empty set)"
        )
        # The original content must be preserved on disk
        assert handrolled_path.read_text() == "# user-authored content -- must not be overwritten"
        # The file should have been counted as skipped
        assert result.files_skipped >= 1

    def test_apm_file_deployed_when_path_is_absent(self, tmp_path: Path) -> None:
        """When no pre-existing file exists, managed_files=None still allows deploy."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        pkg_dir = tmp_path / "pkg"
        inst_dir = pkg_dir / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n# Python rules"
        )

        # Ensure .github exists but the target file does NOT
        (tmp_path / ".github" / "instructions").mkdir(parents=True)

        pkg_info = _make_package_info(pkg_dir)
        integrator = InstructionIntegrator()
        copilot = KNOWN_TARGETS["copilot"]

        result = integrator.integrate_instructions_for_target(
            copilot,
            pkg_info,
            tmp_path,
            force=False,
            managed_files=None,
        )

        deployed = tmp_path / ".github" / "instructions" / "python.instructions.md"
        assert deployed in result.target_paths
        assert result.files_integrated == 1
        assert result.files_skipped == 0


def test_case_only_spelling_of_managed_file_is_not_a_collision(tmp_path: Path) -> None:
    """On case-insensitive filesystems the old spelling is the same APM-owned entry."""
    target_dir = tmp_path / ".github" / "agents"
    target_dir.mkdir(parents=True)
    (target_dir / "Helper.agent.md").write_text("v1")
    managed = {".github/agents/Helper.agent.md"}

    assert not BaseIntegrator.check_collision(
        target_dir / "helper.agent.md", ".github/agents/helper.agent.md", managed, force=False
    )
    (target_dir / "user.agent.md").write_text("mine")
    assert BaseIntegrator.check_collision(
        target_dir / "user.agent.md", ".github/agents/user.agent.md", managed, force=False
    )


def test_collision_check_does_not_scan_the_managed_inventory(tmp_path: Path, monkeypatch) -> None:
    """An unmanaged existing destination costs no per-check inventory scan."""
    from apm_cli.utils import paths

    target_dir = tmp_path / ".github" / "agents"
    target_dir.mkdir(parents=True)
    (target_dir / "user.agent.md").write_text("mine")
    managed = {f".github/agents/a{i}.agent.md" for i in range(5000)}
    calls = {"key": 0}
    real_key = paths._spelling_key
    monkeypatch.setattr(
        paths, "_spelling_key", lambda p: calls.__setitem__("key", calls["key"] + 1) or real_key(p)
    )

    for _ in range(20):
        assert BaseIntegrator.check_collision(
            target_dir / "user.agent.md", ".github/agents/user.agent.md", managed, force=False
        )
    assert calls["key"] < len(managed)


def test_decomposed_stored_directory_still_resolves_to_managed_key(tmp_path: Path) -> None:
    """HFS+ stores names decomposed; the precomposed managed key still owns the entry."""
    import unicodedata

    stored_dir = tmp_path / ".github" / unicodedata.normalize("NFD", "r\u00e9sum\u00e9")
    stored_dir.mkdir(parents=True)
    (stored_dir / "Guide.md").write_text("v1")
    managed = {".github/r\u00e9sum\u00e9/Guide.md"}
    target = tmp_path / ".github" / "r\u00e9sum\u00e9" / "guide.md"

    collision = BaseIntegrator.check_collision(
        target, ".github/r\u00e9sum\u00e9/guide.md", managed, force=False
    )

    # On case- and normalization-insensitive filesystems (macOS, Windows) the
    # entry is the managed file; elsewhere the path does not exist at all.
    assert collision is False


class TestLinkedDestination:
    """A symlinked destination is refused regardless of ownership or force."""

    def _link(self, tmp_path: Path, *, dangling: bool) -> Path:
        target = tmp_path / "outside.md"
        if not dangling:
            target.write_text("outside\n", encoding="utf-8")
        link = tmp_path / "deployed.md"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("symlinks are unavailable")
        return link

    @pytest.mark.parametrize("dangling", [True, False])
    @pytest.mark.parametrize("force", [True, False])
    def test_linked_destination_is_refused(self, tmp_path: Path, dangling: bool, force: bool):
        link = self._link(tmp_path, dangling=dangling)

        with pytest.raises(PathTraversalError, match="symlinked destination"):
            BaseIntegrator.check_collision(link, "deployed.md", {"deployed.md"}, force)

        assert (tmp_path / "outside.md").exists() is not dangling


def test_an_absolute_key_is_probed_without_indexing_past_its_parents(tmp_path: Path) -> None:
    """#5928 (AUD N1): a user root outside HOME records absolute keys; an existing
    unmanaged file is a collision, and a case-only spelling of a managed one is not."""
    target_dir = tmp_path / "xdg" / "opencode" / "agents"
    target_dir.mkdir(parents=True)
    (target_dir / "user.md").write_text("mine")
    user_key = (target_dir / "user.md").as_posix()
    assert BaseIntegrator.check_collision(target_dir / "user.md", user_key, set(), force=False)

    (target_dir / "Helper.md").write_text("v1")
    managed = {(target_dir / "Helper.md").as_posix()}
    asked = target_dir / "helper.md"
    assert BaseIntegrator.check_collision(asked, asked.as_posix(), managed, force=False) is False


def _git_repo_with(tmp_path: Path, rel: str, *, tracked: bool) -> Path:
    import subprocess

    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ["PATH"]}
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=env)
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# The team's own rule.\n", encoding="utf-8")
    if tracked:
        subprocess.run(["git", "-C", str(tmp_path), "add", rel], check=True, env=env)
    return path


@pytest.mark.parametrize("tracked", [True, False], ids=["tracked", "untracked"])
def test_with_no_invocation_scope_force_never_overwrites_a_tracked_file(
    tmp_path: Path, tracked: bool
) -> None:
    # #6608 QL F-E (1): the personal tracked-file marks live in the invocation memo, so
    # with no scope the guard fails closed: under --force it asks git, keeps a tracked
    # file and names it once. An untracked file is still overwritten (the control).
    from apm_cli.core.invocation_memo import invocation_active
    from apm_cli.utils.diagnostics import DiagnosticCollector

    rel = ".cursor/rules/p.mdc"
    path = _git_repo_with(tmp_path, rel, tracked=tracked)
    diagnostics = DiagnosticCollector()
    assert not invocation_active()

    kept = BaseIntegrator.check_collision(path, rel, set(), True, diagnostics=diagnostics)

    lines = [d.message for d in diagnostics._diagnostics]
    if tracked:
        assert kept is True
        assert len(lines) == 1 and rel in lines[0] and "even with --force" in lines[0]
    else:
        assert kept is False and lines == []


def test_in_a_scope_with_no_personal_marks_force_still_overwrites_a_tracked_file(
    tmp_path: Path,
) -> None:
    # Inside a command the marks are exact: a team --force over a tracked file APM does
    # not manage is unchanged by the personal guard (no probe runs).
    from apm_cli.core.invocation_memo import invocation_scope

    rel = ".cursor/rules/p.mdc"
    path = _git_repo_with(tmp_path, rel, tracked=True)
    with invocation_scope():
        kept = BaseIntegrator.check_collision(path, rel, set(), True)
    assert kept is False
