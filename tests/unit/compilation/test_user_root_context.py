"""Unit tests for apm_cli.compilation.user_root_context.

Covers compile_user_root_contexts() for user-scope root context file generation:

* apm_modules directory discovery
* Target filtering (for_scope, compile_family)
* Global instructions discovery and filtering
* File generation and placement (deploy roots)
* Overwrite protection (generated marker detection)
* Dry-run behavior
* Content generation with Build ID
* Error handling (OSError on read/write)
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# Sentinel value to distinguish "not provided" from "explicitly None"
_UNSET = object()


def _make_target(
    name: str,
    compile_family: str,
    for_scope_returns=_UNSET,
    deploy_root=None,
):
    """Create a mock TargetProfile."""
    target = MagicMock()
    target.name = name
    target.compile_family = compile_family
    target.resolved_deploy_root = deploy_root
    target.root_dir = f".{name}"

    scoped = MagicMock()
    scoped.name = name
    scoped.compile_family = compile_family
    scoped.resolved_deploy_root = deploy_root
    scoped.root_dir = f".{name}"
    scoped.include_scoped_in_user_root_context = False

    if for_scope_returns is _UNSET:
        target.for_scope = MagicMock(return_value=scoped)
    else:
        target.for_scope = MagicMock(return_value=for_scope_returns)

    return target


def _make_instruction(name="global", apply_to=None, content="Use type hints"):
    """Create a mock Instruction."""
    instr = MagicMock()
    instr.name = name
    instr.apply_to = apply_to  # None = global instruction
    instr.content = content
    instr.file_path = Path(f"/tmp/{name}.instructions.md")
    return instr


# ---------------------------------------------------------------------------
# test_no_apm_modules_returns_empty
# ---------------------------------------------------------------------------


class TestNoApmModulesReturnsEmpty:
    """When apm_modules dir does not exist, return []."""

    def test_apm_modules_missing(self, tmp_path):
        """apm_modules directory does not exist -> return []."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        # apm_modules does NOT exist
        targets = [_make_target("claude", "claude")]

        result = compile_user_root_contexts(targets, source_root)

        assert result == []

    def test_apm_modules_is_file_not_dir(self, tmp_path):
        """apm_modules exists as a file (not dir) -> return []."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.touch()  # Create as file, not directory

        targets = [_make_target("claude", "claude")]
        result = compile_user_root_contexts(targets, source_root)

        assert result == []


# ---------------------------------------------------------------------------
# test_skip_when_for_scope_returns_none
# ---------------------------------------------------------------------------


class TestSkipWhenForScopeReturnsNone:
    """Target that does not support user scope (for_scope returns None) is skipped."""

    def test_for_scope_returns_none(self, tmp_path):
        """for_scope(user_scope=True) returns None -> skip target."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        target = _make_target("agents", "agents", for_scope_returns=None)
        result = compile_user_root_contexts([target], source_root)

        assert result == []
        target.for_scope.assert_called_once_with(user_scope=True)


# ---------------------------------------------------------------------------
# test_skip_when_no_root_filename_family
# ---------------------------------------------------------------------------


class TestSkipWhenNoRootFilenameFamily:
    """Target with unknown compile_family (not in _ROOT_FILENAME) is skipped."""

    def test_unknown_compile_family(self, tmp_path):
        """compile_family not in _ROOT_FILENAME map -> skip."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        # Use mock that returns family="unknown"
        target = _make_target("mystery", "unknown")
        result = compile_user_root_contexts([target], source_root)

        assert result == []


# ---------------------------------------------------------------------------
# test_skipped_no_instructions
# ---------------------------------------------------------------------------


class TestSkippedNoInstructions:
    """When no global instructions found, return skipped-no-instructions."""

    def test_no_global_instructions(self, tmp_path):
        """No global instructions in apm_modules -> skipped-no-instructions."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        target = _make_target("claude", "claude")

        primitives = MagicMock()
        primitives.instructions = []  # No instructions at all

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].path is None
        assert result[0].status == "skipped-no-instructions"

    def test_only_scoped_instructions_no_global(self, tmp_path):
        """All instructions are scoped (have apply_to) -> no global -> skipped."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        target = _make_target("claude", "claude")

        # All have apply_to (not global)
        instr = _make_instruction("scoped", apply_to="**/*.py", content="Use hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].status == "skipped-no-instructions"

    def test_opencode_includes_scoped_instructions_in_user_agents_md(self, tmp_path):
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        (source_root / "apm_modules").mkdir(parents=True)
        deploy_root = tmp_path / ".config" / "opencode"
        target = _make_target("opencode", "agents", deploy_root=deploy_root)
        target.for_scope.return_value.include_scoped_in_user_root_context = True
        instr = _make_instruction("python", apply_to="**/*.py", content="Use hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert result[0].status == "written"
        content = (deploy_root / "AGENTS.md").read_text()
        assert "## Files matching `**/*.py`" in content
        assert "Use hints" in content

    def test_opencode_scoped_content_is_independent_of_compile_cwd(self, tmp_path, monkeypatch):
        """A stable source root keeps scoped-section order independent of CWD."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        (source_root / "apm_modules").mkdir(parents=True)
        target = _make_target("opencode", "agents", deploy_root=tmp_path / ".config" / "opencode")
        target.for_scope.return_value.include_scoped_in_user_root_context = True
        first = _make_instruction("first", apply_to="src/**/*.py", content="First")
        second = _make_instruction("second", apply_to="tests/**/*.py", content="Second")
        first.file_path = source_root / "apm_modules" / "z" / "first.instructions.md"
        second.file_path = source_root / "apm_modules" / "a" / "second.instructions.md"
        primitives = MagicMock()
        primitives.instructions = [first, second]

        with patch("apm_cli.primitives.discovery.discover_primitives", return_value=primitives):
            monkeypatch.chdir(tmp_path)
            compile_user_root_contexts([target], source_root)
            first_content = (tmp_path / ".config" / "opencode" / "AGENTS.md").read_bytes()

            monkeypatch.chdir(source_root)
            compile_user_root_contexts([target], source_root)
            second_content = (tmp_path / ".config" / "opencode" / "AGENTS.md").read_bytes()

        assert second_content == first_content

    def test_control_target_excludes_scoped_instructions(self, tmp_path):
        """Targets without the profile policy retain the global-only contract."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        (source_root / "apm_modules").mkdir(parents=True)
        target = _make_target("claude", "claude", deploy_root=tmp_path / ".claude")
        primitives = MagicMock()
        primitives.instructions = [_make_instruction("python", apply_to="**/*.py")]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert result[0].status == "skipped-no-instructions"
        assert not (tmp_path / ".claude" / "CLAUDE.md").exists()


# ---------------------------------------------------------------------------
# test_skipped_hand_authored
# ---------------------------------------------------------------------------


class TestSkippedHandAuthored:
    """Existing file without generated marker is skipped."""

    def test_hand_authored_no_marker(self, tmp_path):
        """Existing file without APM marker -> skipped-hand-authored."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        # Claude deploy root
        deploy_root = tmp_path / ".claude"
        deploy_root.mkdir(parents=True, exist_ok=True)
        output_path = deploy_root / "CLAUDE.md"

        # Write hand-authored file (no marker)
        output_path.write_text("# My custom Claude context\nSome notes here.\n")

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].path == output_path
        assert result[0].status == "skipped-hand-authored"

        # File should NOT have been modified
        existing = output_path.read_text()
        assert existing == "# My custom Claude context\nSome notes here.\n"

    def test_hand_authored_marker_mention_not_first_line(self, tmp_path):
        """A quoted marker in hand-authored content does not grant overwrite ownership."""
        from apm_cli.compilation.agents_compiler import _COPILOT_ROOT_GENERATED_MARKER
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        deploy_root.mkdir(parents=True, exist_ok=True)
        output_path = deploy_root / "CLAUDE.md"
        original = (
            "# My custom Claude context\n"
            "Documenting APM marker behavior:\n"
            f"{_COPILOT_ROOT_GENERATED_MARKER}\n"
        )
        output_path.write_text(original, encoding="utf-8")

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert result[0].status == "skipped-hand-authored"
        assert output_path.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# test_written_new_file
# ---------------------------------------------------------------------------


class TestWrittenNewFile:
    """New file (does not exist) is created with status written."""

    def test_write_new_file(self, tmp_path):
        """No existing file -> create and write with status written."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        # Do NOT create deploy_root; it should be created by the function
        output_path = deploy_root / "CLAUDE.md"

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].path == output_path
        assert result[0].status == "written"

        # File should exist
        assert output_path.exists()
        content = output_path.read_text()
        assert "Generated by APM CLI" in content
        assert "Use type hints" in content

    def test_critical_hidden_character_blocks_write(self, tmp_path):
        """Critical hidden characters produce an error and no root file."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        output_path = deploy_root / "CLAUDE.md"

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Hidden \u202e instruction")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].status == "error:critical hidden characters in compiled output"
        assert result[0].has_critical_security is True
        assert not output_path.exists()


# ---------------------------------------------------------------------------
# test_unchanged
# ---------------------------------------------------------------------------


class TestUnchanged:
    """Existing file that matches generated content has status unchanged."""

    def test_file_unchanged(self, tmp_path):
        """Existing file matches generated content -> unchanged."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        deploy_root.mkdir(parents=True, exist_ok=True)

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        # Generate content and write it once
        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result1 = compile_user_root_contexts([target], source_root)
            assert result1[0].status == "written"

        # Now generate again with the same content
        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result2 = compile_user_root_contexts([target], source_root)

        assert len(result2) == 1
        assert result2[0].target == "claude"
        assert result2[0].status == "unchanged"
        assert "Use type hints" in (deploy_root / "CLAUDE.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# test_dry_run_would_write
# ---------------------------------------------------------------------------


class TestDryRunWouldWrite:
    """dry_run=True produces status would-write without writing file."""

    def test_dry_run_no_file_written(self, tmp_path):
        """dry_run=True -> would-write, no file created."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        # Do NOT create deploy_root
        output_path = deploy_root / "CLAUDE.md"

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root, dry_run=True)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].path == output_path
        assert result[0].status == "would-write"

        # File should NOT exist (no write happened)
        assert not output_path.exists()


# ---------------------------------------------------------------------------
# test_marker_in_written_file
# ---------------------------------------------------------------------------


class TestMarkerInWrittenFile:
    """Written file contains the _COPILOT_ROOT_GENERATED_MARKER."""

    def test_marker_present_in_generated_file(self, tmp_path):
        """Generated file contains APM marker for overwrite detection."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        output_path = deploy_root / "CLAUDE.md"

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert result[0].status == "written"
        content = output_path.read_text()
        # Check for the marker (from agents_compiler)
        assert "Generated by APM CLI from .apm/ primitives" in content


# ---------------------------------------------------------------------------
# test_claude_config_dir
# ---------------------------------------------------------------------------


class TestClaudeConfigDir:
    """Resolved deploy root is honored when set."""

    def test_resolved_deploy_root_honored(self, tmp_path):
        """resolved_deploy_root is used instead of home()/.claude."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        # Use a non-standard deploy root
        custom_root = tmp_path / "custom_deploy"
        output_path = custom_root / "CLAUDE.md"

        target = _make_target("claude", "claude", deploy_root=custom_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].path == output_path
        assert result[0].status == "written"

        # File should be at custom_root, not home()/.claude
        assert output_path.exists()


# ---------------------------------------------------------------------------
# test_multiple_targets
# ---------------------------------------------------------------------------


class TestMultipleTargets:
    """Multiple targets are processed in sequence."""

    def test_multiple_targets_all_written(self, tmp_path):
        """Multiple targets, all write their files."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        claude_root = tmp_path / ".claude"
        codex_root = tmp_path / ".codex"

        targets = [
            _make_target("claude", "claude", deploy_root=claude_root),
            _make_target("codex", "agents", deploy_root=codex_root),
        ]

        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts(targets, source_root)

        assert len(result) == 2
        assert result[0].target == "claude"
        assert result[0].status == "written"
        assert result[1].target == "codex"
        assert result[1].status == "written"

        # Both files exist
        assert (claude_root / "CLAUDE.md").exists()
        assert (codex_root / "AGENTS.md").exists()


# ---------------------------------------------------------------------------
# Copilot (compile_family vscode) has no user-scope root reader (#5553)
# ---------------------------------------------------------------------------


class TestCopilotNativeOnlyUserRoot:
    """~/.copilot/AGENTS.md is never written; only a generated legacy copy is cleaned."""

    @pytest.fixture(autouse=True)
    def _no_inherited_custom_dirs(self, monkeypatch):
        monkeypatch.delenv("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", raising=False)

    def _compile(self, tmp_path, *, dry_run=False, clean=False):
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        (source_root / "apm_modules").mkdir(parents=True, exist_ok=True)
        targets = [
            _make_target("copilot", "vscode", deploy_root=tmp_path / ".copilot"),
            _make_target("codex", "agents", deploy_root=tmp_path / ".codex"),
        ]
        primitives = MagicMock()
        primitives.instructions = [_make_instruction("global", content="Use type hints")]
        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            return compile_user_root_contexts(targets, source_root, dry_run=dry_run, clean=clean)

    def _legacy_copy(self, tmp_path) -> Path:
        from apm_cli.compilation.user_root_context import _generate_content

        legacy = tmp_path / ".copilot" / "AGENTS.md"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text(
            _generate_content([_make_instruction("global", content="Use type hints")]),
            encoding="utf-8",
        )
        return legacy

    def test_copilot_root_not_written_while_codex_is(self, tmp_path):
        results = self._compile(tmp_path)

        statuses = {r.target: r.status for r in results}
        assert statuses == {"copilot": "skipped-native-rules", "codex": "written"}
        assert not (tmp_path / ".copilot" / "AGENTS.md").exists()
        assert "Use type hints" in (tmp_path / ".codex" / "AGENTS.md").read_text()

    def test_unchanged_generated_copy_needs_explicit_clean(self, tmp_path):
        legacy = self._legacy_copy(tmp_path)
        before = legacy.read_bytes()

        assert self._compile(tmp_path)[0].status == "skipped-redundant"
        assert legacy.read_bytes() == before
        assert self._compile(tmp_path, clean=True, dry_run=True)[0].status == "would-remove"
        assert legacy.read_bytes() == before

        assert self._compile(tmp_path, clean=True)[0].status == "removed"
        assert not legacy.exists()

    @pytest.mark.parametrize(
        ("ownership", "expected"),
        [("hand-authored", "skipped-hand-authored"), ("edited", "skipped-modified")],
    )
    def test_clean_never_removes_user_content(self, tmp_path, ownership, expected):
        legacy = self._legacy_copy(tmp_path)
        if ownership == "hand-authored":
            legacy.write_text("# My Copilot notes\n", encoding="utf-8")
        else:
            legacy.write_text(legacy.read_text() + "\nMy edit\n", encoding="utf-8")
        before = legacy.read_bytes()

        assert self._compile(tmp_path, clean=True)[0].status == expected
        assert legacy.read_bytes() == before

    @pytest.mark.parametrize("listed", ["exact", "among-others", "unrelated"])
    def test_custom_instruction_dirs_reader_keeps_the_root(self, tmp_path, monkeypatch, listed):
        legacy = self._legacy_copy(tmp_path)
        before = legacy.read_bytes()
        root = tmp_path / ".copilot"
        value = {
            "exact": str(root),
            "among-others": f"{tmp_path / 'other'}, {root}/ ,",
            "unrelated": str(tmp_path / "other"),
        }[listed]
        monkeypatch.setenv("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", value)

        status = self._compile(tmp_path, clean=True)[0].status

        if listed == "unrelated":
            assert status == "removed"
            assert not legacy.exists()
        else:
            assert status == "skipped-env-reader"
            assert legacy.read_bytes() == before
            assert self._compile(tmp_path)[0].status == "skipped-env-reader"

    def test_symlinked_root_and_destination_are_preserved(self, tmp_path):
        legacy = self._legacy_copy(tmp_path)
        destination = tmp_path / ".copilot" / "saved.md"
        legacy.rename(destination)
        before = destination.read_bytes()
        try:
            legacy.symlink_to(destination)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"Symlinks unavailable: {exc}")

        assert self._compile(tmp_path, clean=True)[0].status == "skipped-symlink"
        assert legacy.is_symlink()
        assert destination.read_bytes() == before


# ---------------------------------------------------------------------------
# test_error_on_read
# ---------------------------------------------------------------------------


class TestErrorOnRead:
    """OSError during read returns error status."""

    def test_oserror_on_read_existing_file(self, tmp_path):
        """Cannot read existing file -> error:<msg>."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        deploy_root.mkdir(parents=True, exist_ok=True)
        output_path = deploy_root / "CLAUDE.md"
        output_path.write_text("existing content")

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        # The root reader's non-blocking open fails (#5627: no read_text).
        with (
            patch(
                "apm_cli.primitives.discovery.discover_primitives",
                return_value=primitives,
            ),
            patch(
                "apm_cli.compilation.root_context_protection.open_regular_file",
                side_effect=OSError("permission denied"),
            ),
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].status.startswith("error:")
        assert "permission denied" in result[0].status
        assert output_path.read_text() == "existing content"


# ---------------------------------------------------------------------------
# test_error_on_write
# ---------------------------------------------------------------------------


class TestErrorOnWrite:
    """OSError during write returns error status."""

    def test_oserror_on_write_new_file(self, tmp_path):
        """Cannot write new file -> error:<msg>."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        # Patch write_text to raise OSError
        with (
            patch(
                "apm_cli.primitives.discovery.discover_primitives",
                return_value=primitives,
            ),
            patch(
                "apm_cli.compilation.output_writer.CompiledOutputWriter.write_many",
                side_effect=OSError("disk full"),
            ),
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].status.startswith("error:")
        assert "disk full" in result[0].status
        assert not (deploy_root / "CLAUDE.md").exists()


# ---------------------------------------------------------------------------
# test_symlink_escape
# ---------------------------------------------------------------------------


class TestSymlinkEscape:
    """Symlinked output files that escape deploy root are rejected."""

    def test_output_symlink_escape_returns_error(self, tmp_path):
        """Root context symlink pointing outside deploy root is not followed."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"
        deploy_root.mkdir()
        outside = tmp_path / "outside.md"
        outside.write_text("outside content", encoding="utf-8")
        (deploy_root / "CLAUDE.md").symlink_to(outside)

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = compile_user_root_contexts([target], source_root)

        assert len(result) == 1
        assert result[0].target == "claude"
        assert result[0].status.startswith("error:")
        assert "outside" in result[0].status
        assert outside.read_text(encoding="utf-8") == "outside content"


# ---------------------------------------------------------------------------
# test_logger_usage
# ---------------------------------------------------------------------------


class TestLoggerUsage:
    """Logger is used for debug/info/warning output."""

    def test_logger_called_on_success(self, tmp_path):
        """Logger receives debug calls for various steps."""
        from apm_cli.compilation.user_root_context import compile_user_root_contexts

        source_root = tmp_path / "source"
        source_root.mkdir()
        apm_modules = source_root / "apm_modules"
        apm_modules.mkdir()

        deploy_root = tmp_path / ".claude"

        target = _make_target("claude", "claude", deploy_root=deploy_root)
        instr = _make_instruction("global", apply_to=None, content="Use type hints")
        primitives = MagicMock()
        primitives.instructions = [instr]

        mock_logger = MagicMock(spec=logging.Logger)

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            compile_user_root_contexts([target], source_root, logger=mock_logger)

        # Logger should have received debug/info calls
        assert mock_logger.debug.called or mock_logger.info.called
        assert "Use type hints" in (deploy_root / "CLAUDE.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# test_discover_global_instructions
# ---------------------------------------------------------------------------


class TestDiscoverGlobalInstructions:
    """discover_global_instructions() shared helper behavior."""

    def test_missing_apm_modules_returns_empty(self, tmp_path):
        """No apm_modules dir -> empty list."""
        from apm_cli.compilation.user_root_context import discover_global_instructions

        source_root = tmp_path / "source"
        source_root.mkdir()

        assert discover_global_instructions(source_root) == []

    def test_filters_out_scoped_instructions(self, tmp_path):
        """Only apply_to-less (global) instructions are returned, sorted by path."""
        from apm_cli.compilation.user_root_context import discover_global_instructions

        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "apm_modules").mkdir()

        global_b = _make_instruction("bbb", apply_to=None, content="B")
        global_b.file_path = Path("/tmp/bbb.instructions.md")
        global_a = _make_instruction("aaa", apply_to=None, content="A")
        global_a.file_path = Path("/tmp/aaa.instructions.md")
        scoped = _make_instruction("scoped", apply_to="**/*.py", content="S")

        primitives = MagicMock()
        primitives.instructions = [global_b, scoped, global_a]

        with patch(
            "apm_cli.primitives.discovery.discover_primitives",
            return_value=primitives,
        ):
            result = discover_global_instructions(source_root)

        # scoped dropped; remaining sorted by file_path (aaa before bbb)
        assert result == [global_a, global_b]


# ---------------------------------------------------------------------------
# Codex user-scope root honours CODEX_HOME (issue #3483)
# ---------------------------------------------------------------------------


def _seed_global_instruction(source_root: Path) -> None:
    """Write one real global instruction into a package under apm_modules."""
    instructions_dir = (
        source_root / "apm_modules" / "example" / "instructions" / ".apm" / "instructions"
    )
    instructions_dir.mkdir(parents=True)
    (instructions_dir / "global.instructions.md").write_text(
        "---\ndescription: Global test instruction\n---\n\nUse concise responses.\n",
        encoding="utf-8",
    )


class TestCodexHomeUserRootCompile:
    """``compile_user_root_contexts`` writes Codex AGENTS.md under CODEX_HOME."""

    @staticmethod
    def _compile(home: Path, monkeypatch):
        from apm_cli.compilation.user_root_context import compile_user_root_contexts
        from apm_cli.integration.targets import KNOWN_TARGETS

        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        source_root = home / ".apm"
        _seed_global_instruction(source_root)
        return compile_user_root_contexts([KNOWN_TARGETS["codex"]], source_root)

    def test_codex_home_under_home_receives_agents_md(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        codex_home = home / ".config" / "codex"
        monkeypatch.setenv("CODEX_HOME", str(codex_home))

        result = self._compile(home, monkeypatch)

        assert [(r.target, r.status) for r in result] == [("codex", "written")]
        assert result[0].path == codex_home / "AGENTS.md"
        assert "Use concise responses." in (codex_home / "AGENTS.md").read_text(encoding="utf-8")
        assert not (home / ".codex").exists()

    def test_codex_home_outside_home_receives_agents_md(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        codex_home = tmp_path / "elsewhere" / "codex"
        monkeypatch.setenv("CODEX_HOME", str(codex_home))

        result = self._compile(home, monkeypatch)

        assert [(r.target, r.status) for r in result] == [("codex", "written")]
        assert (codex_home / "AGENTS.md").is_file()
        assert not (home / ".codex").exists()

    def test_unset_codex_home_defaults_to_home_dot_codex(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.delenv("CODEX_HOME", raising=False)

        result = self._compile(home, monkeypatch)

        assert [(r.target, r.status) for r in result] == [("codex", "written")]
        assert result[0].path == home / ".codex" / "AGENTS.md"
        assert (home / ".codex" / "AGENTS.md").is_file()

    def test_blank_codex_home_defaults_to_home_dot_codex(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.setenv("CODEX_HOME", "   ")

        result = self._compile(home, monkeypatch)

        assert [(r.target, r.status) for r in result] == [("codex", "written")]
        assert (home / ".codex" / "AGENTS.md").is_file()

    def test_relative_codex_home_fails_without_writing(self, tmp_path, monkeypatch):
        import pytest

        from apm_cli.utils.path_security import PathTraversalError

        home = tmp_path / "home"
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CODEX_HOME", "relative/codex")

        with pytest.raises(PathTraversalError, match="CODEX_HOME is set to a non-absolute path"):
            self._compile(home, monkeypatch)

        assert not (home / ".codex").exists()
        assert not (tmp_path / "relative").exists()


def _instruction(root: Path, rel: str, apply_to: str | None) -> None:
    path = root / "apm_modules" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f'applyTo: "{apply_to}"\n' if apply_to else ""
    path.write_text(f"---\ndescription: d\n{front}---\nBody\n", encoding="utf-8")


_PRESENCE_WORLDS = {
    "none": [],
    "global": [("o/p/.apm/instructions/g.instructions.md", None)],
    "scoped-only": [("o/p/.apm/instructions/s.instructions.md", "**/*.py")],
    "both": [
        ("o/p/.apm/instructions/s.instructions.md", "**/*.py"),
        ("o/q/.apm/instructions/g.instructions.md", None),
    ],
    "same-name-scoped-first": [
        ("a/p/.apm/instructions/x.instructions.md", "**/*.py"),
        ("b/p/.apm/instructions/x.instructions.md", None),
    ],
    "same-name-global-first": [
        ("a/p/.apm/instructions/x.instructions.md", None),
        ("b/p/.apm/instructions/x.instructions.md", "**/*.py"),
    ],
    "unparseable-then-global": [
        ("a/p/.apm/instructions/x.instructions.md", "BROKEN"),
        ("b/p/.apm/instructions/x.instructions.md", None),
    ],
}


@pytest.mark.parametrize("include_scoped", [False, True])
@pytest.mark.parametrize("world", sorted(_PRESENCE_WORLDS))
def test_instruction_presence_agrees_with_global_discovery(
    tmp_path: Path, world: str, include_scoped: bool
) -> None:
    """#5838 slice 3c: the install hint's cheap check answers as the full discovery would."""
    from apm_cli.compilation.user_root_context import (
        discover_global_instructions,
        global_instruction_presence,
    )
    from apm_cli.primitives.discovery import clear_discovery_cache

    for rel, apply_to in _PRESENCE_WORLDS[world]:
        if apply_to == "BROKEN":
            path = tmp_path / "apm_modules" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("---\n: [unclosed\n---\nBody\n", encoding="utf-8")
        else:
            _instruction(tmp_path, rel, apply_to)
    clear_discovery_cache()
    found = discover_global_instructions(tmp_path, include_scoped=include_scoped)
    expected = (bool(found), any(not instruction.apply_to for instruction in found))
    assert global_instruction_presence(tmp_path, include_scoped=include_scoped) == expected
