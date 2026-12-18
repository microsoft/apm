"""Unit tests for skill_path_migration module.

Tests the three core functions:
- detect_legacy_skill_deployments: lockfile scanning
- check_collisions: collision detection
- execute_migration: deletion + lockfile update
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.skill_path_migration import (
    MigrationPlan,
    MigrationResult,
    check_collisions,
    detect_legacy_skill_deployments,
    execute_migration,
)
from apm_cli.integration.skill_layout import legacy_skill_roots, legacy_skill_split
from tests.utils.deployment_evidence import no_evidence, receipted_evidence

# ---------------------------------------------------------------------------
# Lightweight stubs -- avoid importing the real lockfile module
# ---------------------------------------------------------------------------


@dataclass
class _StubDep:
    deployed_files: list[str] = field(default_factory=list)
    deployed_file_hashes: dict[str, str] = field(default_factory=dict)


@dataclass
class _StubLockFile:
    dependencies: dict[str, _StubDep] = field(default_factory=dict)
    local_deployed_files: list[str] = field(default_factory=list)
    local_deployed_file_hashes: dict[str, str] = field(default_factory=dict)

    def get_dependency(self, key: str) -> _StubDep | None:
        return self.dependencies.get(key)

    def rename_local_deployed_path(self, old_value: str, new_value: str) -> None:
        if old_value not in self.local_deployed_files:
            return
        self.local_deployed_files = [
            value for value in self.local_deployed_files if value != old_value
        ]
        if new_value not in self.local_deployed_files:
            self.local_deployed_files.append(new_value)
        if old_value in self.local_deployed_file_hashes:
            old_hash = self.local_deployed_file_hashes.pop(old_value)
            self.local_deployed_file_hashes.setdefault(new_value, old_hash)


# ===================================================================
# Legacy skill roots derived from KNOWN_TARGETS (#5830)
# ===================================================================


class TestLegacySkillRoots:
    """Legacy roots come from the target table, per scope, never a pattern."""

    @pytest.mark.parametrize(
        ("path", "alias"),
        [
            (".github/skills/my-skill/SKILL.md", ".agents/skills/my-skill/SKILL.md"),
            (".cursor/skills/review/SKILL.md", ".agents/skills/review/SKILL.md"),
            (".opencode/skills/deep/nested/file.md", ".agents/skills/deep/nested/file.md"),
            (".gemini/skills/lint/SKILL.md", ".agents/skills/lint/SKILL.md"),
            (".windsurf/skills/cascade/SKILL.md", ".agents/skills/cascade/SKILL.md"),
            # --legacy-skill-paths deploys Codex skills under its own root.
            (".codex/skills/my-skill/SKILL.md", ".agents/skills/my-skill/SKILL.md"),
            # APM <= 0.11 recorded a skill as its directory.
            (".github/skills/foo/", ".agents/skills/foo"),
        ],
    )
    def test_project_legacy_paths_map_to_the_converged_root(self, path: str, alias: str) -> None:
        split = legacy_skill_split(path, legacy_skill_roots(user_scope=False))
        assert split is not None
        assert f"{split[0]}/{split[1]}" == alias

    @pytest.mark.parametrize(
        "path",
        [
            ".agents/skills/my-skill/SKILL.md",  # converged, not legacy
            ".claude/skills/my-skill/SKILL.md",  # Claude excluded
            ".github/instructions/foo.md",  # not skills
            ".cursor/agents/something.md",  # not skills
            "skills/my-skill/SKILL.md",  # no dot-prefix
            ".github/skills.bak/foo/SKILL.md",
            "./.github/skills/foo/SKILL.md",
            ".github/skills/",
        ],
    )
    def test_rejects_non_legacy(self, path: str) -> None:
        assert legacy_skill_split(path, legacy_skill_roots(user_scope=False)) is None

    def test_user_scope_roots_include_the_copilot_home_root(self) -> None:
        roots = dict(legacy_skill_roots(user_scope=True))
        assert roots[".copilot/skills"] == ".agents/skills"
        assert roots[".cursor/skills"] == ".agents/skills"
        # OpenCode user skills converge on ~/.agents/skills, which it reads (#5831).
        assert roots[".config/opencode/skills"] == ".agents/skills"
        assert ".claude/skills" not in roots


# ===================================================================
# detect_legacy_skill_deployments
# ===================================================================


class TestDetectLegacySkillDeployments:
    """Tests for lockfile scanning."""

    def test_empty_lockfile(self, tmp_path: Path) -> None:
        lf = _StubLockFile()
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        assert plans == []

    def test_no_legacy_paths(self, tmp_path: Path) -> None:
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(deployed_files=[".agents/skills/foo/SKILL.md"]),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        assert plans == []

    def test_detects_github_legacy(self, tmp_path: Path) -> None:
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[
                        ".github/skills/my-skill/SKILL.md",
                        ".agents/skills/my-skill/SKILL.md",  # new path -- ignored
                    ]
                ),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        assert len(plans) == 1
        assert plans[0].src_path == ".github/skills/my-skill/SKILL.md"
        assert plans[0].dst_path == ".agents/skills/my-skill/SKILL.md"
        assert plans[0].dep_name == "pkg-a"

    def test_detects_multiple_clients(self, tmp_path: Path) -> None:
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[
                        ".github/skills/s1/SKILL.md",
                        ".cursor/skills/s1/SKILL.md",
                        ".opencode/skills/s1/SKILL.md",
                        ".gemini/skills/s1/SKILL.md",
                    ]
                ),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        assert len(plans) == 4
        for plan in plans:
            assert plan.dst_path == ".agents/skills/s1/SKILL.md"

    def test_ignores_claude_and_migrates_codex_legacy_layout(self, tmp_path: Path) -> None:
        """Claude keeps its own root; --legacy-skill-paths put Codex skills in .codex/skills."""
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[
                        ".claude/skills/s1/SKILL.md",
                        ".codex/skills/s1/SKILL.md",
                    ]
                ),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        assert [(p.src_path, p.dst_path) for p in plans] == [
            (".codex/skills/s1/SKILL.md", ".agents/skills/s1/SKILL.md")
        ]

    def test_multiple_deps(self, tmp_path: Path) -> None:
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(deployed_files=[".github/skills/s1/SKILL.md"]),
                "pkg-b": _StubDep(deployed_files=[".cursor/skills/s2/SKILL.md"]),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        assert len(plans) == 2
        dep_names = {p.dep_name for p in plans}
        assert dep_names == {"pkg-a", "pkg-b"}


# ===================================================================
# check_collisions
# ===================================================================


class TestCheckCollisions:
    """Tests for collision detection."""

    def test_no_collision_when_dst_missing(self, tmp_path: Path) -> None:
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]
        # Source exists, destination does not.
        src = tmp_path / ".github/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("content")
        assert check_collisions(plans, tmp_path) == []

    def test_no_collision_when_identical_content(self, tmp_path: Path) -> None:
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]
        src = tmp_path / ".github/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("same content")
        dst = tmp_path / ".agents/skills/s1/SKILL.md"
        dst.parent.mkdir(parents=True)
        dst.write_text("same content")
        assert check_collisions(plans, tmp_path) == []

    def test_collision_when_different_content(self, tmp_path: Path) -> None:
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]
        src = tmp_path / ".github/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("old content")
        dst = tmp_path / ".agents/skills/s1/SKILL.md"
        dst.parent.mkdir(parents=True)
        dst.write_text("new content")
        collisions = check_collisions(plans, tmp_path)
        assert len(collisions) == 1
        assert "pkg-a" in collisions[0]

    def test_no_collision_when_src_missing(self, tmp_path: Path) -> None:
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]
        # Only destination exists.
        dst = tmp_path / ".agents/skills/s1/SKILL.md"
        dst.parent.mkdir(parents=True)
        dst.write_text("content")
        assert check_collisions(plans, tmp_path) == []


# ===================================================================
# execute_migration
# ===================================================================


class TestExecuteMigration:
    """Tests for the migration executor."""

    def test_deletes_legacy_file(self, tmp_path: Path) -> None:
        """Deletes old file and updates lockfile deployed_files."""
        src = tmp_path / ".github/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("content")

        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[".github/skills/s1/SKILL.md"],
                    deployed_file_hashes={".github/skills/s1/SKILL.md": "sha256:abc"},
                ),
            }
        )
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]

        result = execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        assert not src.exists()
        assert ".github/skills/s1/SKILL.md" not in lf.dependencies["pkg-a"].deployed_files
        assert ".agents/skills/s1/SKILL.md" in lf.dependencies["pkg-a"].deployed_files
        assert result.deleted == [".github/skills/s1/SKILL.md"]
        assert "pkg-a" in result.updated_deps

    def test_keeps_legacy_file_without_deployment_evidence(self, tmp_path: Path) -> None:
        """A lockfile row alone never authorizes deleting the legacy path (#3701)."""
        src = tmp_path / ".github/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("content")
        lf = _StubLockFile(
            dependencies={"pkg-a": _StubDep(deployed_files=[".github/skills/s1/SKILL.md"])}
        )
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]

        result = execute_migration(plans, lf, tmp_path, evidence=no_evidence(tmp_path))

        assert src.exists()
        assert result.deleted == []
        assert result.failed == [".github/skills/s1/SKILL.md"]
        assert lf.dependencies["pkg-a"].deployed_files == [".github/skills/s1/SKILL.md"]

    def test_migrates_hash_entry(self, tmp_path: Path) -> None:
        """Content hash is migrated from old key to new key."""
        src = tmp_path / ".cursor/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("content")

        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[".cursor/skills/s1/SKILL.md"],
                    deployed_file_hashes={".cursor/skills/s1/SKILL.md": "sha256:def"},
                ),
            }
        )
        plans = [
            MigrationPlan(
                src_path=".cursor/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]

        execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        hashes = lf.dependencies["pkg-a"].deployed_file_hashes
        assert ".cursor/skills/s1/SKILL.md" not in hashes
        assert hashes[".agents/skills/s1/SKILL.md"] == "sha256:def"

    def test_skips_missing_file(self, tmp_path: Path) -> None:
        """If legacy file is already gone, still update lockfile."""
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[".github/skills/s1/SKILL.md"],
                ),
            }
        )
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]

        result = execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        assert result.skipped_no_file == [".github/skills/s1/SKILL.md"]
        assert result.deleted == []
        assert ".agents/skills/s1/SKILL.md" in lf.dependencies["pkg-a"].deployed_files

    def test_cleans_empty_parent_dirs(self, tmp_path: Path) -> None:
        """After deleting the file, empty parent dirs are removed."""
        src = tmp_path / ".opencode/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("content")

        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(deployed_files=[".opencode/skills/s1/SKILL.md"]),
            }
        )
        plans = [
            MigrationPlan(
                src_path=".opencode/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]

        execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        assert not (tmp_path / ".opencode/skills/s1").exists()
        assert not (tmp_path / ".opencode/skills").exists()
        # .opencode/ dir itself may or may not exist depending on other content

    def test_idempotent_dst_already_in_deployed_files(self, tmp_path: Path) -> None:
        """If dst_path is already in deployed_files, don't duplicate it."""
        src = tmp_path / ".github/skills/s1/SKILL.md"
        src.parent.mkdir(parents=True)
        src.write_text("content")

        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[
                        ".github/skills/s1/SKILL.md",
                        ".agents/skills/s1/SKILL.md",  # Already present from integrate phase
                    ]
                ),
            }
        )
        plans = [
            MigrationPlan(
                src_path=".github/skills/s1/SKILL.md",
                dst_path=".agents/skills/s1/SKILL.md",
                dep_name="pkg-a",
            ),
        ]

        result = execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        files = lf.dependencies["pkg-a"].deployed_files
        assert files.count(".agents/skills/s1/SKILL.md") == 1
        assert ".github/skills/s1/SKILL.md" not in files
        assert len(result.deleted) == 1

    def test_multiple_clients_same_dep(self, tmp_path: Path) -> None:
        """Multiple legacy paths for the same dep are all migrated."""
        for client in ("github", "cursor", "opencode", "gemini"):
            p = tmp_path / f".{client}/skills/s1/SKILL.md"
            p.parent.mkdir(parents=True)
            p.write_text("content")

        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[
                        ".github/skills/s1/SKILL.md",
                        ".cursor/skills/s1/SKILL.md",
                        ".opencode/skills/s1/SKILL.md",
                        ".gemini/skills/s1/SKILL.md",
                    ]
                ),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        result = execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        assert len(result.deleted) == 4
        files = lf.dependencies["pkg-a"].deployed_files
        assert ".agents/skills/s1/SKILL.md" in files
        # All legacy paths removed:
        for client in ("github", "cursor", "opencode", "gemini"):
            assert f".{client}/skills/s1/SKILL.md" not in files

    def test_no_plans_noop(self, tmp_path: Path) -> None:
        """execute_migration with empty plans returns empty result."""
        lf = _StubLockFile()
        result = execute_migration([], lf, tmp_path, evidence=no_evidence(tmp_path))
        assert result == MigrationResult()


# ===================================================================
# Path-traversal security tests (H9)
# ===================================================================


class TestPathTraversalRejection:
    """Ensure path-traversal attempts are rejected at plan creation and execution."""

    def test_detect_rejects_path_traversal_in_lockfile_entry(self, tmp_path: Path) -> None:
        """Lockfile entry with .. segments must NOT appear in the plan."""
        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(
                    deployed_files=[".cursor/skills/x/../../../etc/passwd"],
                ),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        # The traversal entry should have been rejected:
        assert len(plans) == 0

    def test_execute_rejects_path_traversal_at_unlink(self, tmp_path: Path) -> None:
        """A MigrationPlan whose src_path resolves outside project_root must not delete."""

        # Create a file outside the project root to serve as the "escape" target.
        outer = tmp_path / "outer" / "victim.txt"
        outer.parent.mkdir(parents=True)
        outer.write_text("should survive")

        project = tmp_path / "project"
        project.mkdir()
        # Construct a plan that would resolve outside project_root.
        evil_plan = MigrationPlan(
            src_path="../outer/victim.txt",
            dst_path=".agents/skills/evil/SKILL.md",
            dep_name="pkg-evil",
        )
        lf = _StubLockFile(
            dependencies={
                "pkg-evil": _StubDep(deployed_files=["../outer/victim.txt"]),
            }
        )

        # ensure_path_within should prevent deletion; the file is outside project.
        result = execute_migration(
            [evil_plan], lf, project, evidence=receipted_evidence(tmp_path, deploy_root=project)
        )
        assert outer.exists(), "File outside project_root must NOT be deleted"
        assert result.deleted == []
        assert result.failed == ["../outer/victim.txt"]


# ===================================================================
# Mixed-content parent dir preservation (H10)
# ===================================================================


class TestMixedContentParentDir:
    """Ensure non-empty parent dirs are preserved after migration."""

    def test_preserves_nonempty_parent_dir(self, tmp_path: Path) -> None:
        """Delete .cursor/skills/s1/ but keep .cursor/rules/foo.md and .cursor/ itself."""
        # Legacy skill:
        skill = tmp_path / ".cursor/skills/s1/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("content")

        # Foreign file under .cursor/:
        foreign = tmp_path / ".cursor/rules/foo.md"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("keep me")

        lf = _StubLockFile(
            dependencies={
                "pkg-a": _StubDep(deployed_files=[".cursor/skills/s1/SKILL.md"]),
            }
        )
        plans = detect_legacy_skill_deployments(lf, tmp_path)
        result = execute_migration(plans, lf, tmp_path, evidence=receipted_evidence(tmp_path))

        assert len(result.deleted) == 1
        # Skill dir should be cleaned up:
        assert not (tmp_path / ".cursor/skills/s1").exists()
        assert not (tmp_path / ".cursor/skills").exists()
        # Foreign file and .cursor/ must survive:
        assert foreign.exists()
        assert (tmp_path / ".cursor").exists()


class TestUnrecordedLegacySweep:
    """#5830: the sweep's cost and its fail-closed refusals."""

    def test_stat_budget(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """One scandir per legacy root and no per-name stat, whatever the skill count."""
        import apm_cli.install.skill_path_migration as migration

        names = tuple(f"skill-{i}" for i in range(50))
        deployed = {"pkg-a": [f".agents/skills/{n}/SKILL.md" for n in names]}
        calls: list[str] = []
        stats: list[str] = []
        real_os = migration.os

        class _CountingOs:
            """The module's ``os`` with scandir and stat calls counted (never the global one)."""

            def __getattr__(self, name: str):
                return getattr(real_os, name)

            def scandir(self, path, *args, **kwargs):
                calls.append(str(path))
                return real_os.scandir(path, *args, **kwargs)

            def lstat(self, path, *args, **kwargs):
                stats.append(str(path))
                return real_os.lstat(path, *args, **kwargs)

            def stat(self, path, *args, **kwargs):
                stats.append(str(path))
                return real_os.stat(path, *args, **kwargs)

        monkeypatch.setattr(migration, "os", _CountingOs())
        roots = legacy_skill_roots(user_scope=False)
        assert migration.detect_unrecorded_legacy_skill_dirs(tmp_path, roots, deployed, []) == []
        assert len(calls) == len(roots)
        assert stats == []
        (tmp_path / ".cursor" / "skills" / "skill-3").mkdir(parents=True)
        (tmp_path / ".cursor" / "skills" / "unrelated").mkdir()
        (tmp_path / ".cursor" / "skills" / "skill-4").symlink_to(tmp_path, target_is_directory=True)
        plans = migration.detect_unrecorded_legacy_skill_dirs(tmp_path, roots, deployed, [])
        assert [(p.src_path, p.dst_path, p.recorded) for p in plans] == [
            (".cursor/skills/skill-3", ".agents/skills/skill-3", False)
        ]
        recorded = [".cursor/skills/skill-3"]
        assert (
            migration.detect_unrecorded_legacy_skill_dirs(tmp_path, roots, deployed, recorded) == []
        )

    def test_unrecorded_folder_outside_the_project_is_kept_not_retried(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "project"
        outside = tmp_path / "outside"
        (outside / "skills" / "alpha").mkdir(parents=True)
        (outside / "skills" / "alpha" / "SKILL.md").write_text("x\n", encoding="utf-8")
        project.mkdir()
        (project / ".github").symlink_to(outside, target_is_directory=True)
        plan = MigrationPlan(
            src_path=".github/skills/alpha",
            dst_path=".agents/skills/alpha",
            dep_name="pkg-a",
            recorded=False,
        )
        result = execute_migration([plan], _StubLockFile(), project, evidence=no_evidence(project))
        assert result.kept == [".github/skills/alpha"]
        assert result.failed == []
        assert (outside / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "x\n"

    def test_unrecorded_removal_error_is_not_reported_as_a_link(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import apm_cli.install.skill_path_migration as migration

        name = "caf\u00e9-skill"  # a non-ASCII skill folder name
        folder = tmp_path / ".cursor" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("x\n", encoding="utf-8")
        plan = MigrationPlan(
            src_path=f".cursor/skills/{name}",
            dst_path=f".agents/skills/{name}",
            dep_name="pkg-a",
            recorded=False,
        )

        def denied(path, *_args, **_kwargs):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(migration, "safe_rmtree", denied)
        evidence = receipted_evidence(tmp_path / ".cursor" / "skills", deploy_root=tmp_path)
        result = execute_migration([plan], _StubLockFile(), tmp_path, evidence=evidence)
        output = capsys.readouterr()
        text = output.out + output.err
        assert result.kept == [plan.src_path]
        assert result.failed == []
        assert "could not remove it (Permission denied)" in text
        assert migration.LINKED_REASON not in text
        assert text.isascii(), text


class TestLinkedBelow:
    """#5830: retirement never deletes through a link, at either scope."""

    def test_a_link_the_user_owns_counts(self, tmp_path: Path) -> None:
        from apm_cli.integration.skill_layout import linked_below

        home = tmp_path / "home"
        dotfiles = home / "dotfiles" / "skills"
        (dotfiles / "alpha").mkdir(parents=True)
        (home / ".copilot").mkdir()
        (home / ".copilot" / "skills").symlink_to(dotfiles, target_is_directory=True)
        (home / ".cursor" / "skills" / "alpha").mkdir(parents=True)
        assert linked_below(home, home / ".copilot" / "skills" / "alpha")
        assert not linked_below(home, home / ".cursor" / "skills" / "alpha")
        assert not linked_below(home, home / ".gemini" / "skills" / "alpha")  # missing
        assert linked_below(home, tmp_path / "elsewhere" / "alpha")  # outside the root


@pytest.mark.parametrize("declared", [True, False], ids=["nested-source", "control"])
def test_a_legacy_bundle_holding_a_declared_source_is_never_migrated_away(
    tmp_path: Path, declared: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unrecorded legacy ``.github/skills/bundle`` whose bytes the receipts prove is
    still kept when a local source the project declares sits below it (#6553): the
    folder removal would delete that source. Without one, it migrates (control)."""

    from apm_cli.core.invocation_memo import invocation_scope

    root = tmp_path / "project"
    bundle = root / ".github" / "skills" / "bundle"
    (bundle / "inner").mkdir(parents=True)
    (bundle / "SKILL.md").write_text("---\nname: bundle\ndescription: b\n---\n", encoding="utf-8")
    inner = bundle / "inner" / "SKILL.md"
    inner.write_bytes(b"---\nname: inner\ndescription: the user's source\n---\n")
    deps = "  apm:\n    - path: ./.github/skills/bundle/inner\n" if declared else "  apm: []\n"
    (root / "apm.yml").write_text(
        f"name: c\nversion: 1.0.0\ndependencies:\n{deps}", encoding="utf-8"
    )
    evidence = receipted_evidence(bundle)
    plan = MigrationPlan(".github/skills/bundle", ".agents/skills/bundle", "", recorded=False)

    with invocation_scope():
        result = execute_migration([plan], _StubLockFile(), root, evidence=evidence)

    assert inner.exists() is declared, result
    assert bundle.exists() is declared, result
    named = capsys.readouterr().out.count("it holds a local source apm.yml declares")
    assert named == (1 if declared else 0)
    if declared:
        assert inner.read_bytes() == b"---\nname: inner\ndescription: the user's source\n---\n"
        assert result.deleted == [], result
    else:
        assert result.deleted == [".github/skills/bundle"], result


def test_an_undeclared_former_source_in_a_kept_legacy_bundle_survives_a_later_migration(
    tmp_path: Path,
) -> None:
    """Keeping a legacy bundle for the declared source inside it retires that source's
    deployment receipts (never its bytes): once the user undeclares it, a later install
    whose sweep finds the bundle again cannot prove the former source APM's (#6553)."""

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.models.apm_package import clear_apm_yml_cache
    from tests.utils.deployment_evidence import seed_receipts

    root = tmp_path / "project"
    bundle = root / ".github" / "skills" / "bundle"
    (bundle / "inner").mkdir(parents=True)
    (bundle / "SKILL.md").write_text("---\nname: bundle\ndescription: b\n---\n", encoding="utf-8")
    inner = bundle / "inner" / "SKILL.md"
    source_bytes = b"---\nname: inner\ndescription: the user's source\n---\n"
    inner.write_bytes(source_bytes)
    seed_receipts(root, [bundle / "SKILL.md", inner], target="copilot", owner="pkgs/bundle")
    manifest = root / "apm.yml"
    manifest.write_text(
        "name: c\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./.github/skills/bundle/inner\n",
        encoding="utf-8",
    )
    plan = MigrationPlan(".github/skills/bundle", ".agents/skills/bundle", "", recorded=False)

    def evidence() -> DeploymentEvidence:
        return DeploymentEvidence.collect(
            root, user_scope=False, lockfile=None, lockfile_root=root, diagnostics=None, kept=()
        )

    with invocation_scope():  # the install that keeps the bundle for its declared source
        kept = execute_migration([plan], _StubLockFile(), root, evidence=evidence())
    assert kept.deleted == [] and kept.kept == [".github/skills/bundle"], kept

    manifest.write_text("name: c\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="utf-8")
    clear_apm_yml_cache()
    with invocation_scope():  # a later install, the source undeclared
        result = execute_migration([plan], _StubLockFile(), root, evidence=evidence())

    assert inner.read_bytes() == source_bytes, result
    assert ".github/skills/bundle" not in result.deleted, result
    assert (bundle / "SKILL.md").is_file(), result


def test_a_bundle_reinstall_never_migrates_a_declared_source_away(tmp_path: Path) -> None:
    """``apm install <bundle>`` migrates legacy skills through the same deletion owner:
    a ``.github/skills/review`` the lock records as the bundle's legacy deployment, now a
    declared local source, is kept with its bytes, its folder named once (#6553)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.skill_path_migration import migrate_bundle_legacy_skills

    root = tmp_path / "project"
    legacy = root / ".github" / "skills" / "review"
    legacy.mkdir(parents=True)
    skill = legacy / "SKILL.md"
    source_bytes = b"---\nname: review\ndescription: now the user's source\n---\n"
    skill.write_bytes(source_bytes)
    (root / ".agents" / "skills" / "review").mkdir(parents=True)
    (root / ".agents" / "skills" / "review" / "SKILL.md").write_bytes(source_bytes)
    (root / "apm.yml").write_text(
        "name: c\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./.github/skills/review\n",
        encoding="utf-8",
    )
    lock = _StubLockFile(
        dependencies={"acme/bundle": _StubDep(deployed_files=[".github/skills/review/SKILL.md"])}
    )

    with invocation_scope():
        failed = migrate_bundle_legacy_skills(
            lock,
            root,
            receipted_evidence(legacy),
            SimpleNamespace(render_summary=lambda: None),
            None,
            user_scope=False,
        )

    assert skill.read_bytes() == source_bytes, failed
    assert failed == []


def _legacy_bundle_world(tmp_path: Path):
    """A legacy bundle whose SKILL.md a receipt proves and whose inner/ (a released former
    source) no receipt proves; a render of the same bytes; a corrupted record."""
    import shutil

    from apm_cli.core.released_sources import _record_path
    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.utils.content_hash import compute_file_hash

    root = tmp_path / "project"
    bundle = root / ".github" / "skills" / "bundle"
    (bundle / "inner").mkdir(parents=True)
    (bundle / "SKILL.md").write_bytes(b"---\nname: bundle\ndescription: APM's\n---\n")
    (bundle / "inner" / "SKILL.md").write_bytes(b"---\nname: inner\ndescription: former\n---\n")
    (root / "apm.yml").write_text("name: c\nversion: 1.0.0\n", encoding="utf-8")
    render_root = tmp_path / "render"
    shutil.copytree(root / ".github", render_root / ".github")
    record = _record_path(root, False)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{not json", encoding="utf-8")
    receipts = {(bundle / "SKILL.md").resolve().as_posix(): compute_file_hash(bundle / "SKILL.md")}

    def evidence(diagnostics=None) -> DeploymentEvidence:
        return DeploymentEvidence(
            deploy_root=root,
            receipts=receipts,
            render=lambda _owner: render_root,
            kept=(),
            diagnostics=diagnostics,
        )

    return root, bundle, record, evidence


def test_an_unreadable_released_record_is_named_once_with_a_remedy_that_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A corrupted released-source record fails closed, is named once with its recovery,
    and that recovery, run as printed ('apm install' rebuilds it), deletes nothing (#6553)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.released_sources import load_released
    from apm_cli.install.phases.cleanup import rebuild_unreadable_released_record
    from apm_cli.utils.diagnostics import DiagnosticCollector

    root, bundle, record, evidence = _legacy_bundle_world(tmp_path)
    plan = MigrationPlan(".github/skills/bundle", ".agents/skills/bundle", "", recorded=False)
    before = sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*"))

    def migrate() -> tuple[MigrationResult, str]:
        diagnostics = DiagnosticCollector(verbose=False)
        with invocation_scope():
            result = execute_migration(
                [plan], _StubLockFile(), root, evidence=evidence(diagnostics)
            )
            diagnostics.render_summary()
        return result, capsys.readouterr().out

    kept, output = migrate()

    assert kept.kept == [".github/skills/bundle"] and kept.deleted == [], kept
    flat = " ".join(output.split())
    assert flat.count(str(record)) == 1, output
    assert "[!]" in output, output
    assert (
        f"{record} could not be read; running 'apm install' rebuilds it conservatively "
        "(nothing is deleted)."
    ) in flat, output

    # The remedy as printed: 'apm install' runs its cleanup phase, which rebuilds the record.
    ctx = SimpleNamespace(project_root=root, scope=None, deployment_evidence=evidence())
    with invocation_scope():
        rebuild_unreadable_released_record(ctx)
    rebuilt, output = migrate()

    assert load_released(root, user_scope=False) is not None
    assert str(record) not in output
    assert rebuilt.deleted == [], rebuilt
    assert sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*")) == before


def test_a_rebuilt_record_keeps_an_undeclared_former_source_from_a_later_cleanup(
    tmp_path: Path,
) -> None:
    """The fail-closed rebuild records every legacy file no receipt proves (the one allowed
    over-protection), so a later migration still keeps the former source (#6553)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.released_sources import is_released, load_released
    from apm_cli.install.phases.cleanup import rebuild_unreadable_released_record

    root, bundle, _record, evidence = _legacy_bundle_world(tmp_path)
    inner = bundle / "inner" / "SKILL.md"
    former = inner.read_bytes()
    ctx = SimpleNamespace(project_root=root, scope=None, deployment_evidence=evidence())

    with invocation_scope():
        rebuild_unreadable_released_record(ctx)
    released = load_released(root, user_scope=False)

    assert released is not None
    assert is_released(released, inner)
    assert not is_released(released, bundle / "SKILL.md")  # a receipt proves it
    assert inner.read_bytes() == former and (bundle / "SKILL.md").is_file()

    plan = MigrationPlan(".github/skills/bundle", ".agents/skills/bundle", "", recorded=False)
    with invocation_scope():
        result = execute_migration([plan], _StubLockFile(), root, evidence=evidence())

    assert inner.read_bytes() == former, result
    assert result.deleted == [], result
