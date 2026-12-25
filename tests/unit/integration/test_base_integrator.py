"""Tests for BaseIntegrator shared infrastructure.

Covers collision detection, path validation, partition_managed_files,
cleanup_empty_parents, sync_remove_files, find_files_by_glob, and
the IntegrationResult dataclass.
"""

import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.integration.base_integrator import BaseIntegrator, IntegrationResult
from apm_cli.primitives.discovery import discover_primitives  # noqa: F401
from apm_cli.utils.diagnostics import DiagnosticCollector
from tests.utils.deployment_evidence import no_evidence, receipted_evidence

# ---------------------------------------------------------------------------
# IntegrationResult
# ---------------------------------------------------------------------------


class TestIntegrationResult:
    def test_basic_construction(self):
        r = IntegrationResult(
            files_integrated=3,
            files_updated=0,
            files_skipped=1,
            target_paths=[Path("/tmp/a"), Path("/tmp/b")],
        )
        assert r.files_integrated == 3
        assert r.files_updated == 0
        assert r.files_skipped == 1
        assert len(r.target_paths) == 2

    def test_optional_fields_default_to_zero(self):
        r = IntegrationResult(
            files_integrated=0,
            files_updated=0,
            files_skipped=0,
            target_paths=[],
        )
        assert r.links_resolved == 0
        assert r.scripts_copied == 0
        assert r.sub_skills_promoted == 0
        assert r.skill_created is False

    def test_optional_fields_can_be_set(self):
        r = IntegrationResult(
            files_integrated=1,
            files_updated=0,
            files_skipped=0,
            target_paths=[],
            links_resolved=2,
            scripts_copied=1,
            sub_skills_promoted=3,
            skill_created=True,
        )
        assert r.links_resolved == 2
        assert r.scripts_copied == 1
        assert r.sub_skills_promoted == 3
        assert r.skill_created is True


# ---------------------------------------------------------------------------
# check_collision
# ---------------------------------------------------------------------------


class TestCheckCollision:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)

    def teardown_method(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_collision_managed_files_none_file_exists(self):
        """managed_files=None with existing file -> collision (None treated as empty set)."""
        target = self.root / "file.md"
        target.write_text("content")
        assert BaseIntegrator.check_collision(target, "file.md", None, False) is True

    def test_no_collision_managed_files_none_file_absent(self):
        """managed_files=None with no existing file -> no collision."""
        target = self.root / "nonexistent.md"
        assert BaseIntegrator.check_collision(target, "nonexistent.md", None, False) is False

    def test_no_collision_file_does_not_exist(self):
        """File doesn't exist -> no collision."""
        target = self.root / "nonexistent.md"
        managed = set()
        assert BaseIntegrator.check_collision(target, "file.md", managed, False) is False

    def test_no_collision_file_is_managed(self):
        """File exists but is in managed set -> not a collision."""
        target = self.root / "file.md"
        target.write_text("content")
        managed = {"file.md"}
        assert BaseIntegrator.check_collision(target, "file.md", managed, False) is False

    def test_collision_unmanaged_file_exists_no_force(self):
        """File exists, not in managed set, force=False -> collision."""
        target = self.root / "file.md"
        target.write_text("user content")
        managed = set()
        assert BaseIntegrator.check_collision(target, "file.md", managed, False) is True

    def test_no_collision_force_overrides(self):
        """force=True suppresses collision even for unmanaged files."""
        target = self.root / "file.md"
        target.write_text("user content")
        managed = set()
        assert BaseIntegrator.check_collision(target, "file.md", managed, True) is False

    def test_collision_records_to_diagnostics(self):
        """Collision with diagnostics arg records the skip."""
        target = self.root / "file.md"
        target.write_text("user content")
        managed = set()
        diag = MagicMock()
        result = BaseIntegrator.check_collision(target, "file.md", managed, False, diag)
        assert result is True
        diag.skip.assert_called_once_with("file.md")

    def test_collision_warns_without_diagnostics(self):
        """Collision without diagnostics emits a warning."""
        target = self.root / "file.md"
        target.write_text("user content")
        managed = set()
        with patch("apm_cli.integration.base_integrator._rich_warning") as mock_warn:
            result = BaseIntegrator.check_collision(target, "file.md", managed, False)
        assert result is True
        mock_warn.assert_called_once()

    def test_backslash_normalized_in_rel_path(self):
        """rel_path with backslashes is normalized before managed lookup."""
        target = self.root / "file.md"
        target.write_text("content")
        # Managed set uses forward slashes; rel_path uses backslash
        managed = {"sub/file.md"}
        assert BaseIntegrator.check_collision(target, "sub\\file.md", managed, False) is False


# ---------------------------------------------------------------------------
# normalize_managed_files
# ---------------------------------------------------------------------------


class TestNormalizeManagedFiles:
    def test_none_returns_none(self):
        assert BaseIntegrator.normalize_managed_files(None) is None

    def test_empty_set(self):
        assert BaseIntegrator.normalize_managed_files(set()) == set()

    def test_forward_slashes_unchanged(self):
        mf = {".github/prompts/foo.md", ".claude/rules/bar.mdc"}
        assert BaseIntegrator.normalize_managed_files(mf) == mf

    def test_backslashes_converted(self):
        mf = {".github\\prompts\\foo.md"}
        result = BaseIntegrator.normalize_managed_files(mf)
        assert result == {".github/prompts/foo.md"}

    def test_mixed_slashes(self):
        mf = {".github\\prompts/foo.md", ".claude/rules\\bar.mdc"}
        result = BaseIntegrator.normalize_managed_files(mf)
        assert result == {".github/prompts/foo.md", ".claude/rules/bar.mdc"}


# ---------------------------------------------------------------------------
# validate_deploy_path
# ---------------------------------------------------------------------------


class TestValidateDeployPath:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)

    def teardown_method(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_valid_github_prompt_path(self):
        assert (
            BaseIntegrator.validate_deploy_path(".github/prompts/foo.prompt.md", self.root) is True
        )

    def test_valid_claude_rules_path(self):
        assert BaseIntegrator.validate_deploy_path(".claude/rules/foo.mdc", self.root) is True

    def test_absolute_claude_config_path_is_valid_only_under_config_root(
        self, tmp_path, monkeypatch
    ):
        home = tmp_path / "home"
        config_root = tmp_path / "outside-home" / "claude"
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_root))

        assert BaseIntegrator.validate_deploy_path(str(config_root / "rules" / "managed.md"), home)
        assert not BaseIntegrator.validate_deploy_path(str(config_root), home)
        assert not BaseIntegrator.validate_deploy_path(
            str(config_root / "unmanaged" / "other.md"), home
        )
        assert not BaseIntegrator.validate_deploy_path(
            str(tmp_path / "unmanaged" / "rules" / "other.md"), home
        )

    def test_traversal_rejected(self):
        assert BaseIntegrator.validate_deploy_path("../evil.md", self.root) is False

    @pytest.mark.parametrize(
        "suffix",
        ["template/src/pages/[...slug].astro", "a..b.md"],
    )
    def test_skill_filenames_with_consecutive_dots_are_allowed(self, suffix: str) -> None:
        """Accept consecutive dots within a skill filename."""
        assert BaseIntegrator.validate_deploy_path(f".agents/skills/example/{suffix}", self.root)

    @pytest.mark.windows_compat
    @pytest.mark.parametrize(
        "suffix",
        [
            "a/../b",
            "a/./b",
            r"a\..\b",
            r"a\.\b",
            ".../x",
            "a/.../b",
            r"a\....\b",
            # Win32 drops trailing dots and spaces, so these act as all-dot components.
            "a/.. /b",
            r"a\. .\b",
            "a/ ../b",
            r"a\.. .\b",
            "a/...  /b",
        ],
    )
    def test_dot_components_in_middle_rejected(self, suffix: str) -> None:
        """Reject all-dot components with either path separator."""
        assert not BaseIntegrator.validate_deploy_path(
            f".agents/skills/example/{suffix}", self.root
        )

    def test_skill_filename_with_consecutive_dots_still_requires_containment(
        self, tmp_path: Path
    ) -> None:
        """An allowed filename does not make an out-of-root symlink safe."""
        outside = tmp_path / "outside.md"
        outside.touch()
        rel_path = ".agents/skills/example/a..b.md"
        link = self.root / rel_path
        link.parent.mkdir(parents=True)
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are unavailable")

        assert not BaseIntegrator.validate_deploy_path(rel_path, self.root)

    def test_unknown_prefix_rejected(self):
        assert BaseIntegrator.validate_deploy_path("random/file.md", self.root) is False

    def test_custom_allowed_prefixes(self):
        assert (
            BaseIntegrator.validate_deploy_path(
                ".github/custom/file.md",
                self.root,
                allowed_prefixes=(".github/",),
            )
            is True
        )

    def test_custom_prefixes_rejects_unknown(self):
        assert (
            BaseIntegrator.validate_deploy_path(
                ".claude/rules/file.md",
                self.root,
                allowed_prefixes=(".github/",),
            )
            is False
        )

    def test_agents_path_valid(self):
        assert BaseIntegrator.validate_deploy_path(".agents/skills/foo/", self.root) is True

    def test_codex_hooks_json_valid(self):
        assert BaseIntegrator.validate_deploy_path(".codex/hooks.json", self.root) is True

    def test_cowork_final_link_allowed_only_with_parent_contained(self, tmp_path, monkeypatch):
        """cowork:// follows the project rule for final links: contain the parent (#5022)."""
        cowork = tmp_path / "cowork-skills"
        (cowork / "alpha").mkdir(parents=True)
        outside = tmp_path / "outside"
        (outside / "refs").mkdir(parents=True)
        (outside / "notes.md").write_text("outside\n", encoding="utf-8")
        try:
            (cowork / "alpha" / "notes.md").symlink_to(outside / "notes.md")
            (cowork / "alpha" / "refs").symlink_to(outside / "refs", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are unavailable")
        monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(cowork))
        link, nested = "cowork://skills/alpha/notes.md", "cowork://skills/alpha/refs/guide.md"

        assert BaseIntegrator.validate_deploy_path(link, self.root) is False
        assert BaseIntegrator.validate_deploy_path(link, self.root, allow_final_symlink=True)
        assert not BaseIntegrator.validate_deploy_path(nested, self.root, allow_final_symlink=True)
        assert (outside / "notes.md").read_text(encoding="utf-8") == "outside\n"


# ---------------------------------------------------------------------------
# partition_bucket_key
# ---------------------------------------------------------------------------


class TestPartitionBucketKey:
    @pytest.mark.parametrize(
        ("prim_name", "target", "expected"),
        [
            ("prompts", "copilot", "prompts"),
            ("agents", "copilot", "agents_github"),
            ("instructions", "copilot", "instructions"),
            ("instructions", "cursor", "rules_cursor"),
            ("instructions", "claude", "rules_claude"),
            ("commands", "claude", "commands"),
            ("agents", "claude", "agents_claude"),
            ("agents", "cursor", "agents_cursor"),
            ("agents", "opencode", "agents_opencode"),
        ],
    )
    def test_bucket_key(self, prim_name, target, expected):
        assert BaseIntegrator.partition_bucket_key(prim_name, target) == expected


# ---------------------------------------------------------------------------
# partition_managed_files
# ---------------------------------------------------------------------------


class TestPartitionManagedFiles:
    def test_empty_set_returns_empty_buckets(self):
        result = BaseIntegrator.partition_managed_files(set())
        assert isinstance(result, dict)
        # All buckets present but empty
        assert result["skills"] == set()
        assert result["hooks"] == set()

    def test_prompt_goes_to_prompts_bucket(self):
        mf = {".github/prompts/foo.prompt.md"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".github/prompts/foo.prompt.md" in result["prompts"]

    def test_claude_rules_goes_to_rules_claude_bucket(self):
        mf = {".claude/rules/foo.mdc"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".claude/rules/foo.mdc" in result["rules_claude"]

    def test_cursor_rules_goes_to_rules_cursor_bucket(self):
        mf = {".cursor/rules/foo.mdc"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".cursor/rules/foo.mdc" in result["rules_cursor"]

    def test_opencode_agents_bucket(self):
        mf = {".opencode/agents/foo.md"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".opencode/agents/foo.md" in result["agents_opencode"]

    def test_hooks_cross_target_bucket(self):
        mf = {".github/hooks/pre-tool-use.sh"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".github/hooks/pre-tool-use.sh" in result["hooks"]

    def test_codex_agents_bucket(self):
        mf = {".codex/agents/my-agent.toml"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".codex/agents/my-agent.toml" in result["agents_codex"]

    def test_agents_skills_go_to_skills_bucket(self):
        """Codex skills deploy under .agents/ (deploy_root override)."""
        mf = {".agents/skills/my-skill/skill.md"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".agents/skills/my-skill/skill.md" in result["skills"]

    def test_unrecognized_path_not_in_any_bucket(self):
        mf = {"random/unknown/path.md"}
        result = BaseIntegrator.partition_managed_files(mf)
        # Should not appear in any bucket
        all_vals = set()
        for v in result.values():
            all_vals.update(v)
        assert "random/unknown/path.md" not in all_vals

    def test_multiple_files_multiple_buckets(self):
        mf = {
            ".github/prompts/foo.prompt.md",
            ".claude/rules/bar.mdc",
            ".agents/skills/my-skill/skill.md",
            ".github/hooks/pre-run.sh",
        }
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".github/prompts/foo.prompt.md" in result["prompts"]
        assert ".claude/rules/bar.mdc" in result["rules_claude"]
        assert ".agents/skills/my-skill/skill.md" in result["skills"]
        assert ".github/hooks/pre-run.sh" in result["hooks"]

    def test_github_instructions_bucket(self):
        mf = {".github/instructions/foo.instructions.md"}
        result = BaseIntegrator.partition_managed_files(mf)
        assert ".github/instructions/foo.instructions.md" in result["instructions"]


# ---------------------------------------------------------------------------
# cleanup_empty_parents
# ---------------------------------------------------------------------------


class TestCleanupEmptyParents:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)

    def teardown_method(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_removes_empty_parent(self):
        subdir = self.root / "a" / "b"
        subdir.mkdir(parents=True)
        deleted = [subdir / "file.md"]  # File already deleted; dir is now empty
        BaseIntegrator.cleanup_empty_parents(deleted, self.root)
        assert not (self.root / "a" / "b").exists()
        assert not (self.root / "a").exists()

    def test_does_not_remove_stop_at_dir(self):
        subdir = self.root / "a"
        subdir.mkdir()
        deleted = [subdir / "file.md"]
        BaseIntegrator.cleanup_empty_parents(deleted, self.root)
        # stop_at (root) should never be removed
        assert self.root.exists()

    def test_project_detection_roots_stay_but_the_shared_agents_root_goes(self):
        """A detected target root signals the harness (#4132); .agents signals nothing."""
        for root in (".codex", ".agents/skills"):
            (self.root / root).mkdir(parents=True)
        deleted = [self.root / ".agents" / "skills" / "foo", self.root / ".codex" / "x.toml"]
        BaseIntegrator.cleanup_empty_parents(deleted, self.root)
        assert (self.root / ".codex").is_dir()
        assert not (self.root / ".agents").exists()

    @pytest.mark.parametrize("kept", [".agents/notes.md", ".agents/skills/mine/SKILL.md"])
    def test_shared_agents_root_with_a_user_file_stays(self, kept):
        """Only an empty .agents/ goes; a non-APM file at any depth keeps it."""
        (self.root / ".agents" / "skills").mkdir(parents=True)
        (self.root / kept).parent.mkdir(parents=True, exist_ok=True)
        (self.root / kept).write_text("user-owned")
        BaseIntegrator.cleanup_empty_parents([self.root / ".agents/skills/apm-skill"], self.root)
        assert (self.root / kept).is_file()

    def test_does_not_remove_non_empty_parent(self):
        subdir = self.root / "a" / "b"
        subdir.mkdir(parents=True)
        # Leave a sibling file in "a"
        (self.root / "a" / "sibling.md").write_text("keep me")
        deleted = [subdir / "file.md"]
        BaseIntegrator.cleanup_empty_parents(deleted, self.root)
        assert (self.root / "a").exists()  # Not empty -> kept

    def test_empty_deleted_list_is_noop(self):
        # Should not raise
        BaseIntegrator.cleanup_empty_parents([], self.root)

    def test_nested_cleanup(self):
        deep = self.root / "a" / "b" / "c" / "d"
        deep.mkdir(parents=True)
        deleted = [deep / "file.md"]
        BaseIntegrator.cleanup_empty_parents(deleted, self.root)
        assert not (self.root / "a").exists()

    def test_multiple_deleted_paths(self):
        dir1 = self.root / "x"
        dir2 = self.root / "y"
        dir1.mkdir()
        dir2.mkdir()
        deleted = [dir1 / "f1.md", dir2 / "f2.md"]
        BaseIntegrator.cleanup_empty_parents(deleted, self.root)
        assert not dir1.exists()
        assert not dir2.exists()

    def test_external_claude_cleanup_stops_at_config_root(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        config_root = tmp_path / "outside-home" / "claude"
        rules_dir = config_root / "rules"
        rules_dir.mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_root))

        original_resolve = Path.resolve
        resolve_calls = 0

        def bounded_resolve(path, *args, **kwargs):
            nonlocal resolve_calls
            resolve_calls += 1
            if resolve_calls > 50:
                raise RuntimeError("parent walk escaped its cleanup boundary")
            return original_resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", bounded_resolve)
        BaseIntegrator.cleanup_empty_parents([rules_dir / "deleted.md"], home)

        assert not rules_dir.exists()
        assert config_root.exists()
        assert config_root.parent.exists()


# ---------------------------------------------------------------------------
# sync_remove_files
# ---------------------------------------------------------------------------


class TestSyncRemoveFiles:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)

    def teardown_method(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_file(self, rel_path: str) -> Path:
        p = self.root / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("content")
        return p

    def test_removes_matching_managed_file(self):
        self._make_file(".github/prompts/foo.prompt.md")
        mf = {".github/prompts/foo.prompt.md"}
        stats = BaseIntegrator.sync_remove_files(
            self.root, mf, ".github/prompts/", evidence=receipted_evidence(self.root)
        )
        assert stats["files_removed"] == 1
        assert not (self.root / ".github/prompts/foo.prompt.md").exists()

    def test_keeps_managed_file_without_evidence(self):
        """A lockfile-listed file alone is never deleted (#3701)."""
        self._make_file(".github/prompts/foo.prompt.md")
        mf = {".github/prompts/foo.prompt.md"}
        stats = BaseIntegrator.sync_remove_files(self.root, mf, ".github/prompts/", evidence=None)
        assert stats["files_removed"] == 0
        assert (self.root / ".github/prompts/foo.prompt.md").exists()

    def test_skips_non_matching_prefix(self):
        self._make_file(".github/prompts/foo.prompt.md")
        mf = {".github/prompts/foo.prompt.md"}
        stats = BaseIntegrator.sync_remove_files(
            self.root, mf, ".claude/rules/", evidence=receipted_evidence(self.root)
        )
        assert stats["files_removed"] == 0
        assert (self.root / ".github/prompts/foo.prompt.md").exists()

    def test_removes_multiple_files(self):
        self._make_file(".github/prompts/a.prompt.md")
        self._make_file(".github/prompts/b.prompt.md")
        mf = {
            ".github/prompts/a.prompt.md",
            ".github/prompts/b.prompt.md",
        }
        stats = BaseIntegrator.sync_remove_files(
            self.root, mf, ".github/prompts/", evidence=receipted_evidence(self.root)
        )
        assert stats["files_removed"] == 2

    def test_skips_nonexistent_file(self):
        mf = {".github/prompts/missing.md"}
        stats = BaseIntegrator.sync_remove_files(
            self.root, mf, ".github/prompts/", evidence=no_evidence(self.root)
        )
        assert stats["files_removed"] == 0
        assert stats["errors"] == 0

    def test_legacy_glob_fallback_when_no_managed_files(self):
        prompts_dir = self.root / ".github" / "prompts"
        prompts_dir.mkdir(parents=True)
        (prompts_dir / "foo-apm.prompt.md").write_text("content")
        (prompts_dir / "bar-apm.prompt.md").write_text("content")
        (prompts_dir / "user-custom.md").write_text("keep")

        stats = BaseIntegrator.sync_remove_files(
            self.root,
            None,  # No managed_files -> legacy glob
            ".github/prompts/",
            legacy_glob_dir=prompts_dir,
            legacy_glob_pattern="*-apm.prompt.md",
            evidence=None,
        )
        assert stats["files_removed"] == 2
        assert (prompts_dir / "user-custom.md").exists()

    def test_managed_files_none_no_legacy_is_noop(self):
        stats = BaseIntegrator.sync_remove_files(self.root, None, ".github/prompts/", evidence=None)
        assert stats["files_removed"] == 0
        assert stats["errors"] == 0

    def test_traversal_path_is_not_removed(self):
        """validate_deploy_path rejects paths with '..'."""
        evil = "../evil.md"
        mf = {evil}
        stats = BaseIntegrator.sync_remove_files(
            self.root, mf, "../", evidence=receipted_evidence(self.root)
        )
        assert stats["files_removed"] == 0


# ---------------------------------------------------------------------------
# find_files_by_glob
# ---------------------------------------------------------------------------


class TestFindFilesByGlob:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)

    def teardown_method(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_finds_matching_files(self):
        (self.root / "foo.prompt.md").write_text("a")
        (self.root / "bar.prompt.md").write_text("b")
        (self.root / "other.txt").write_text("c")
        results = BaseIntegrator.find_files_by_glob(self.root, "*.prompt.md")
        names = {f.name for f in results}
        assert names == {"foo.prompt.md", "bar.prompt.md"}

    def test_searches_subdirs(self):
        subdir = self.root / ".apm" / "prompts"
        subdir.mkdir(parents=True)
        (subdir / "sub.prompt.md").write_text("content")
        results = BaseIntegrator.find_files_by_glob(
            self.root, "*.prompt.md", subdirs=[".apm/prompts"]
        )
        assert any(f.name == "sub.prompt.md" for f in results)

    def test_symlinks_excluded(self):
        real_file = self.root / "real.prompt.md"
        real_file.write_text("content")
        link = self.root / "link.prompt.md"
        try:
            link.symlink_to(real_file)
        except OSError:
            pytest.skip("symlinks are not supported in this test environment")
        results = BaseIntegrator.find_files_by_glob(self.root, "*.prompt.md")
        names = {f.name for f in results}
        assert "link.prompt.md" not in names
        assert "real.prompt.md" in names

    def test_empty_directory_returns_empty(self):
        results = BaseIntegrator.find_files_by_glob(self.root, "*.md")
        assert results == []

    def test_nonexistent_subdir_is_skipped(self):
        results = BaseIntegrator.find_files_by_glob(
            self.root, "*.md", subdirs=["nonexistent/subdir"]
        )
        assert results == []

    def test_deduplicates_results(self):
        """Same file found via root and subdir should appear once."""
        # Root contains a file; subdir IS the root -> same file discovered twice
        (self.root / "foo.md").write_text("content")
        results = BaseIntegrator.find_files_by_glob(
            self.root,
            "*.md",
            subdirs=["."],  # '.' resolves to same dir
        )
        names = [f.name for f in results]
        assert names.count("foo.md") == 1

    def test_returns_sorted_results(self):
        for name in ["c.prompt.md", "a.prompt.md", "b.prompt.md"]:
            (self.root / name).write_text("x")
        results = BaseIntegrator.find_files_by_glob(self.root, "*.prompt.md")
        names = [f.name for f in results]
        assert names == sorted(names)

    def test_hardlink_escaping_package_root_is_excluded(self):
        """Hardlink whose resolved path escapes the package root must be skipped.

        is_symlink() returns False for hardlinks, so the symlink
        filter does not catch them.  The is_relative_to containment
        guard at base_integrator.py:530 is the only line of defense
        for this attack -- a malicious package shipping a hardlink to
        an attacker-controlled file outside the install dir would
        otherwise be deployed.
        """
        import os

        # Outside file -- the would-be exfiltration target.
        outside_dir = Path(tempfile.mkdtemp())
        try:
            outside_file = outside_dir / "outside.prompt.md"
            outside_file.write_text("EXTERNAL")

            # Legitimate file inside package root.
            inside_file = self.root / "inside.prompt.md"
            inside_file.write_text("OK")

            # Hardlink inside the package root pointing at the outside file.
            hardlink = self.root / "evil.prompt.md"
            try:
                os.link(outside_file, hardlink)
            except (OSError, NotImplementedError):
                pytest.skip("hardlinks not supported on this filesystem")

            results = BaseIntegrator.find_files_by_glob(self.root, "*.prompt.md")
            names = {f.name for f in results}

            # Inside file always allowed.
            assert "inside.prompt.md" in names
            # Hardlink whose resolved path escapes the package root MUST
            # be excluded by the containment guard.
            assert "evil.prompt.md" not in names, (
                "Hardlink escaping package root was not filtered -- "
                "containment guard regression on a secure-by-default surface."
            )
        finally:
            shutil.rmtree(outside_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# resolve_links
# ---------------------------------------------------------------------------


class TestResolveLinks:
    def test_no_resolver_returns_content_unchanged(self):
        bi = BaseIntegrator()
        content = "Hello [link](foo.md)"
        result, count = bi.resolve_links(content, Path("src.md"), Path("tgt.md"))
        assert result == content
        assert count == 0

    def test_resolver_no_changes_returns_zero(self):
        bi = BaseIntegrator()
        mock_resolver = MagicMock()
        mock_resolver.resolve_links_for_installation.return_value = "Hello [link](foo.md)"
        bi.link_resolver = mock_resolver
        content = "Hello [link](foo.md)"
        result, count = bi.resolve_links(content, Path("src.md"), Path("tgt.md"))  # noqa: RUF059
        assert count == 0

    def test_resolver_changes_links_counts_removed(self):
        bi = BaseIntegrator()
        mock_resolver = MagicMock()
        # Simulate resolver replacing one link
        mock_resolver.resolve_links_for_installation.return_value = "Hello [link](resolved.md)"
        bi.link_resolver = mock_resolver
        content = "Hello [link](original.md)"
        result, count = bi.resolve_links(content, Path("src.md"), Path("tgt.md"))
        assert result == "Hello [link](resolved.md)"
        assert count == 1  # 1 original link resolved away

    def test_fragment_sibling_does_not_hide_a_rewrite(self):
        """#7707 review: counting complete destinations, not path parts."""
        bi = BaseIntegrator()
        mock_resolver = MagicMock()
        mock_resolver.resolve_links_for_installation.return_value = (
            "[a](resolved/guide.context.md) [b](guide.context.md#intro)"
        )
        bi.link_resolver = mock_resolver
        content = "[a](guide.context.md) [b](guide.context.md#intro)"
        result, count = bi.resolve_links(content, Path("src.md"), Path("tgt.md"))
        assert "resolved/guide.context.md" in result
        assert count == 1


# ---------------------------------------------------------------------------
# should_integrate
# ---------------------------------------------------------------------------


class TestShouldIntegrate:
    def test_always_returns_true(self):
        bi = BaseIntegrator()
        assert bi.should_integrate(Path("/any/path")) is True


# ---------------------------------------------------------------------------
# init_link_resolver — home-directory scoping (#830)
# ---------------------------------------------------------------------------


class TestInitLinkResolverHomeScoping:
    """When install_path is $HOME, init_link_resolver must scope
    discover_primitives to ~/.apm/ to avoid recursive-globbing the
    entire home directory.  See issue #830."""

    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_scopes_to_apm_subdir_when_install_path_is_home(self, mock_resolver_cls, mock_discover):
        mock_discover.return_value = []
        (Path.home() / ".apm").mkdir(parents=True, exist_ok=True)
        bi = BaseIntegrator()
        pkg_info = MagicMock()
        pkg_info.install_path = Path.home()

        bi.init_link_resolver(pkg_info, Path.home())

        mock_discover.assert_called_once_with(Path.home() / ".apm", report_undecodable=False)

    @pytest.mark.parametrize("has_recorded_root", [False, True])
    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_uses_install_path_when_not_home(
        self, mock_resolver_cls, mock_discover, tmp_path, has_recorded_root
    ):
        """Real installed dependencies (install_path under apm_modules/, NOT
        equal to project_root) must scan install_path directly."""
        mock_discover.return_value = []
        bi = BaseIntegrator()
        pkg_info = MagicMock()
        # Simulate a real installed package: install_path is a sub-path
        # of project_root (apm_modules/owner/repo), not the project root.
        install_path = tmp_path / "apm_modules" / "owner" / "repo"
        install_path.mkdir(parents=True)
        pkg_info.install_path = install_path
        pkg_info.root_local_project_root = tmp_path if has_recorded_root else None
        pkg_info.deployment_package_root = None

        bi.init_link_resolver(pkg_info, tmp_path)

        mock_discover.assert_called_once_with(install_path, report_undecodable=False)
        assert bi.link_resolver is mock_resolver_cls.return_value
        assert bi.link_resolver.package_root == install_path
        assert bi.link_resolver.deployment_package_root == install_path

    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_scopes_string_home_install_path_to_apm_subdir(self, mock_resolver_cls, mock_discover):
        """String HOME install paths still use the ~/.apm discovery boundary."""
        mock_discover.return_value = []
        (Path.home() / ".apm").mkdir(parents=True, exist_ok=True)
        bi = BaseIntegrator()
        pkg_info = MagicMock()
        pkg_info.install_path = str(Path.home())

        bi.init_link_resolver(pkg_info, Path.home())

        mock_discover.assert_called_once_with(Path.home() / ".apm", report_undecodable=False)

    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_skips_home_apm_when_not_directory(
        self, mock_resolver_cls, mock_discover, tmp_path, monkeypatch
    ):
        """If ~/.apm is a file, home-scoped discovery must not scan it."""
        mock_discover.return_value = []
        home_root = tmp_path / "home"
        home_root.mkdir()
        (home_root / ".apm").write_text("not a directory")
        monkeypatch.setattr(Path, "home", lambda: home_root)
        bi = BaseIntegrator()
        pkg_info = MagicMock()
        pkg_info.install_path = home_root

        bi.init_link_resolver(pkg_info, home_root)

        mock_discover.assert_not_called()


# ---------------------------------------------------------------------------
# init_link_resolver -- project-scope local narrowing (#1507)
# ---------------------------------------------------------------------------


class TestInitLinkResolverLocalScoping:
    """When ``install_path == project_root`` (synthetic ``_local`` package),
    init_link_resolver must scope discover_primitives to ``.apm/`` and
    ``.github/`` so a project tree with thousands of unrelated files does
    not get walked end-to-end. See issue #1507 (13-minute hang).
    """

    @pytest.fixture(params=["install", "replay"])
    def local_context(
        self,
        tmp_path: Path,
        tmp_path_factory: pytest.TempPathFactory,
        request: pytest.FixtureRequest,
    ) -> tuple[MagicMock, Path]:
        """Keep the source root fixed when replay deploys into scratch."""
        pkg_info = MagicMock()
        pkg_info.install_path = tmp_path
        pkg_info.deployment_package_root = None
        replay = request.param == "replay"
        pkg_info.root_local_project_root = tmp_path if replay else None
        destination = tmp_path_factory.mktemp("replay") if replay else tmp_path
        return pkg_info, destination

    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_narrows_to_apm_and_github_when_install_path_is_project_root(
        self, mock_resolver_cls, mock_discover, tmp_path, local_context
    ):
        mock_discover.return_value = []
        (tmp_path / ".apm").mkdir()
        (tmp_path / ".github").mkdir()
        # Noise: a giant subtree that must NOT be walked.
        (tmp_path / "noise").mkdir()
        (tmp_path / "noise" / "deep").mkdir()
        (tmp_path / "noise" / "deep" / "irrelevant.txt").write_text("x")

        bi = BaseIntegrator()
        bi.init_link_resolver(*local_context)

        called_roots = [call.args[0] for call in mock_discover.call_args_list]
        assert bi.link_resolver is mock_resolver_cls.return_value
        assert bi.link_resolver.package_root == tmp_path
        assert bi.link_resolver.deployment_package_root == tmp_path
        assert tmp_path / ".apm" in called_roots
        assert tmp_path / ".github" in called_roots
        # Critically: project_root itself was NOT passed to discover_primitives.
        assert tmp_path not in called_roots
        # And no noise subtree was passed either.
        for root in called_roots:
            assert "noise" not in Path(root).parts

    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_skips_missing_directories(
        self, mock_resolver_cls, mock_discover, tmp_path, local_context
    ):
        """If only ``.apm/`` exists, only ``.apm/`` is scanned -- no waste
        from probing a non-existent ``.github/``."""
        mock_discover.return_value = []
        (tmp_path / ".apm").mkdir()
        # No .github/

        bi = BaseIntegrator()
        bi.init_link_resolver(*local_context)

        called_roots = [call.args[0] for call in mock_discover.call_args_list]
        assert bi.link_resolver is mock_resolver_cls.return_value
        assert called_roots == [tmp_path / ".apm"]

    @patch("apm_cli.integration.base_integrator.discover_primitives")
    @patch("apm_cli.integration.base_integrator.UnifiedLinkResolver")
    def test_no_apm_or_github_means_no_walk(self, mock_resolver_cls, mock_discover, local_context):
        """Project root with no .apm/ or .github/ must not walk anything."""
        mock_discover.return_value = []

        bi = BaseIntegrator()
        bi.init_link_resolver(*local_context)

        mock_discover.assert_not_called()
        assert bi.link_resolver is mock_resolver_cls.return_value

    def test_real_walk_does_not_traverse_noise_subtree(self, tmp_path, local_context):
        """End-to-end: with a real (non-mocked) discover_primitives call,
        confirm files under a noise subtree do NOT get walked. Acts as a
        regression trap for the original 13-minute hang on large repos.

        Asserts via a spy on the underlying ``os.walk`` driver that no
        directory outside ``.apm/`` / ``.github/`` is ever visited.
        """
        import os

        (tmp_path / ".apm" / "instructions").mkdir(parents=True)
        (tmp_path / ".apm" / "instructions" / "real.instructions.md").write_text(
            "---\napplyTo: '**'\n---\nbody\n"
        )
        # Noise: a deep subtree that must not be walked at all.
        (tmp_path / "noise" / "deep" / "deeper").mkdir(parents=True)
        (tmp_path / "noise" / "deep" / "deeper" / "x.txt").write_text("x")
        # And a noise file that WOULD match the generic
        # ``**/*.instructions.md`` pattern if a full-tree walk happened.
        (tmp_path / "noise" / "looksLike.instructions.md").write_text(
            "---\napplyTo: '**'\n---\nbody\n"
        )

        visited_dirs: list[str] = []
        real_walk = os.walk

        def spy_walk(top, *args, **kwargs):
            for dirpath, dirnames, filenames in real_walk(top, *args, **kwargs):
                visited_dirs.append(dirpath)
                yield dirpath, dirnames, filenames

        bi = BaseIntegrator()

        with patch("os.walk", side_effect=spy_walk):
            bi.init_link_resolver(*local_context)

        assert bi.link_resolver is not None
        assert bi.link_resolver.package_root == tmp_path
        assert bi.link_resolver.deployment_package_root == tmp_path
        # The noise subtree must never appear in any walked directory.
        for d in visited_dirs:
            assert "noise" not in Path(d).parts, f"discovery walked noise subtree: {d}"
        # And the real instruction under .apm/ should still be findable.
        # (Sanity check: confirm we did walk the .apm subtree.)
        assert any(".apm" in Path(d).parts for d in visited_dirs)


# Cowork additive tests
# ---------------------------------------------------------------------------

from dataclasses import replace  # noqa: E402

from apm_cli.integration.targets import KNOWN_TARGETS  # noqa: E402


def _make_cowork_target(cowork_root: Path) -> "TargetProfile":  # noqa: F821
    """Return a frozen TargetProfile with resolved_deploy_root for cowork.

    Args:
        cowork_root: Absolute path to the cowork skills directory.

    Returns:
        A frozen TargetProfile suitable for cowork tests.
    """
    return replace(KNOWN_TARGETS["copilot-cowork"], resolved_deploy_root=cowork_root)


class TestValidateDeployPathCowork:
    """Tests for validate_deploy_path with cowork:// paths."""

    def test_cowork_valid_skill_md_validates(self, tmp_path: Path) -> None:
        skill_md = tmp_path / "my-skill" / "SKILL.md"
        skill_md.parent.mkdir(parents=True)
        skill_md.touch()
        cowork_target = _make_cowork_target(tmp_path)
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=tmp_path,
        ):
            result = BaseIntegrator.validate_deploy_path(
                "cowork://skills/my-skill/SKILL.md",
                tmp_path,
                targets=[cowork_target],
            )
        assert result is True

    def test_cowork_traversal_rejected(self, tmp_path: Path) -> None:
        cowork_target = _make_cowork_target(tmp_path)
        result = BaseIntegrator.validate_deploy_path(
            "cowork://skills/../../escape.md",
            tmp_path,
            targets=[cowork_target],
        )
        assert result is False

    def test_cowork_no_resolver_result_returns_false(self, tmp_path: Path) -> None:
        cowork_target = _make_cowork_target(tmp_path)
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=None,
        ):
            result = BaseIntegrator.validate_deploy_path(
                "cowork://skills/my-skill/SKILL.md",
                tmp_path,
                targets=[cowork_target],
            )
        assert result is False

    def test_cowork_prefix_not_in_allowed_prefixes_rejected(self, tmp_path: Path) -> None:
        result = BaseIntegrator.validate_deploy_path(
            "cowork://skills/my-skill/SKILL.md",
            tmp_path,
            allowed_prefixes=(".github/",),
        )
        assert result is False

    def test_non_cowork_paths_unaffected(self, tmp_path: Path) -> None:
        prompt = tmp_path / ".github" / "prompts" / "foo.prompt.md"
        prompt.parent.mkdir(parents=True)
        prompt.touch()
        result = BaseIntegrator.validate_deploy_path(
            ".github/prompts/foo.prompt.md",
            tmp_path,
        )
        assert result is True

    # -- Regression tests for cleanup with targets=None (PR #926) ----------

    def test_validate_deploy_path_accepts_cowork_uri_during_cleanup_with_targets_none(
        self, tmp_path: Path
    ) -> None:
        """Simulate the cleanup call site: targets=None, cowork:// URI.
        The static KNOWN_TARGETS registry has resolved_deploy_root=None
        but the fix ensures the cowork prefix is still included via the
        user_root_resolver capability check.
        """
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=tmp_path,
        ):
            result = BaseIntegrator.validate_deploy_path(
                "cowork://skills/my-skill/SKILL.md",
                tmp_path,
                targets=None,
            )
        assert result is True

    def test_validate_deploy_path_rejects_cowork_uri_when_resolver_returns_none(
        self, tmp_path: Path
    ) -> None:
        """Even with the cowork prefix in the allowed list, validation
        must still reject when the resolver returns None (no OneDrive
        available). This preserves the safe-default behaviour.
        """
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=None,
        ):
            result = BaseIntegrator.validate_deploy_path(
                "cowork://skills/my-skill/SKILL.md",
                tmp_path,
                targets=None,
            )
        assert result is False


class TestPartitionManagedFilesCowork:
    """Tests for partition_managed_files with cowork targets."""

    def test_cowork_skills_go_to_skills_bucket(self, tmp_path: Path) -> None:
        cowork_target = _make_cowork_target(tmp_path)
        managed = {"cowork://skills/my-skill/SKILL.md"}
        result = BaseIntegrator.partition_managed_files(managed, targets=[cowork_target])
        assert "cowork://skills/my-skill/SKILL.md" in result["skills"]

    def test_cowork_entries_absent_from_other_buckets(self, tmp_path: Path) -> None:
        cowork_target = _make_cowork_target(tmp_path)
        managed = {"cowork://skills/my-skill/SKILL.md"}
        result = BaseIntegrator.partition_managed_files(managed, targets=[cowork_target])
        for key, entries in result.items():
            if key != "skills":
                assert "cowork://skills/my-skill/SKILL.md" not in entries

    def test_non_cowork_entries_unaffected_in_partitioned_result(self, tmp_path: Path) -> None:
        copilot = KNOWN_TARGETS["copilot"]
        cowork_target = _make_cowork_target(tmp_path)
        managed = {
            ".github/prompts/foo.prompt.md",
            "cowork://skills/my-skill/SKILL.md",
        }
        result = BaseIntegrator.partition_managed_files(managed, targets=[copilot, cowork_target])
        assert ".github/prompts/foo.prompt.md" in result["prompts"]
        assert "cowork://skills/my-skill/SKILL.md" in result["skills"]

    def test_relative_paths_partitioned_identically_with_cowork_target_present(
        self, tmp_path: Path
    ) -> None:
        copilot = KNOWN_TARGETS["copilot"]
        cowork_target = _make_cowork_target(tmp_path)
        managed = {".github/prompts/foo.prompt.md"}
        result = BaseIntegrator.partition_managed_files(managed, targets=[copilot, cowork_target])
        assert ".github/prompts/foo.prompt.md" in result["prompts"]


class TestSyncRemoveFilesCowork:
    """Tests for sync_remove_files with cowork:// entries."""

    def test_cowork_entry_deleted_when_file_exists(self, tmp_path: Path) -> None:
        skill_md = tmp_path / "my-skill" / "SKILL.md"
        skill_md.parent.mkdir(parents=True)
        skill_md.write_text("# Skill")
        cowork_target = _make_cowork_target(tmp_path)
        project_root = tmp_path / "project"
        project_root.mkdir()
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=tmp_path,
        ):
            stats = BaseIntegrator.sync_remove_files(
                project_root,
                {"cowork://skills/my-skill/SKILL.md"},
                "cowork://",
                targets=[cowork_target],
                evidence=receipted_evidence(skill_md, deploy_root=project_root),
            )
        assert not skill_md.exists()
        assert stats["files_removed"] == 1

    def test_stale_cowork_entry_does_not_error(self, tmp_path: Path) -> None:
        cowork_target = _make_cowork_target(tmp_path)
        project_root = tmp_path / "project"
        project_root.mkdir()
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=tmp_path,
        ):
            stats = BaseIntegrator.sync_remove_files(
                project_root,
                {"cowork://skills/nonexistent/SKILL.md"},
                "cowork://",
                targets=[cowork_target],
                evidence=no_evidence(project_root),
            )
        assert stats["files_removed"] == 0
        assert stats["errors"] == 0

    def test_cowork_entry_skipped_when_resolver_returns_none(self, tmp_path: Path) -> None:
        cowork_target = _make_cowork_target(tmp_path)
        project_root = tmp_path / "project"
        project_root.mkdir()
        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=None,
        ):
            stats = BaseIntegrator.sync_remove_files(
                project_root,
                {"cowork://skills/my-skill/SKILL.md"},
                "cowork://",
                targets=[cowork_target],
                evidence=no_evidence(project_root),
            )
        assert stats["files_removed"] == 0
        # The unresolvable entry is retained for a later run with a root (#3701).
        assert stats["errors"] == 1

    def test_relative_path_entries_unaffected(self, tmp_path: Path) -> None:
        target_file = tmp_path / ".github" / "prompts" / "foo.prompt.md"
        target_file.parent.mkdir(parents=True)
        target_file.write_text("# Prompt")
        stats = BaseIntegrator.sync_remove_files(
            tmp_path,
            {".github/prompts/foo.prompt.md"},
            ".github/prompts/",
            evidence=receipted_evidence(tmp_path),
        )
        assert not target_file.exists()
        assert stats["files_removed"] == 1


class TestCleanupEmptyParentsCowork:
    """Tests for cleanup_empty_parents with cowork root boundary."""

    def test_walk_up_stops_at_cowork_root(self, tmp_path: Path) -> None:
        cowork_root = tmp_path / "cowork-root"
        skill_dir = cowork_root / "my-skill"
        skill_dir.mkdir(parents=True)
        # Simulate file deletion -- dir is now empty
        deleted_file = skill_dir / "SKILL.md"
        BaseIntegrator.cleanup_empty_parents([deleted_file], stop_at=cowork_root)
        assert not skill_dir.exists(), "empty my-skill/ should be removed"
        assert cowork_root.exists(), "cowork_root itself must remain"

    def test_walk_up_does_not_reach_home(self, tmp_path: Path) -> None:
        cowork_root = tmp_path / "deep" / "cowork-root"
        skill_dir = cowork_root / "my-skill"
        skill_dir.mkdir(parents=True)
        deleted_file = skill_dir / "SKILL.md"
        BaseIntegrator.cleanup_empty_parents([deleted_file], stop_at=cowork_root)
        assert (tmp_path / "deep").exists(), "ancestors above stop_at must survive"


# ---------------------------------------------------------------------------
# P2: cowork resolver called at most once per sync_remove_files invocation
# ---------------------------------------------------------------------------


class TestSyncRemoveFilesCoworkResolverCalledOnce:
    """P2: resolve_copilot_cowork_skills_dir must be invoked at most once
    even when multiple cowork:// paths are processed."""

    def test_resolver_called_once_for_five_cowork_paths(self, tmp_path: Path) -> None:
        """With 5 cowork:// entries the resolver is called exactly once
        inside sync_remove_files' cowork branch (validate_deploy_path is
        stubbed so it doesn't contribute extra calls)."""
        cowork_root = tmp_path / "cowork-skills"
        project_root = tmp_path / "project"
        project_root.mkdir()
        cowork_target = _make_cowork_target(cowork_root)

        # Create 5 skill files so they exist on disk
        paths = set()
        for i in range(5):
            skill_dir = cowork_root / f"skill-{i}"
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text(f"# Skill {i}")
            paths.add(f"cowork://skills/skill-{i}/SKILL.md")

        with (
            patch(
                "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
                return_value=cowork_root,
            ) as mock_resolve,
            patch.object(
                BaseIntegrator,
                "validate_deploy_path",
                return_value=True,
            ),
        ):
            stats = BaseIntegrator.sync_remove_files(
                project_root,
                paths,
                "cowork://",
                targets=[cowork_target],
                evidence=receipted_evidence(cowork_root, deploy_root=project_root),
            )

        mock_resolve.assert_called_once()
        assert stats["files_removed"] == 5

    def test_resolver_called_once_when_returns_none(self, tmp_path: Path) -> None:
        """When resolver returns None the call still happens only once."""
        project_root = tmp_path / "project"
        project_root.mkdir()
        cowork_target = _make_cowork_target(tmp_path)

        paths = {f"cowork://skills/skill-{i}/SKILL.md" for i in range(3)}

        with (
            patch(
                "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
                return_value=None,
            ) as mock_resolve,
            patch.object(
                BaseIntegrator,
                "validate_deploy_path",
                return_value=True,
            ),
        ):
            BaseIntegrator.sync_remove_files(
                project_root,
                paths,
                "cowork://",
                targets=[cowork_target],
                evidence=no_evidence(project_root),
            )

        mock_resolve.assert_called_once()

    def test_resolver_not_called_without_cowork_paths(self, tmp_path: Path) -> None:
        """No cowork:// paths means the resolver is never invoked."""
        project_root = tmp_path / "project"
        project_root.mkdir()
        (project_root / ".github" / "prompts").mkdir(parents=True)
        (project_root / ".github" / "prompts" / "a.prompt.md").write_text("x")

        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
        ) as mock_resolve:
            BaseIntegrator.sync_remove_files(
                project_root,
                {".github/prompts/a.prompt.md"},
                ".github/prompts/",
                evidence=receipted_evidence(project_root),
            )

        mock_resolve.assert_not_called()


# ---------------------------------------------------------------------------
# P4: orphan-visibility diagnostic in sync_remove_files
# ---------------------------------------------------------------------------


def _capture_sync_warnings(monkeypatch) -> list[str]:
    """Record the cleanup diagnostics sync_remove_files renders."""
    messages: list[str] = []

    def _record(self, *_a, **_kw):
        messages.extend(d.message for d in self._diagnostics)

    monkeypatch.setattr(DiagnosticCollector, "render_summary", _record)
    return messages


class TestSyncRemoveFilesOrphanWarning:
    """P4: when cowork resolver returns None the function must emit a
    one-time warning with the count of skipped orphan entries.

    Lockfile-listed removals route through the cleanup owner (#3701), so
    the warning is a cleanup diagnostic rendered by sync_remove_files.
    """

    def test_orphan_warning_emitted_once_with_count(self, tmp_path: Path, monkeypatch) -> None:
        project_root = tmp_path / "project"
        project_root.mkdir()
        cowork_target = _make_cowork_target(tmp_path)
        messages = _capture_sync_warnings(monkeypatch)

        paths = {f"cowork://skills/skill-{i}/SKILL.md" for i in range(3)}

        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=None,
        ):
            BaseIntegrator.sync_remove_files(
                project_root,
                paths,
                "cowork://",
                targets=[cowork_target],
                evidence=no_evidence(project_root),
            )

        cowork_msgs = [m for m in messages if "OneDrive path not detected" in m]
        assert len(cowork_msgs) == 1
        msg = cowork_msgs[0]
        assert "3 stale lockfile entries" in msg
        assert "APM_COPILOT_COWORK_SKILLS_DIR" in msg
        assert "apm config set copilot-cowork-skills-dir" in msg

    def test_orphan_warning_singular_for_one_entry(self, tmp_path: Path, monkeypatch) -> None:
        project_root = tmp_path / "project"
        project_root.mkdir()
        cowork_target = _make_cowork_target(tmp_path)
        messages = _capture_sync_warnings(monkeypatch)

        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=None,
        ):
            BaseIntegrator.sync_remove_files(
                project_root,
                {"cowork://skills/only-one/SKILL.md"},
                "cowork://",
                targets=[cowork_target],
                evidence=no_evidence(project_root),
            )

        assert any("1 stale lockfile entry " in m for m in messages)

    def test_no_orphan_warning_when_resolver_succeeds(self, tmp_path: Path, monkeypatch) -> None:
        """No warning emitted when the cowork root resolves successfully."""
        cowork_root = tmp_path / "cowork-skills"
        project_root = tmp_path / "project"
        project_root.mkdir()
        cowork_target = _make_cowork_target(cowork_root)
        messages = _capture_sync_warnings(monkeypatch)

        skill_dir = cowork_root / "my-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("# Skill")

        with patch(
            "apm_cli.integration.copilot_cowork_paths.resolve_copilot_cowork_skills_dir",
            return_value=cowork_root,
        ):
            BaseIntegrator.sync_remove_files(
                project_root,
                {"cowork://skills/my-skill/SKILL.md"},
                "cowork://",
                targets=[cowork_target],
                evidence=receipted_evidence(cowork_root, deploy_root=project_root),
            )

        assert messages == []
        assert not (skill_dir / "SKILL.md").exists()

    def test_no_orphan_warning_without_cowork_paths(self, tmp_path: Path, monkeypatch) -> None:
        """No warning emitted when no cowork:// paths are present."""
        project_root = tmp_path / "project"
        project_root.mkdir()
        (project_root / ".github" / "prompts").mkdir(parents=True)
        (project_root / ".github" / "prompts" / "a.prompt.md").write_text("x")
        messages = _capture_sync_warnings(monkeypatch)

        BaseIntegrator.sync_remove_files(
            project_root,
            {".github/prompts/a.prompt.md"},
            ".github/prompts/",
            evidence=receipted_evidence(project_root),
        )

        assert messages == []


def _glob_home(home: Path, monkeypatch: pytest.MonkeyPatch, *, user_scope: bool):
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.scope import InstallScope, get_source_root

    prompts = home / ".apm" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "mine.prompt.md").write_text("# mine\n", encoding="utf-8")
    (home / "top.prompt.md").write_text("# top level\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    listed: list[str] = []
    real = os.scandir

    def recording(path=".", *args, **kwargs):
        listed.append(os.path.abspath(os.fspath(path)))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", recording)
    with invocation_scope():
        get_source_root(InstallScope.USER if user_scope else InstallScope.PROJECT)
        found = BaseIntegrator.find_files_by_glob(home, "*.prompt.md", subdirs=[".apm/prompts"])
    return sorted(p.name for p in found), str(home) in listed


def test_the_user_scope_source_root_is_never_globbed_as_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6054: at user scope HOME's own top level is not content; only its APM source dirs are."""
    names, home_listed = _glob_home(tmp_path / "home", monkeypatch, user_scope=True)

    assert names == ["mine.prompt.md"]
    assert not home_listed


def test_a_project_rooted_at_home_is_globbed_as_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6054: a project whose root is HOME keeps its top-level content."""
    names, _ = _glob_home(tmp_path / "home", monkeypatch, user_scope=False)

    assert names == ["mine.prompt.md", "top.prompt.md"]
