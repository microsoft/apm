"""Unit tests for skill directory cleanup in ``remove_stale_deployed_files``.

Tests the deferred skill directory removal feature (issue #1483): when a
package is removed and its deployed files include a skill directory entry,
APM should safely remove that directory after deleting individual files
instead of emitting a "Refused to remove directory entry" warning.
"""

from pathlib import Path

import pytest

from apm_cli.install.deployed_paths import skill_bundle_file_entries
from apm_cli.integration.cleanup import (
    _is_skill_directory_entry,
    remove_stale_deployed_files,
)
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector
from tests.utils.deployment_evidence import no_evidence, receipted_evidence


@pytest.fixture
def project_root(tmp_path):
    return tmp_path


@pytest.fixture
def diagnostics():
    return DiagnosticCollector(verbose=False)


def _make_file(root: Path, rel: str, content: str = "hello\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


# ------------------------------------------------------------------
# _is_skill_directory_entry
# ------------------------------------------------------------------


class TestIsSkillDirectoryEntry:
    def test_standard_agents_skill(self):
        assert _is_skill_directory_entry(".agents/skills/my-skill")

    def test_github_skills(self):
        assert _is_skill_directory_entry(".github/skills/coding-lint")

    def test_claude_skills(self):
        assert _is_skill_directory_entry(".claude/skills/my-tool")

    def test_cursor_skills(self):
        assert _is_skill_directory_entry(".cursor/skills/helper")

    def test_too_short_rejected(self):
        assert not _is_skill_directory_entry("skills/name")

    def test_skills_root_rejected(self):
        assert not _is_skill_directory_entry(".agents/skills")

    def test_subdir_within_skill_rejected(self):
        assert not _is_skill_directory_entry(".agents/skills/my-skill/scripts")

    def test_non_skill_directory(self):
        assert not _is_skill_directory_entry(".github/instructions")

    def test_prompts_dir_rejected(self):
        assert not _is_skill_directory_entry(".github/prompts")

    def test_no_skills_component(self):
        assert not _is_skill_directory_entry(".github/agents/my-agent")


# ------------------------------------------------------------------
# Skill directory removal in remove_stale_deployed_files
# ------------------------------------------------------------------


class TestSkillDirectoryCleanup:
    def test_empty_skill_dir_removed_after_files_deleted(self, project_root, diagnostics):
        """Skill dir is empty after individual files are deleted -> rmdir."""
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# My Skill\n")
        # Skill dir entry + file entry, both stale
        stale = [
            ".agents/skills/my-skill",
            ".agents/skills/my-skill/SKILL.md",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(project_root),
            recorded_hashes={
                ".agents/skills/my-skill/SKILL.md": compute_file_hash(
                    project_root / ".agents/skills/my-skill/SKILL.md"
                )
            },
        )
        assert ".agents/skills/my-skill/SKILL.md" in result.deleted
        assert ".agents/skills/my-skill" in result.deleted
        assert not skill_md.exists()
        assert not (project_root / ".agents/skills/my-skill").exists()
        # No "Refused" warnings
        msgs = [d.message for d in diagnostics._diagnostics]
        assert not any("Refused to remove directory entry" in m for m in msgs)

    def test_skill_dir_with_assets_removed_when_hashes_match(self, project_root, diagnostics):
        """Skill dir with remaining APM-tracked files is rmtree'd.

        The asset file is NOT in the stale list, so it remains on disk
        after the first pass. The second pass checks its hash and removes
        the whole directory tree via rmtree.
        """
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        asset = _make_file(project_root, ".agents/skills/my-skill/assets/data.json", '{"a":1}\n')
        # Record hashes for both files
        recorded_hashes = {
            ".agents/skills/my-skill/SKILL.md": compute_file_hash(skill_md),
            ".agents/skills/my-skill/assets/data.json": compute_file_hash(asset),
        }
        # Only the dir entry and SKILL.md are stale -- asset is NOT in the
        # stale list, so it remains after the first pass and the second pass
        # must exercise the rmtree + hash verification path.
        stale = [
            ".agents/skills/my-skill",
            ".agents/skills/my-skill/SKILL.md",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(project_root),
            recorded_hashes=recorded_hashes,
        )
        assert ".agents/skills/my-skill" in result.deleted
        assert not (project_root / ".agents/skills/my-skill").exists()

    @pytest.mark.windows_compat
    def test_skill_dir_removed_when_only_generated_bytecode_remains(
        self,
        project_root,
        diagnostics,
    ):
        skill_dir = project_root / ".agents" / "skills" / "my-skill"
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        helper = _make_file(
            project_root,
            ".agents/skills/my-skill/scripts/helper.py",
            "print('ok')\n",
        )
        bytecode = skill_dir / "scripts" / "__pycache__" / "helper.cpython-312.pyc"
        bytecode.parent.mkdir(parents=True)
        bytecode.write_bytes(b"generated")
        entries = skill_bundle_file_entries(skill_dir, project_root, targets=[])
        recorded_hashes = {entry: compute_file_hash(project_root / entry) for entry in entries}
        stale = [".agents/skills/my-skill", *entries]

        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(project_root),
            recorded_hashes=recorded_hashes,
        )

        assert sorted(entries) == [
            ".agents/skills/my-skill/SKILL.md",
            ".agents/skills/my-skill/scripts/helper.py",
        ]
        assert not skill_md.exists()
        assert not helper.exists()
        assert not skill_dir.exists()
        assert ".agents/skills/my-skill" in result.deleted
        assert result.skipped_unmanaged == []

    def test_skill_dir_preserves_untracked_loose_pyc(self, project_root, diagnostics):
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        loose_pyc = project_root / ".agents" / "skills" / "my-skill" / "notes.pyc"
        loose_pyc.write_bytes(b"user-content")

        result = remove_stale_deployed_files(
            [
                ".agents/skills/my-skill",
                ".agents/skills/my-skill/SKILL.md",
            ],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(skill_md, deploy_root=project_root),
        )

        assert loose_pyc.exists()
        assert ".agents/skills/my-skill" in result.skipped_unmanaged

    def test_skill_dir_preserves_non_bytecode_file_inside_pycache(
        self,
        project_root,
        diagnostics,
    ):
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        note = _make_file(
            project_root,
            ".agents/skills/my-skill/scripts/__pycache__/notes.txt",
            "user-content\n",
        )

        result = remove_stale_deployed_files(
            [
                ".agents/skills/my-skill",
                ".agents/skills/my-skill/SKILL.md",
            ],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(skill_md, deploy_root=project_root),
        )

        assert note.exists()
        assert ".agents/skills/my-skill" in result.skipped_unmanaged

    def test_skill_dir_not_removed_when_user_file_present(self, project_root, diagnostics):
        """Skill dir is NOT removed when it contains user-created files."""
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        # User adds their own file in the skill directory
        _make_file(project_root, ".agents/skills/my-skill/my-notes.txt", "user notes\n")
        stale = [
            ".agents/skills/my-skill",
            ".agents/skills/my-skill/SKILL.md",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(skill_md, deploy_root=project_root),
            recorded_hashes={
                ".agents/skills/my-skill/SKILL.md": compute_file_hash(
                    project_root / ".agents/skills/my-skill/SKILL.md"
                )
            },
        )
        # SKILL.md is deleted (it is a file entry)
        assert ".agents/skills/my-skill/SKILL.md" in result.deleted
        # But directory is skipped because of user file
        assert ".agents/skills/my-skill" in result.skipped_unmanaged
        # User file intact
        assert (project_root / ".agents/skills/my-skill/my-notes.txt").exists()
        msgs = [d.message for d in diagnostics._diagnostics]
        assert any("not owned by APM" in m for m in msgs)
        # Diagnostic should list the blocking file path
        assert any("my-notes.txt" in m for m in msgs)

    def test_skill_dir_not_removed_when_hash_mismatch(self, project_root, diagnostics):
        """Skill dir is NOT removed when a tracked file was user-edited."""
        _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        asset = _make_file(
            project_root,
            ".agents/skills/my-skill/references/guide.md",
            "deployed content\n",
        )
        recorded_hashes = {
            ".agents/skills/my-skill/SKILL.md": compute_file_hash(
                project_root / ".agents/skills/my-skill/SKILL.md"
            ),
            ".agents/skills/my-skill/references/guide.md": compute_file_hash(asset),
        }
        evidence = receipted_evidence(project_root)
        # The user edits the guide after APM deployed it.
        asset.write_text("edited content\n", encoding="utf-8")
        stale = [
            ".agents/skills/my-skill",
            ".agents/skills/my-skill/SKILL.md",
            ".agents/skills/my-skill/references/guide.md",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=evidence,
            recorded_hashes=recorded_hashes,
        )
        # SKILL.md deleted (receipt matches)
        assert ".agents/skills/my-skill/SKILL.md" in result.deleted
        # guide.md skipped (receipt mismatch -> user edit)
        assert ".agents/skills/my-skill/references/guide.md" in result.skipped_user_edit
        # Directory skipped because guide.md is still there with mismatch
        assert ".agents/skills/my-skill" in result.skipped_unmanaged
        assert asset.exists()

    def test_non_skill_dir_still_rejected(self, project_root, diagnostics):
        """Non-skill directory entries still get the old rejection."""
        (project_root / ".github" / "prompts").mkdir(parents=True)
        _make_file(project_root, ".github/prompts/user.prompt.md", "user content\n")
        result = remove_stale_deployed_files(
            [".github/prompts"],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=no_evidence(project_root),
        )
        assert result.deleted == []
        assert ".github/prompts" in result.skipped_unmanaged
        msgs = [d.message for d in diagnostics._diagnostics]
        assert any("Refused to remove directory entry" in m for m in msgs)

    def test_skill_dir_already_gone(self, project_root, diagnostics):
        """Skill dir entry for a non-existent directory is a no-op."""
        result = remove_stale_deployed_files(
            [".agents/skills/gone-skill"],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=no_evidence(project_root),
        )
        # Not an error, not a warning -- just silently clean
        assert result.deleted == []
        assert result.failed == []
        assert result.skipped_unmanaged == []

    def test_no_hashes_keep_skill_file_and_dir(self, project_root, diagnostics):
        """Without deployment evidence nothing is deleted (#3663, #3701)."""
        _make_file(project_root, ".agents/skills/old-skill/SKILL.md", "# Old\n")
        stale = [
            ".agents/skills/old-skill",
            ".agents/skills/old-skill/SKILL.md",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=no_evidence(project_root),
            recorded_hashes=None,
        )
        assert result.deleted == []
        assert ".agents/skills/old-skill/SKILL.md" in result.skipped_unmanaged
        assert ".agents/skills/old-skill" in result.skipped_unmanaged
        assert (project_root / ".agents/skills/old-skill/SKILL.md").exists()

    def test_skill_dir_with_subdirs_removed_when_all_tracked(self, project_root, diagnostics):
        """Skill bundle with scripts/ and assets/ subdirs, all tracked."""
        skill_md = _make_file(project_root, ".agents/skills/full-skill/SKILL.md", "# Full\n")
        script = _make_file(project_root, ".agents/skills/full-skill/scripts/run.sh", "#!/bin/sh\n")
        asset = _make_file(project_root, ".agents/skills/full-skill/assets/img.png", "PNG\n")
        recorded_hashes = {
            ".agents/skills/full-skill/SKILL.md": compute_file_hash(skill_md),
            ".agents/skills/full-skill/scripts/run.sh": compute_file_hash(script),
            ".agents/skills/full-skill/assets/img.png": compute_file_hash(asset),
        }
        stale = [
            ".agents/skills/full-skill",
            ".agents/skills/full-skill/SKILL.md",
            ".agents/skills/full-skill/scripts/run.sh",
            ".agents/skills/full-skill/assets/img.png",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(project_root),
            recorded_hashes=recorded_hashes,
        )
        assert ".agents/skills/full-skill" in result.deleted
        assert not (project_root / ".agents/skills/full-skill").exists()

    def test_path_traversal_in_skill_dir_still_rejected(self, project_root, diagnostics):
        """Path traversal in a skill directory name is caught by Gate 1."""
        result = remove_stale_deployed_files(
            [".agents/skills/../../../etc"],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=no_evidence(project_root),
        )
        assert result.deleted == []
        assert result.skipped_unmanaged == [".agents/skills/../../../etc"]

    def test_symlink_inside_skill_dir_blocks_removal(self, project_root, diagnostics):
        """Symlinks inside a skill directory are treated as user content."""
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        # Create a symlink inside the skill directory
        link = project_root / ".agents/skills/my-skill/link.txt"
        target = project_root / "some-other-file.txt"
        target.write_text("target content\n", encoding="utf-8")
        link.symlink_to(target)
        stale = [
            ".agents/skills/my-skill",
            ".agents/skills/my-skill/SKILL.md",
        ]
        result = remove_stale_deployed_files(
            stale,
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(skill_md, deploy_root=project_root),
            recorded_hashes={
                ".agents/skills/my-skill/SKILL.md": compute_file_hash(
                    project_root / ".agents/skills/my-skill/SKILL.md"
                )
            },
        )
        assert ".agents/skills/my-skill/SKILL.md" in result.deleted
        assert ".agents/skills/my-skill" in result.skipped_unmanaged
        # Symlink and its target remain
        assert link.is_symlink()
        assert target.exists()


class TestDepartingOwnerReleasesUserContentDirectory:
    """Orphan cleanup releases a skill dir kept only for user content (#3677)."""

    def test_orphan_cleanup_releases_dir_holding_only_user_files(self, project_root, diagnostics):
        skill_md = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        notes = _make_file(project_root, ".agents/skills/my-skill/my-notes.txt", "user notes\n")

        result = remove_stale_deployed_files(
            [".agents/skills/my-skill", ".agents/skills/my-skill/SKILL.md"],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(skill_md, deploy_root=project_root),
            recorded_hashes={".agents/skills/my-skill/SKILL.md": compute_file_hash(skill_md)},
            failed_path_retained=False,
        )

        assert notes.exists()
        assert result.released == [".agents/skills/my-skill"]
        assert result.retained == []

    def test_orphan_cleanup_retains_dir_with_edited_apm_member(self, project_root, diagnostics):
        _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
        guide = _make_file(project_root, ".agents/skills/my-skill/guide.md", "deployed\n")
        recorded = {".agents/skills/my-skill/guide.md": compute_file_hash(guide)}
        evidence = receipted_evidence(project_root)
        guide.write_text("edited\n", encoding="utf-8")

        result = remove_stale_deployed_files(
            [
                ".agents/skills/my-skill",
                ".agents/skills/my-skill/SKILL.md",
                ".agents/skills/my-skill/guide.md",
            ],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=evidence,
            recorded_hashes=recorded,
            failed_path_retained=False,
        )

        assert result.released == []
        assert ".agents/skills/my-skill" in result.retained

    @pytest.mark.parametrize("user_file", [False, True], ids=["edited-only", "with-user-file"])
    def test_an_edited_member_is_named_by_one_line(self, project_root, diagnostics, user_file):
        """I9 (#5676 G7): the kept line names the edited member; the skill directory kept
        because of it adds no line. A directory also holding user content is still named."""
        skill = _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "deployed\n")
        recorded = {".agents/skills/my-skill/SKILL.md": compute_file_hash(skill)}
        evidence = receipted_evidence(project_root)
        skill.write_text("my own notes\n", encoding="utf-8")
        if user_file:
            _make_file(project_root, ".agents/skills/my-skill/notes.md", "mine\n")

        result = remove_stale_deployed_files(
            [".agents/skills/my-skill", ".agents/skills/my-skill/SKILL.md"],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=evidence,
            recorded_hashes=recorded,
        )

        lines = [d.message for items in diagnostics.by_category().values() for d in items]
        assert sum(".agents/skills/my-skill/SKILL.md" in line for line in lines) == 1, lines
        dir_lines = [line for line in lines if "skill directory .agents/skills/my-skill" in line]
        assert len(dir_lines) == (1 if user_file else 0), lines
        assert ".agents/skills/my-skill" in result.skipped_unmanaged
        assert skill.read_text(encoding="utf-8") == "my own notes\n"


def test_skill_dir_swapped_to_outside_link_during_sharing_retry_is_not_followed(
    project_root, diagnostics
):
    """A skill dir relinked outside the project while a held file waits loses nothing (#5441)."""
    from unittest.mock import patch

    skill_dir = project_root / ".agents" / "skills" / "my-skill"
    _make_file(project_root, ".agents/skills/my-skill/SKILL.md", "# Skill\n")
    entries = skill_bundle_file_entries(skill_dir, project_root, targets=[])
    recorded_hashes = {entry: compute_file_hash(project_root / entry) for entry in entries}
    victim = _make_file(project_root.parent / "outside-victim", "SKILL.md", "# Skill\n")
    calls = []
    real_unlink = Path.unlink

    def held_then_relinked(path, *args, **kwargs):
        if path.name != "SKILL.md":
            return real_unlink(path, *args, **kwargs)
        calls.append(path)
        if len(calls) > 1:
            return real_unlink(path, *args, **kwargs)
        skill_dir.rename(skill_dir.with_name("moved-away"))
        skill_dir.symlink_to(victim.parent, target_is_directory=True)
        exc = OSError(13, "in use", str(path))
        exc.winerror = 32
        raise exc

    with (
        patch("sys.platform", "win32"),
        patch("time.sleep"),
        patch.object(Path, "unlink", autospec=True, side_effect=held_then_relinked),
    ):
        remove_stale_deployed_files(
            [".agents/skills/my-skill", *entries],
            project_root,
            dep_key="pkg",
            targets=None,
            diagnostics=diagnostics,
            evidence=receipted_evidence(project_root),
            recorded_hashes=recorded_hashes,
        )

    assert len(calls) == 1
    assert victim.read_text(encoding="utf-8") == "# Skill\n"


@pytest.fixture(autouse=True)
def _path_operation_deletes(monkeypatch):
    """These cells patch Path.unlink/rmdir, as on Windows: no dir_fd, so no pinned deletes."""
    monkeypatch.setattr("os.supports_dir_fd", set())
