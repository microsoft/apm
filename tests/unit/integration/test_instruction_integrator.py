"""Tests for instruction integration functionality."""

import json
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.integration.base_integrator import IntegrationResult
from apm_cli.integration.instruction_integrator import InstructionIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, GitReferenceType, PackageInfo, ResolvedReference
from apm_cli.utils.yaml_io import loads_frontmatter
from tests.utils.deployment_evidence import prove_overwrites, receipted_evidence


def _make_package_info(package_dir, name="test-pkg"):
    """Helper shared across test classes."""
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


_PY_SCOPED = "---\napplyTo: '**/*.py'\n---\n\n"


class TestInstructionIntegrator:
    """Test instruction integration logic."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_package_info(self, package_dir, name="test-pkg"):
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

    # ===== Discovery =====

    def test_should_integrate_always_returns_true(self):
        assert self.integrator.should_integrate(self.project_root) is True

    def test_find_instruction_files_in_apm_instructions(self):
        """Finds *.instructions.md files under .apm/instructions/."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n# Python rules"
        )
        (inst_dir / "readme.md").write_text("# Not an instruction")

        files = self.integrator.find_instruction_files(pkg)
        assert len(files) == 1
        assert files[0].name == "python.instructions.md"

    def test_find_instruction_files_returns_empty_when_no_dir(self):
        pkg = self.project_root / "package"
        pkg.mkdir()
        assert self.integrator.find_instruction_files(pkg) == []

    def test_find_multiple_instruction_files(self):
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")
        (inst_dir / "testing.instructions.md").write_text("# Testing")
        (inst_dir / "security.instructions.md").write_text("# Security")

        files = self.integrator.find_instruction_files(pkg)
        assert len(files) == 3

    # ===== Copy =====

    def test_copy_instruction_verbatim(self):
        """Copies content without modification when no link resolver."""
        source = self.project_root / "source.instructions.md"
        target = self.project_root / "target.instructions.md"
        content = "---\napplyTo: '**/*.py'\n---\n# Python coding standards\n\nUse type hints."
        source.write_text(content)

        self.integrator.copy_instruction(source, target)
        assert target.read_text() == content

    def test_copy_instruction_preserves_frontmatter(self):
        """Frontmatter with applyTo is preserved exactly."""
        source = self.project_root / "source.instructions.md"
        target = self.project_root / "target.instructions.md"
        content = (
            "---\napplyTo: 'src/**/*.ts'\ndescription: TypeScript guidelines\n---\n\n# TS Rules"
        )
        source.write_text(content)

        self.integrator.copy_instruction(source, target)
        assert target.read_text() == content

    def test_direct_identity_target_rejects_invalid_frontmatter_before_writes(self):
        """Direct target integration keeps the same validation boundary as install."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        package_dir = self.project_root / "package"
        instruction_dir = package_dir / ".apm" / "instructions"
        instruction_dir.mkdir(parents=True)
        (instruction_dir / "broken.instructions.md").write_text(
            "---\napplyTo: [\n---\n# Invalid\n",
            encoding="utf-8",
        )

        with pytest.raises(yaml.YAMLError, match="Rejected frontmatter"):
            self.integrator.integrate_instructions_for_target(
                KNOWN_TARGETS["copilot"],
                self._make_package_info(package_dir),
                self.project_root,
            )

        assert not (self.project_root / ".github/instructions").exists()

    def test_preflight_force_report_does_not_claim_deployment(self):
        """Preflight labels a force override without claiming files were written."""
        from unittest.mock import patch

        from apm_cli.security.gate import SecurityGate

        source = self.project_root / "forced.instructions.md"
        source.write_text("# Rule\n", encoding="utf-8")
        diagnostics = Mock()
        verdict = Mock(has_findings=True, should_block=False)

        with (
            patch.object(SecurityGate, "scan_text", return_value=verdict),
            patch.object(SecurityGate, "report") as report,
        ):
            self.integrator._prepare_instruction(
                source,
                force=True,
                diagnostics=diagnostics,
                package_name="pkg",
            )

        report.assert_called_once_with(
            verdict,
            diagnostics,
            package="pkg",
            force=True,
            force_action="Allowed by preflight",
            force_detail=(
                "Decoded frontmatter contains critical hidden characters; "
                "edit the escaped value in forced.instructions.md"
            ),
        )

    @pytest.mark.windows_compat
    def test_identity_target_materializes_preflight_validated_content(self):
        """Identity deployment writes the bytes validated during preflight."""
        from unittest.mock import patch

        from apm_cli.integration.targets import KNOWN_TARGETS

        package_dir = self.project_root / "package"
        instruction_dir = package_dir / ".apm" / "instructions"
        instruction_dir.mkdir(parents=True)
        source = instruction_dir / "python.instructions.md"
        source.write_text("# Validated content\n", encoding="utf-8")
        package_info = self._make_package_info(package_dir)
        source_plan = DeployableSourcePlan(
            package_dir.resolve(),
            frozenset({".apm/instructions/python.instructions.md"}),
        )

        self.integrator.preflight_instructions_for_targets(
            [KNOWN_TARGETS["copilot"]],
            package_info,
            self.project_root,
            source_plan,
        )
        changed = "---\napplyTo: [\n---\n# Changed after preflight\n"
        source.write_text(changed, encoding="utf-8")
        deployed = self.project_root / ".github/instructions/python.instructions.md"
        deployed.parent.mkdir(parents=True)
        deployed.write_bytes(b"# Resolved link\n")

        def resolve_prepared(content, _source, _target):
            assert content == "# Validated content\n"
            return "# Resolved link\n", 1

        with patch.object(self.integrator, "resolve_links", side_effect=resolve_prepared):
            result = self.integrator.integrate_instructions_for_target(
                KNOWN_TARGETS["copilot"],
                package_info,
                self.project_root,
                source_plan=source_plan,
            )

        assert result.files_integrated == 0
        assert result.files_adopted == 1
        assert result.target_paths == [deployed]
        assert deployed.read_text(encoding="utf-8") == "# Resolved link\n"

    # ===== Integration =====

    def test_integrate_creates_target_directory(self):
        """Creates .github/instructions/ if it doesn't exist."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        (self.project_root / ".github").mkdir()
        pkg_info = self._make_package_info(pkg)

        result = self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        assert result.files_integrated == 1
        assert (self.project_root / ".github" / "instructions").exists()

    def test_integrate_returns_integration_result(self):
        """Returns IntegrationResult (shared base type, not custom dataclass)."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        pkg_info = self._make_package_info(pkg)
        result = self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        assert isinstance(result, IntegrationResult)

    def test_integrate_keeps_original_filename(self):
        """Deploys with original filename — no suffix, no renaming."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python rules")

        pkg_info = self._make_package_info(pkg)
        self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        target = self.project_root / ".github" / "instructions" / "python.instructions.md"
        assert target.exists()
        assert target.read_text() == "# Python rules"

    def test_integrate_blocks_when_no_manifest(self):
        """Without managed_files (no manifest), a pre-existing file is treated as a collision."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# New version")

        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Old version")

        pkg_info = self._make_package_info(pkg)
        result = self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        # managed_files=None is now treated as empty set -> collision -> file protected
        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert (target_dir / "python.instructions.md").read_text() == "# Old version"

    def test_integrate_skips_user_file_collision(self):
        """Skips user-authored file when managed_files says it's not APM-owned."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM version")

        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# User version")

        pkg_info = self._make_package_info(pkg)
        # managed_files is empty set — python.instructions.md not in it → user-authored
        result = self.integrator.integrate_package_instructions(
            pkg_info, self.project_root, managed_files=set()
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert (target_dir / "python.instructions.md").read_text() == "# User version"

    def test_integrate_overwrites_managed_file(self, monkeypatch):
        """Overwrites file when managed_files includes it (APM-owned)."""
        prove_overwrites(monkeypatch)
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Updated APM version")

        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Old APM version")

        pkg_info = self._make_package_info(pkg)
        managed = {".github/instructions/python.instructions.md"}
        result = self.integrator.integrate_package_instructions(
            pkg_info, self.project_root, managed_files=managed
        )

        assert result.files_integrated == 1
        assert (target_dir / "python.instructions.md").read_text() == "# Updated APM version"

    def test_integrate_force_overwrites_user_file(self):
        """Force flag overrides collision detection."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM version")

        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# User version")

        pkg_info = self._make_package_info(pkg)
        result = self.integrator.integrate_package_instructions(
            pkg_info, self.project_root, force=True, managed_files=set()
        )

        assert result.files_integrated == 1
        assert (target_dir / "python.instructions.md").read_text() == "# APM version"

    def test_integrate_multiple_files_from_one_package(self):
        """Integrates all instruction files from a single package."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")
        (inst_dir / "testing.instructions.md").write_text("# Testing")

        pkg_info = self._make_package_info(pkg)
        result = self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        assert result.files_integrated == 2
        target_dir = self.project_root / ".github" / "instructions"
        assert (target_dir / "python.instructions.md").exists()
        assert (target_dir / "testing.instructions.md").exists()

    def test_integrate_returns_empty_when_no_instructions(self):
        """Returns zero-result when package has no instruction files."""
        pkg = self.project_root / "package"
        pkg.mkdir()

        pkg_info = self._make_package_info(pkg)
        result = self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        assert result.files_integrated == 0
        assert result.target_paths == []

    def test_integrate_preserves_user_files_with_different_names(self):
        """User-authored instruction files with different names are untouched."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM Python")

        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "my-custom.instructions.md").write_text("# My custom instructions")

        pkg_info = self._make_package_info(pkg)
        self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        assert (target_dir / "my-custom.instructions.md").read_text() == "# My custom instructions"
        assert (target_dir / "python.instructions.md").read_text() == "# APM Python"

    def test_integrate_target_paths_are_absolute(self):
        """Target paths in result are absolute Path objects for deployed_files tracking."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        pkg_info = self._make_package_info(pkg)
        result = self.integrator.integrate_package_instructions(pkg_info, self.project_root)

        assert len(result.target_paths) == 1
        tp = result.target_paths[0]
        assert tp.is_absolute()
        assert (
            tp.relative_to(self.project_root).as_posix()
            == ".github/instructions/python.instructions.md"
        )


class TestInstructionSyncIntegration:
    """Test sync_integration (manifest-based removal for uninstall)."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_sync_removes_managed_files(self):
        """Removes files listed in managed_files from deployed_files manifest."""
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Python")
        (target_dir / "testing.instructions.md").write_text("# Testing")

        managed = {
            ".github/instructions/python.instructions.md",
            ".github/instructions/testing.instructions.md",
        }
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["copilot"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 2
        assert not (target_dir / "python.instructions.md").exists()
        assert not (target_dir / "testing.instructions.md").exists()

    def test_sync_preserves_unmanaged_files(self):
        """Files not in managed_files are preserved (user-authored)."""
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# APM Python")
        (target_dir / "my-custom.instructions.md").write_text("# User-authored")

        managed = {".github/instructions/python.instructions.md"}
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["copilot"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 1
        assert not (target_dir / "python.instructions.md").exists()
        assert (target_dir / "my-custom.instructions.md").exists()

    def test_sync_without_manifest_preserves_instruction_files(self):
        """Without managed_files, nothing is lockfile-tracked, so nothing is removed."""
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Python")
        (target_dir / "testing.instructions.md").write_text("# Testing")

        apm_package = Mock()
        result = self.integrator.sync_integration(
            apm_package, self.project_root, managed_files=None
        )

        assert result["files_removed"] == 0
        assert (target_dir / "python.instructions.md").exists()
        assert (target_dir / "testing.instructions.md").exists()

    def test_sync_without_manifest_preserves_all_files(self):
        """Without managed_files, user instructions and other files are preserved."""
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Python")
        (target_dir / "README.md").write_text("# Readme")
        (target_dir / "notes.txt").write_text("notes")

        apm_package = Mock()
        result = self.integrator.sync_integration(
            apm_package, self.project_root, managed_files=None
        )

        assert result["files_removed"] == 0
        assert (target_dir / "python.instructions.md").exists()
        assert (target_dir / "README.md").exists()
        assert (target_dir / "notes.txt").exists()

    def test_sync_handles_missing_instructions_dir(self):
        """Gracefully handles missing .github/instructions/."""
        apm_package = Mock()
        result = self.integrator.sync_integration(apm_package, self.project_root)

        assert result["files_removed"] == 0
        assert result["errors"] == 0

    def test_sync_empty_managed_files_removes_nothing(self):
        """Empty managed_files set removes nothing."""
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Python")

        apm_package = Mock()
        result = self.integrator.sync_integration(
            apm_package, self.project_root, managed_files=set()
        )

        assert result["files_removed"] == 0
        assert (target_dir / "python.instructions.md").exists()

    def test_sync_skips_files_not_on_disk(self):
        """Managed files that don't exist on disk are gracefully skipped."""
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)

        managed = {".github/instructions/nonexistent.instructions.md"}
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["copilot"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 0


class TestInstructionNameCollision:
    """Test behavior when APM instruction filenames collide with user files."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_package_info(self, package_dir, name="test-pkg"):
        package = APMPackage(
            name=name,
            version="1.0.0",
            package_path=package_dir,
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

    def test_install_overwrites_when_managed(self, monkeypatch):
        """APM-managed file with same name is overwritten."""
        prove_overwrites(monkeypatch)
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM Python standards")

        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)
        (target_dir / "python.instructions.md").write_text("# Old version")

        pkg_info = self._make_package_info(pkg)
        managed = {".github/instructions/python.instructions.md"}
        result = self.integrator.integrate_package_instructions(
            pkg_info, self.project_root, managed_files=managed
        )

        assert result.files_integrated == 1
        assert (target_dir / "python.instructions.md").read_text() == "# APM Python standards"

    def test_two_packages_same_instruction_name_last_wins(self, monkeypatch):
        """When two packages deploy the same filename, last-installed wins (managed file update)."""
        prove_overwrites(monkeypatch)
        target_dir = self.project_root / ".github" / "instructions"
        target_dir.mkdir(parents=True)

        # Package A installs first (no pre-existing file)
        pkg_a = self.project_root / "pkg-a"
        inst_a = pkg_a / ".apm" / "instructions"
        inst_a.mkdir(parents=True)
        (inst_a / "python.instructions.md").write_text("# Package A rules")
        info_a = self._make_package_info(pkg_a, "pkg-a")
        self.integrator.integrate_package_instructions(info_a, self.project_root)

        # Package B installs second — same filename.
        # The file from pkg-A is in managed_files (recorded by the lockfile on first install),
        # so pkg-B is allowed to overwrite it.
        pkg_b = self.project_root / "pkg-b"
        inst_b = pkg_b / ".apm" / "instructions"
        inst_b.mkdir(parents=True)
        (inst_b / "python.instructions.md").write_text("# Package B rules")
        info_b = self._make_package_info(pkg_b, "pkg-b")
        managed = {".github/instructions/python.instructions.md"}
        self.integrator.integrate_package_instructions(
            info_b, self.project_root, managed_files=managed
        )

        # Last write wins when the file is in managed_files
        assert (target_dir / "python.instructions.md").read_text() == "# Package B rules"


# ==================================================================
# Cursor Rules (.mdc) tests
# ==================================================================


class TestConvertToCursorRules:
    """Test the frontmatter conversion helper."""

    @pytest.mark.windows_compat
    @pytest.mark.parametrize("field", ["description", "applyTo"])
    @pytest.mark.parametrize("codepoint", [0, 0x0B, 0x1C, 0x80, 0x9F, 0xFFFE, 0xFFFF])
    def test_escaped_source_controls_preserve_frontmatter(self, field: str, codepoint: int) -> None:
        content = f'---\n{field}: "before\\u{codepoint:04x}after"\n---\n# Body\n'
        rendered = InstructionIntegrator._convert_to_cursor_rules(content)
        parsed = loads_frontmatter(rendered)
        key = "globs" if field == "applyTo" else field
        assert parsed.metadata[key] == f"before{chr(codepoint)}after"
        assert parsed.content == "# Body"
        assert chr(codepoint) not in rendered
        rendered.encode("utf-8")

    def test_maps_apply_to_to_globs(self):
        content = "---\napplyTo: 'src/**/*.py'\n---\n\n# Python rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        # Plain (unquoted) scalar, matching Cursor's documented .mdc format.
        assert "globs: src/**/*.py" in result
        assert "applyTo" not in result

    def test_maps_universal_apply_to_to_always_apply(self):
        content = "---\napplyTo: '**'\ndescription: Repository guardrails\n---\n\n# Guardrails"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "alwaysApply: true" in result
        assert "globs" not in result
        assert "description: Repository guardrails" in result
        assert "applyTo" not in result

    def test_padded_universal_apply_to_to_always_apply(self):
        content = "---\napplyTo: '  **  '\n---\n\n# Global rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "alwaysApply: true" in result
        assert "globs" not in result

    def test_list_valued_universal_apply_to_to_always_apply(self):
        content = "---\napplyTo:\n  - '**'\n---\n\n# Global rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "alwaysApply: true" in result
        assert "globs" not in result

    def test_preserves_description(self):
        content = "---\napplyTo: '**/*.ts'\ndescription: TypeScript guidelines\n---\n\n# TS Rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "description: TypeScript guidelines" in result
        # Ordinary leading-star globs use Cursor syntax, not YAML aliases.
        assert "globs: **/*.ts" in result

    def test_generates_description_from_heading(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# Python coding standards\n\nUse type hints."
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "description: Python coding standards" in result

    def test_generates_description_from_first_sentence(self):
        content = "---\napplyTo: '**'\n---\n\nAlways use descriptive names. Follow PEP8."
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "description: Always use descriptive names" in result

    @pytest.mark.parametrize(
        ("first_line", "description"),
        [
            ("# Rules for package.json files", "Rules for package.json files"),
            ("Target Python 3.12 or later. Use type hints.", "Target Python 3.12 or later"),
            ("Use v1.2 of the API.", "Use v1.2 of the API"),
        ],
    )
    def test_derived_description_keeps_dots_inside_the_first_sentence(
        self, first_line, description
    ):
        """A dot inside a word or number does not end the sentence."""
        content = f"---\napplyTo: '**/*.py'\n---\n\n{first_line}\n\nMore text."
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert f"description: {description}\n" in result

    @pytest.mark.parametrize(
        ("body", "description"),
        [
            ("<!-- markdownlint-disable MD041 -->\n# Testing conventions\n", "Testing conventions"),
            (
                "```sql\nSELECT * FROM t WHERE id = ?\n```\nAlways parameterize SQL queries.\n",
                "Always parameterize SQL queries",
            ),
            ("# 1. Python style\n\nUse type hints.\n", "1. Python style"),
        ],
        ids=["html-comment", "code-fence", "numbered-heading"],
    )
    def test_derived_description_skips_comments_fences_and_keeps_headings_whole(
        self, body, description
    ):
        """An HTML comment or code block is not the description; a heading is not cut."""
        content = f"---\napplyTo: '**/*.py'\n---\n\n{body}"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert result.splitlines()[1] == f"description: {description}"

    def test_no_frontmatter(self):
        content = "# Simple rules\n\nJust some guidelines."
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert result.startswith("---\n")
        assert "description: Simple rules" in result
        # No globs when no applyTo
        assert "globs" not in result

    def test_body_preserved(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# Python rules\n\nUse type hints."
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "# Python rules" in result
        assert "Use type hints." in result

    def test_empty_apply_to_omits_globs(self):
        content = "---\ndescription: General rules\n---\n\n# Rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs" not in result
        assert "description: General rules" in result

    def test_multiple_globs_join_into_single_comma_scalar(self):
        """Issue #3002: comma-separated applyTo must NOT become a YAML list."""
        content = "---\napplyTo: 'services/**/*.py,plugins/services/**/*.py'\n---\n\n# Body"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs: services/**/*.py, plugins/services/**/*.py" in result
        assert "  - " not in result

    def test_non_ascii_description_stays_literal_utf8(self):
        """Issue #3002: non-ASCII description text must not be \\uXXXX-escaped."""
        content = "---\napplyTo: '**/*.py'\ndescription: 'Python patterns \u2014 async \u2192 sync'\n---\n\n# Body"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "description: Python patterns \u2014 async \u2192 sync" in result
        assert "\\u" not in result

    def test_escaped_literal_comma_in_glob_survives_the_comma_join(self):
        """PR #3011 Copilot follow-up: joining parsed globs with ", " must not
        erase the ``\\,`` escape that protects a literal comma inside one
        glob -- otherwise it becomes indistinguishable from the separator
        between two globs.
        """
        content = "---\napplyTo: 'src/foo\\,bar/*.py,other/**'\n---\n\n# Body"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs: src/foo\\,bar/*.py, other/**" in result

    def test_lone_surrogate_description_does_not_crash_utf8_encode(self):
        """PR #3011 Copilot follow-up: a description whose YAML source
        escapes a lone UTF-16 surrogate (the project's hidden-unicode
        security-gate attack shape, e.g. ``\\uDB40\\uDC01``) decodes to a
        Python string containing that lone surrogate. The pure-ASCII
        source text passes the frontmatter parser's own printable-input
        check; the *decoded* value must still render to something
        UTF-8-encodable rather than crash the eventual file write.
        """
        content = '---\napplyTo: src/**\ndescription: "\\uDB40\\uDC01hidden"\n---\n\n# Body'
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        result.encode("utf-8")
        assert "\\udb40\\udc01hidden" in result

    def test_null_apply_to_omits_globs(self):
        content = "---\napplyTo:\ndescription:\n---\n\n# General rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "alwaysApply" not in result
        assert "globs" not in result
        assert "description: General rules" in result


class TestCursorRulesIntegration:
    """Test integrate_package_instructions_cursor()."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_skips_when_no_cursor_dir(self):
        """Returns empty result when .cursor/ doesn't exist."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert result.files_integrated == 0
        assert result.target_paths == []

    def test_deploys_when_cursor_dir_exists(self):
        """Deploys .mdc files when .cursor/ exists."""
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n\n# Python rules"
        )

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert result.files_integrated == 1
        target = self.project_root / ".cursor" / "rules" / "python.mdc"
        assert target.exists()
        content = target.read_text()
        assert "globs: **/*.py" in content
        assert "# Python rules" in content

    def test_creates_rules_subdirectory(self):
        """Creates .cursor/rules/ if it doesn't exist."""
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "test.instructions.md").write_text("# Test")

        pkg_info = _make_package_info(pkg)
        self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert (self.project_root / ".cursor" / "rules").is_dir()

    def test_filename_strips_instructions_md_adds_mdc(self):
        """Converts python.instructions.md → python.mdc."""
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "security.instructions.md").write_text("# Security")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert len(result.target_paths) == 1
        assert result.target_paths[0].name == "security.mdc"

    def test_multiple_files(self):
        """Integrates multiple instruction files as .mdc rules."""
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")
        (inst_dir / "testing.instructions.md").write_text("# Testing")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert result.files_integrated == 2
        rules_dir = self.project_root / ".cursor" / "rules"
        assert (rules_dir / "python.mdc").exists()
        assert (rules_dir / "testing.mdc").exists()

    def test_returns_empty_when_no_instruction_files(self):
        (self.project_root / ".cursor").mkdir()
        pkg = self.project_root / "package"
        pkg.mkdir()

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert result.files_integrated == 0
        assert result.target_paths == []

    def test_unmanaged_existing_rule_file_is_skipped(self):
        """A same-named rule APM never deployed is user-authored: skip, keep bytes."""
        (self.project_root / ".cursor").mkdir()
        rules_dir = self.project_root / ".cursor" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.mdc").write_text("# Stale rules")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM rules")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(
            pkg_info, self.project_root, managed_files=set()
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert result.target_paths == []
        assert (rules_dir / "python.mdc").read_text() == "# Stale rules"

    def test_rule_file_without_manifest_is_skipped(self):
        """managed_files=None manages nothing: an existing differing rule is kept."""
        (self.project_root / ".cursor").mkdir()
        rules_dir = self.project_root / ".cursor" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.mdc").write_text("# Stale rules")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM rules")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(
            pkg_info, self.project_root, managed_files=None
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert (rules_dir / "python.mdc").read_text() == "# Stale rules"

    def test_overwrites_managed_file(self, monkeypatch):
        """Overwrites file when it's in managed_files."""
        prove_overwrites(monkeypatch)
        (self.project_root / ".cursor").mkdir()
        rules_dir = self.project_root / ".cursor" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.mdc").write_text("# Old version")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Updated")

        pkg_info = _make_package_info(pkg)
        managed = {".cursor/rules/python.mdc"}
        result = self.integrator.integrate_package_instructions_cursor(
            pkg_info, self.project_root, managed_files=managed
        )

        assert result.files_integrated == 1

    def test_target_paths_are_absolute(self):
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        assert len(result.target_paths) == 1
        tp = result.target_paths[0]
        assert tp.is_absolute()
        assert tp.relative_to(self.project_root).as_posix() == ".cursor/rules/python.mdc"

    def test_frontmatter_conversion_in_deployed_file(self):
        """End-to-end: applyTo converts to globs in deployed .mdc."""
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "ts.instructions.md").write_text(
            "---\napplyTo: 'src/**/*.ts'\ndescription: TypeScript rules\n---\n\n# TypeScript\n\nUse strict mode."
        )

        pkg_info = _make_package_info(pkg)
        self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        deployed = (self.project_root / ".cursor" / "rules" / "ts.mdc").read_text()
        assert "globs: src/**/*.ts" in deployed
        assert "description: TypeScript rules" in deployed
        assert "applyTo" not in deployed
        assert "# TypeScript" in deployed
        assert "Use strict mode." in deployed

    def test_universal_apply_to_deploys_always_apply(self):
        """End-to-end: universal applyTo converts to Cursor alwaysApply."""
        (self.project_root / ".cursor").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "guardrails.instructions.md").write_text(
            "---\napplyTo: '**'\ndescription: Repository guardrails\n---\n\n# Guardrails"
        )

        pkg_info = _make_package_info(pkg)
        self.integrator.integrate_package_instructions_cursor(pkg_info, self.project_root)

        deployed = (self.project_root / ".cursor" / "rules" / "guardrails.mdc").read_text()
        assert "alwaysApply: true" in deployed
        assert "globs" not in deployed
        assert "description: Repository guardrails" in deployed
        assert "applyTo" not in deployed


class TestCursorRulesSyncIntegration:
    """Test sync_integration_cursor (manifest-based removal)."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_sync_removes_managed_mdc_files(self):
        rules_dir = self.project_root / ".cursor" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "python.mdc").write_text("# Python")
        (rules_dir / "testing.mdc").write_text("# Testing")

        managed = {
            ".cursor/rules/python.mdc",
            ".cursor/rules/testing.mdc",
        }
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["cursor"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 2
        assert not (rules_dir / "python.mdc").exists()
        assert not (rules_dir / "testing.mdc").exists()

    def test_sync_preserves_unmanaged_files(self):
        rules_dir = self.project_root / ".cursor" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "python.mdc").write_text("# APM")
        (rules_dir / "my-custom.mdc").write_text("# User-authored")

        managed = {".cursor/rules/python.mdc"}
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["cursor"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 1
        assert (rules_dir / "my-custom.mdc").exists()

    def test_sync_without_manifest_preserves_mdc(self):
        rules_dir = self.project_root / ".cursor" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "python.mdc").write_text("# Python")
        (rules_dir / "testing.mdc").write_text("# Testing")

        apm_package = Mock()
        result = self.integrator.sync_integration_cursor(
            apm_package, self.project_root, managed_files=None
        )

        assert result["files_removed"] == 0
        assert (rules_dir / "python.mdc").exists()
        assert (rules_dir / "testing.mdc").exists()

    def test_sync_handles_missing_rules_dir(self):
        apm_package = Mock()
        result = self.integrator.sync_integration_cursor(apm_package, self.project_root)

        assert result["files_removed"] == 0
        assert result["errors"] == 0


# ======================================================================
# Claude Code Rules (.md with paths: frontmatter)
# ======================================================================


class TestConvertToClaudeRules:
    """Test the _convert_to_claude_rules() frontmatter conversion helper."""

    def test_maps_apply_to_to_paths(self):
        content = "---\napplyTo: 'src/**/*.py'\n---\n\n# Python rules"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" in result
        assert '  - "src/**/*.py"' in result
        assert "applyTo" not in result

    def test_preserves_body(self):
        content = "---\napplyTo: '**/*.ts'\n---\n\n# TypeScript\n\nUse strict mode."
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "# TypeScript" in result
        assert "Use strict mode." in result

    def test_no_frontmatter_returns_body_only(self):
        content = "# Simple rules\n\nJust some guidelines."
        result = InstructionIntegrator._convert_to_claude_rules(content)
        # No paths key when no applyTo
        assert "paths:" not in result
        assert "---" not in result
        assert "# Simple rules" in result
        assert "Just some guidelines." in result

    def test_no_apply_to_omits_paths(self):
        content = "---\ndescription: General rules\n---\n\n# Rules"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" not in result
        # Frontmatter stripped, body returned
        assert "# Rules" in result

    def test_description_field_stripped_from_frontmatter(self):
        """Claude rules use paths: only; description is not a valid key."""
        content = "---\napplyTo: '**/*.py'\ndescription: Python guidelines\n---\n\n# Python"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" in result
        assert '  - "**/*.py"' in result
        # description should NOT appear in Claude frontmatter
        assert "description:" not in result

    def test_empty_apply_to_returns_body(self):
        content = "---\napplyTo: ''\n---\n\n# Rules"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" not in result
        assert "# Rules" in result

    def test_quoted_apply_to_double(self):
        content = '---\napplyTo: "src/api/**/*.ts"\n---\n\n# API rules'
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert '  - "src/api/**/*.ts"' in result


class TestClaudeRulesIntegration:
    """Test integrate_package_instructions_claude()."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_skips_when_no_claude_dir(self):
        """Returns empty result when .claude/ doesn't exist."""
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(_PY_SCOPED + "# Python")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert result.files_integrated == 0
        assert result.target_paths == []

    def test_deploys_when_claude_dir_exists(self):
        """Deploys .md files when .claude/ exists."""
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n\n# Python rules"
        )

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert result.files_integrated == 1
        target = self.project_root / ".claude" / "rules" / "python.md"
        assert target.exists()
        content = target.read_text()
        assert "paths:" in content
        assert '  - "**/*.py"' in content
        assert "# Python rules" in content

    def test_only_targets_that_keep_a_link_report_it(self) -> None:
        """Claude drops the description, Copilot keeps it (#7252)."""
        from apm_cli.utils.diagnostics import CATEGORY_WARNING, DiagnosticCollector

        package = self.project_root / "package"
        source = package / ".apm/instructions/rules.instructions.md"
        source.parent.mkdir(parents=True)
        source.write_text(
            "---\ndescription: '[ctx](missing.context.md)'\napplyTo: '**'\n---\n"
            "See [guide](../README.md).\n",
            encoding="ascii",
        )
        info = _make_package_info(package)
        diagnostics = DiagnosticCollector()
        for name in ("claude", "copilot"):
            target = KNOWN_TARGETS[name]
            (self.project_root / target.root_dir).mkdir(exist_ok=True)
            result = self.integrator.integrate_instructions_for_target(
                target, info, self.project_root, diagnostics=diagnostics
            )
            (deployed,) = result.target_paths
            kept = "missing.context.md" in deployed.read_text(encoding="ascii")
            assert kept == (name == "copilot")
            warnings = diagnostics.by_category().get(CATEGORY_WARNING, [])
            assert len(warnings) == int(kept)

    def test_creates_rules_subdirectory(self):
        """Creates .claude/rules/ if it doesn't exist."""
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "test.instructions.md").write_text(_PY_SCOPED + "# Test")

        pkg_info = _make_package_info(pkg)
        self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert (self.project_root / ".claude" / "rules").is_dir()

    def test_filename_strips_instructions_md_adds_md(self):
        """Converts python.instructions.md -> python.md."""
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "security.instructions.md").write_text(_PY_SCOPED + "# Security")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert len(result.target_paths) == 1
        assert result.target_paths[0].name == "security.md"

    def test_multiple_files(self):
        """Integrates multiple instruction files as .md rules."""
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(_PY_SCOPED + "# Python")
        (inst_dir / "testing.instructions.md").write_text(_PY_SCOPED + "# Testing")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert result.files_integrated == 2
        rules_dir = self.project_root / ".claude" / "rules"
        assert (rules_dir / "python.md").exists()
        assert (rules_dir / "testing.md").exists()

    def test_returns_empty_when_no_instruction_files(self):
        (self.project_root / ".claude").mkdir()
        pkg = self.project_root / "package"
        pkg.mkdir()

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert result.files_integrated == 0
        assert result.target_paths == []

    def test_unmanaged_existing_rule_file_is_skipped(self):
        """A same-named rule APM never deployed is user-authored: skip, keep bytes."""
        (self.project_root / ".claude").mkdir()
        rules_dir = self.project_root / ".claude" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.md").write_text("# Stale rules")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(_PY_SCOPED + "# APM rules")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(
            pkg_info, self.project_root, managed_files=set()
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert result.target_paths == []
        assert (rules_dir / "python.md").read_text() == "# Stale rules"

    def test_rule_file_without_manifest_is_skipped(self):
        """managed_files=None manages nothing: an existing differing rule is kept."""
        (self.project_root / ".claude").mkdir()
        rules_dir = self.project_root / ".claude" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.md").write_text("# Stale rules")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(_PY_SCOPED + "# APM rules")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(
            pkg_info, self.project_root, managed_files=None
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert (rules_dir / "python.md").read_text() == "# Stale rules"

    def test_overwrites_managed_file(self, monkeypatch):
        """Overwrites file when it's in managed_files."""
        prove_overwrites(monkeypatch)
        (self.project_root / ".claude").mkdir()
        rules_dir = self.project_root / ".claude" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.md").write_text("# Old version")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(_PY_SCOPED + "# Updated")

        pkg_info = _make_package_info(pkg)
        managed = {".claude/rules/python.md"}
        result = self.integrator.integrate_package_instructions_claude(
            pkg_info, self.project_root, managed_files=managed
        )

        assert result.files_integrated == 1

    def test_target_paths_are_absolute(self):
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(_PY_SCOPED + "# Python")

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        assert len(result.target_paths) == 1
        tp = result.target_paths[0]
        assert tp.is_absolute()
        assert tp.relative_to(self.project_root).as_posix() == ".claude/rules/python.md"

    def test_frontmatter_conversion_in_deployed_file(self):
        """End-to-end: applyTo converts to paths in deployed .md."""
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "ts.instructions.md").write_text(
            "---\napplyTo: 'src/**/*.ts'\ndescription: TypeScript rules\n---\n\n# TypeScript\n\nUse strict mode."
        )

        pkg_info = _make_package_info(pkg)
        self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        deployed = (self.project_root / ".claude" / "rules" / "ts.md").read_text()
        assert "paths:" in deployed
        assert '  - "src/**/*.ts"' in deployed
        assert "applyTo" not in deployed
        # description is NOT in Claude rules frontmatter
        assert "description:" not in deployed
        assert "# TypeScript" in deployed
        assert "Use strict mode." in deployed

    def test_unconditional_rule_stays_until_agents_md_carries_it(self):
        """With no compiled AGENTS.md, an instruction without applyTo stays a rule (#5343)."""
        (self.project_root / ".claude").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "general.instructions.md").write_text(
            "---\ndescription: General guidelines\n---\n\n# General\n\nAlways lint."
        )

        pkg_info = _make_package_info(pkg)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        rule = self.project_root / ".claude" / "rules" / "general.md"
        assert result.target_paths == [rule]
        assert rule.read_text(encoding="utf-8").startswith("# General")

    def test_unconditional_rule_has_no_frontmatter(self):
        """A blocked AGENTS.md route keeps unconditional rules without frontmatter."""
        (self.project_root / ".claude").mkdir()
        (self.project_root / "CLAUDE.md").write_text("# Team notes\n")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "general.instructions.md").write_text(
            "---\ndescription: General guidelines\n---\n\n# General\n\nAlways lint."
        )

        pkg_info = _make_package_info(pkg)
        self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)

        deployed = (self.project_root / ".claude" / "rules" / "general.md").read_text()
        assert "---" not in deployed
        assert "# General" in deployed
        assert "Always lint." in deployed

    def test_crlf_rule_file_rewritten_to_lf_not_adopted(self, monkeypatch):
        """A stale CRLF rule file is rewritten to LF, not adopted (apm#1889).

        read_text() collapses CRLF->LF, so a text-mode equality check would
        wrongly adopt a CRLF file left by a pre-fix Windows install and pin a
        platform-dependent hash in the lockfile. The adopt check compares the
        on-disk bytes against the LF output, so the file is re-written as LF.
        """
        prove_overwrites(monkeypatch)
        (self.project_root / ".claude").mkdir()
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n\n# Python rules\n"
        )
        pkg_info = _make_package_info(pkg)

        # First install writes the canonical LF output.
        self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)
        target = self.project_root / ".claude" / "rules" / "python.md"
        lf_bytes = target.read_bytes()
        assert b"\r\n" not in lf_bytes

        # Simulate a pre-fix Windows deploy: identical content, CRLF endings.
        target.write_bytes(lf_bytes.replace(b"\n", b"\r\n"))
        assert b"\r\n" in target.read_bytes()

        # Re-install of the managed rule must rewrite (not adopt) so bytes
        # converge back to LF.
        result = self.integrator.integrate_package_instructions_claude(
            pkg_info, self.project_root, managed_files={".claude/rules/python.md"}
        )
        assert result.files_integrated == 1
        assert result.files_adopted == 0
        assert target.read_bytes() == lf_bytes

    def test_lf_rule_file_adopted_unchanged(self):
        """An up-to-date LF rule file is adopted on re-install (no churn)."""
        (self.project_root / ".claude").mkdir()
        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n\n# Python rules\n"
        )
        pkg_info = _make_package_info(pkg)

        self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)
        result = self.integrator.integrate_package_instructions_claude(pkg_info, self.project_root)
        assert result.files_adopted == 1
        assert result.files_integrated == 0


class TestClaudeRulesSyncIntegration:
    """Test sync_integration_claude (manifest-based removal)."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_sync_removes_managed_md_files(self):
        rules_dir = self.project_root / ".claude" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "python.md").write_text("# Python")
        (rules_dir / "testing.md").write_text("# Testing")

        managed = {
            ".claude/rules/python.md",
            ".claude/rules/testing.md",
        }
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["claude"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 2
        assert not (rules_dir / "python.md").exists()
        assert not (rules_dir / "testing.md").exists()

    def test_sync_preserves_unmanaged_files(self):
        rules_dir = self.project_root / ".claude" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "python.md").write_text("# APM")
        (rules_dir / "my-custom.md").write_text("# User-authored")

        managed = {".claude/rules/python.md"}
        apm_package = Mock()
        result = self.integrator.sync_for_target(
            KNOWN_TARGETS["claude"],
            apm_package,
            self.project_root,
            managed_files=managed,
            evidence=receipted_evidence(self.project_root),
        )

        assert result["files_removed"] == 1
        assert (rules_dir / "my-custom.md").exists()

    def test_sync_legacy_fallback_preserves_user_files(self):
        """Legacy fallback (managed_files=None) does NOT glob-delete .md files
        under .claude/rules/ because that would destroy user-authored rules."""
        rules_dir = self.project_root / ".claude" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "python.md").write_text("# Python")
        (rules_dir / "testing.md").write_text("# Testing")

        apm_package = Mock()
        result = self.integrator.sync_integration_claude(
            apm_package, self.project_root, managed_files=None
        )

        assert result["files_removed"] == 0
        assert (rules_dir / "python.md").exists()
        assert (rules_dir / "testing.md").exists()

    def test_sync_handles_missing_rules_dir(self):
        apm_package = Mock()
        result = self.integrator.sync_integration_claude(apm_package, self.project_root)

        assert result["files_removed"] == 0
        assert result["errors"] == 0


# ==================================================================
# Windsurf Rules (.md with trigger/globs) tests
# ==================================================================


class TestConvertToWindsurfRules:
    """Test the Windsurf frontmatter conversion helper."""

    def test_maps_apply_to_to_trigger_glob(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# Python rules"
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert "trigger: glob" in result
        assert 'globs: "**/*.py"' in result
        assert "applyTo" not in result

    def test_no_apply_to_becomes_always_on(self):
        content = "---\ndescription: General rules\n---\n\n# Rules"
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert "trigger: always_on" in result
        assert "globs" not in result

    def test_no_frontmatter_becomes_always_on(self):
        content = "# Simple rules\n\nJust some guidelines."
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert result.startswith("---\n")
        assert "trigger: always_on" in result
        assert "# Simple rules" in result

    def test_body_preserved(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# Python rules\n\nUse type hints."
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert "# Python rules" in result
        assert "Use type hints." in result

    def test_quoted_apply_to_unquoted(self):
        content = "---\napplyTo: 'src/**/*.ts'\n---\n\n# TS"
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert 'globs: "src/**/*.ts"' in result

    def test_double_quoted_apply_to(self):
        content = '---\napplyTo: "src/**/*.ts"\n---\n\n# TS'
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert 'globs: "src/**/*.ts"' in result


# ==================================================================
# Comma-separated applyTo splitting tests (issue #1366)
# Covers Claude, Cursor, Windsurf converters and Copilot verbatim path.
# ==================================================================


class TestApplyToCommaSplitting:
    """Verify target converters preserve canonical applyTo semantics."""

    @pytest.mark.parametrize(
        ("converter", "scope_marker"),
        [
            ("_convert_to_claude_rules", '  - "src/**"'),
            ("_convert_to_cursor_rules", "globs: src/**"),
            ("_convert_to_windsurf_rules", 'globs: "src/**"'),
            ("_convert_to_kiro_steering", 'fileMatchPattern: "src/**"'),
            ("_convert_to_antigravity_rules", 'globs: "src/**"'),
        ],
    )
    def test_four_hyphen_frontmatter_uses_canonical_parser(self, converter, scope_marker):
        content = "----\napplyTo: src/**\n----\n# Scoped rule\n"

        result = getattr(InstructionIntegrator, converter)(content)

        assert scope_marker in result
        assert "----" not in result
        assert "# Scoped rule" in result

    def test_strip_frontmatter_supports_four_hyphen_fence(self):
        content = "----\napplyTo: src/**\n----\n# Scoped rule\n"

        assert InstructionIntegrator._strip_frontmatter(content) == "# Scoped rule\n"

    def test_cursor_quotes_multiline_description(self):
        content = '---\napplyTo: src/**\ndescription: "safe\\n---\\n"\n---\n# Scoped rule\n'

        result = InstructionIntegrator._convert_to_cursor_rules(content)
        post = loads_frontmatter(result)

        # "src/**" is plain-scalar-safe (no leading YAML indicator) and stays bare.
        assert post.metadata["globs"] == "src/**"
        assert "globs: src/**" in result
        assert post.metadata["description"] == "safe\n---"
        # A description containing a real newline can't be a bare or
        # single-quoted scalar without corruption (YAML line-folding), so
        # it must still fall back to a double-quoted scalar -- this is the
        # frontmatter-injection defence this test guards.
        assert 'description: "safe\\n---"' in result
        assert post.content == "# Scoped rule"

    # ---- Claude ----

    @pytest.mark.parametrize(
        ("converter", "target_key"),
        [
            ("_convert_to_claude_rules", "paths:"),
            ("_convert_to_windsurf_rules", "globs:"),
        ],
    )
    def test_yaml_list_emits_all_globs(self, converter, target_key):
        """YAML-list applyTo inputs keep every path-scoping rule."""
        content = "---\napplyTo:\n  - '**/*.py'\n  - '**/*.pyi'\n---\n\n# Rules"
        result = getattr(InstructionIntegrator, converter)(content)

        assert target_key in result
        assert '  - "**/*.py"' in result
        assert '  - "**/*.pyi"' in result

    def test_cursor_yaml_list_apply_to_joins_into_single_scalar(self):
        """Issue #3002: a YAML-list applyTo still becomes one comma-joined Cursor scalar."""
        content = "---\napplyTo:\n  - '**/*.py'\n  - '**/*.pyi'\n---\n\n# Rules"
        result = InstructionIntegrator._convert_to_cursor_rules(content)

        assert "globs: **/*.py, **/*.pyi" in result
        assert "  - " not in result

    def test_claude_comma_list_emits_yaml_list(self):
        content = "---\napplyTo: '**/src/**,**/api/**,**/services/**'\n---\n\n# Rules"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" in result
        assert '  - "**/src/**"' in result
        assert '  - "**/api/**"' in result
        assert '  - "**/services/**"' in result

    def test_claude_comma_whitespace_trimmed(self):
        content = "---\napplyTo: '**/*.py, **/*.pyi , src/**/*.ts'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert '  - "**/*.py"' in result
        assert '  - "**/*.pyi"' in result
        assert '  - "src/**/*.ts"' in result
        assert '  - " **/*.pyi"' not in result

    def test_claude_trailing_comma_dropped(self):
        content = "---\napplyTo: '**/*.py,'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" in result
        assert '  - "**/*.py"' in result
        assert result.count('  - "') == 1
        assert '  - ""' not in result

    def test_claude_leading_comma_dropped(self):
        content = "---\napplyTo: ',**/*.py'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert result.count('  - "') == 1
        assert '  - "**/*.py"' in result

    def test_claude_single_comma_treated_as_empty(self):
        content = "---\napplyTo: ','\n---\n\n# R"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" not in result
        assert "# R" in result

    def test_claude_whitespace_only_treated_as_empty(self):
        content = "---\napplyTo: '   '\n---\n\n# R"
        result = InstructionIntegrator._convert_to_claude_rules(content)
        assert "paths:" not in result
        assert "# R" in result

    # ---- Cursor ----
    # Issue #3002: Cursor's native `.mdc` format never uses a YAML list for
    # `globs` -- multiple globs are one comma-joined scalar, matching
    # Cursor's own documented format (cursor.com/docs/context/rules).

    def test_cursor_comma_list_joins_into_single_scalar(self):
        content = "---\napplyTo: '**/src/**,**/api/**,**/services/**'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs: **/src/**, **/api/**, **/services/**" in result
        assert "  - " not in result

    def test_cursor_single_glob_stays_scalar(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs: **/*.py" in result
        assert '  - "**/*.py"' not in result

    def test_cursor_comma_whitespace_trimmed(self):
        content = "---\napplyTo: 'a, b , c'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs: a, b, c" in result

    def test_cursor_single_comma_treated_as_empty(self):
        content = "---\napplyTo: ','\n---\n\n# R"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs" not in result

    def test_cursor_trailing_comma_normalises_to_single(self):
        content = "---\napplyTo: '**/*.py,'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_cursor_rules(content)
        assert "globs: **/*.py" in result

    # ---- Windsurf ----

    def test_windsurf_comma_list_emits_yaml_list(self):
        content = "---\napplyTo: '**/src/**,**/api/**,**/services/**'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert "trigger: glob" in result
        assert "globs:" in result
        assert '  - "**/src/**"' in result
        assert '  - "**/api/**"' in result
        assert '  - "**/services/**"' in result
        assert 'globs: "**/src/**,' not in result

    def test_windsurf_single_glob_stays_scalar(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert 'globs: "**/*.py"' in result

    def test_windsurf_comma_whitespace_trimmed(self):
        content = '---\napplyTo: "a, b , c"\n---\n\n# R'
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert '  - "a"' in result
        assert '  - "b"' in result
        assert '  - "c"' in result

    def test_windsurf_single_comma_falls_back_to_always_on(self):
        content = '---\napplyTo: ","\n---\n\n# R'
        result = InstructionIntegrator._convert_to_windsurf_rules(content)
        assert "trigger: always_on" in result
        assert "globs" not in result

    # ---- Copilot verbatim preservation ----

    def test_copilot_preserves_comma_list_verbatim(self):
        """Copilot must NEVER split applyTo - consuming tool handles it."""
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.instructions.md"
            dst = Path(td) / "dst.instructions.md"
            src.write_text(
                "---\napplyTo: '**/src/**,**/api/**,**/services/**'\n---\n\n# Multi rules\n"
            )
            integrator = InstructionIntegrator()
            integrator.copy_instruction(src, dst)
            written = dst.read_text()
            assert "applyTo: '**/src/**,**/api/**,**/services/**'" in written
            assert "paths:" not in written

    # ---- Antigravity ----
    # Antigravity's documented rule schema (issue #3472): ``globs`` is ONE
    # comma-separated string and every rule carries a valid ``trigger``.

    @staticmethod
    def _antigravity_frontmatter(result):
        post = loads_frontmatter(result)
        assert set(post.metadata) <= {"trigger", "globs"}
        assert post.metadata["trigger"] in {"glob", "always_on"}
        if post.metadata["trigger"] == "glob":
            assert isinstance(post.metadata["globs"], str)
        else:
            assert "globs" not in post.metadata
        return post.metadata

    def test_antigravity_comma_list_emits_one_comma_separated_string(self):
        content = "---\napplyTo: '**/src/**,**/api/**,**/services/**'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == (
            '---\ntrigger: glob\nglobs: "**/src/**, **/api/**, **/services/**"\n---\n\n# R'
        )
        assert self._antigravity_frontmatter(result) == {
            "trigger": "glob",
            "globs": "**/src/**, **/api/**, **/services/**",
        }

    def test_antigravity_single_glob_stays_quoted_string(self):
        content = "---\napplyTo: '**/*.py'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == '---\ntrigger: glob\nglobs: "**/*.py"\n---\n\n# R'
        assert self._antigravity_frontmatter(result)["globs"] == "**/*.py"

    @pytest.mark.parametrize(
        ("apply_to", "expected_globs"),
        [
            ("'*.py'", "*.py"),
            ("'*.py, *.md'", "*.py, *.md"),
            ("\n  - '*.py'\n  - '**/*.md'", "*.py, **/*.md"),
        ],
    )
    def test_antigravity_star_leading_patterns_are_valid_yaml(self, apply_to, expected_globs):
        content = f"---\napplyTo: {apply_to}\n---\n\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert f"globs: {json.dumps(expected_globs)}\n" in result
        assert self._antigravity_frontmatter(result)["globs"] == expected_globs

    def test_antigravity_comma_whitespace_trimmed(self):
        content = '---\napplyTo: "a, b , c"\n---\n\n# R'
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert self._antigravity_frontmatter(result) == {"trigger": "glob", "globs": "a, b, c"}

    def test_antigravity_brace_alternation_kept_in_one_pattern(self):
        content = "---\napplyTo: '**/*.py,src/**/*.{ts,tsx}'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert self._antigravity_frontmatter(result)["globs"] == "**/*.py, src/**/*.{ts,tsx}"

    def test_antigravity_single_comma_falls_back_to_always_on(self):
        content = '---\napplyTo: ","\n---\n\n# R'
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == "---\ntrigger: always_on\n---\n\n# R"
        assert self._antigravity_frontmatter(result) == {"trigger": "always_on"}

    @pytest.mark.parametrize(
        "content",
        [
            "---\ndescription: General principles\n---\n\n# R",
            "---\ndescription: General principles\napplyTo: ''\n---\n\n# R",
            "---\ndescription: General principles\napplyTo: []\n---\n\n# R",
            "# R",
        ],
    )
    def test_antigravity_unscoped_instruction_gets_always_on_trigger(self, content):
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == "---\ntrigger: always_on\n---\n\n# R"
        assert self._antigravity_frontmatter(result) == {"trigger": "always_on"}

    def test_antigravity_crlf_newlines_supported(self):
        content = "---\r\napplyTo: 'src/**/*.py'\r\n---\r\n\r\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == '---\ntrigger: glob\nglobs: "src/**/*.py"\n---\n\n# R'

    def test_antigravity_unconditional_crlf_newlines_supported(self):
        content = "---\r\ndescription: Test\r\n---\r\n\r\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == "---\ntrigger: always_on\n---\n\n# R"

    def test_antigravity_list_valued_apply_to(self):
        content = "---\napplyTo:\n  - 'src/**/*.py'\n  - 'tests/**/*.py'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        assert result == ('---\ntrigger: glob\nglobs: "src/**/*.py, tests/**/*.py"\n---\n\n# R')
        assert "  - " not in result

    def test_antigravity_scalar_and_list_apply_to_render_identically(self):
        scalar = "---\napplyTo: 'src/**/*.py, tests/**/*.py'\n---\n\n# R"
        listed = "---\napplyTo:\n  - 'src/**/*.py'\n  - 'tests/**/*.py'\n---\n\n# R"
        assert InstructionIntegrator._convert_to_antigravity_rules(
            scalar
        ) == InstructionIntegrator._convert_to_antigravity_rules(listed)

    def test_antigravity_list_valued_apply_to_with_literal_commas(self):
        content = "---\napplyTo:\n  - 'src/foo,bar/*.py'\n  - 'tests/**/*.py'\n---\n\n# R"
        result = InstructionIntegrator._convert_to_antigravity_rules(content)
        # Literal commas keep APM's documented ``\\,`` escape so the joined
        # string never gains an extra top-level separator.
        assert self._antigravity_frontmatter(result)["globs"] == (
            "src/foo\\,bar/*.py, tests/**/*.py"
        )

    def test_antigravity_malformed_yaml_fails_closed(self):
        content = "---\napplyTo: [\n---\n\n# Body"
        with pytest.raises(yaml.YAMLError):
            InstructionIntegrator._convert_to_antigravity_rules(content)


class TestWindsurfRulesIntegration:
    """Test end-to-end Windsurf rules deployment."""

    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project_root = Path(self.temp_dir)
        self.integrator = InstructionIntegrator()

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_deploys_when_windsurf_dir_exists(self):
        """Deploys .md rules when .windsurf/ exists."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text(
            "---\napplyTo: '**/*.py'\n---\n\n# Python rules"
        )

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]
        result = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root
        )

        assert result.files_integrated == 1
        target = self.project_root / ".windsurf" / "rules" / "python.md"
        assert target.exists()
        content = target.read_text()
        assert "trigger: glob" in content
        assert 'globs: "**/*.py"' in content
        assert "# Python rules" in content

    def test_filename_strips_instructions_md_suffix(self):
        """Converts python.instructions.md -> python.md."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "security.instructions.md").write_text("# Security")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]
        result = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root
        )

        assert len(result.target_paths) == 1
        assert result.target_paths[0].name == "security.md"

    def test_no_apply_to_gets_always_on_trigger(self):
        """Instructions without applyTo get trigger: always_on."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "general.instructions.md").write_text("# General guidelines")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]
        result = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root
        )

        assert result.files_integrated == 1
        content = (self.project_root / ".windsurf" / "rules" / "general.md").read_text()
        assert "trigger: always_on" in content

    def test_multiple_files(self):
        """Integrates multiple instruction files as .md rules."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")
        (inst_dir / "testing.instructions.md").write_text("# Testing")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]
        result = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root
        )

        assert result.files_integrated == 2
        rules_dir = self.project_root / ".windsurf" / "rules"
        assert (rules_dir / "python.md").exists()
        assert (rules_dir / "testing.md").exists()

    def test_unmanaged_existing_rule_file_is_skipped(self):
        """A same-named rule APM never deployed is user-authored: skip, keep bytes."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()
        rules_dir = self.project_root / ".windsurf" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.md").write_text("# Stale rules")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM rules")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]
        result = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root, managed_files=set()
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert result.target_paths == []
        assert (rules_dir / "python.md").read_text() == "# Stale rules"

    def test_rule_file_without_manifest_is_skipped(self):
        """managed_files=None manages nothing: an existing differing rule is kept."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()
        rules_dir = self.project_root / ".windsurf" / "rules"
        rules_dir.mkdir()
        (rules_dir / "python.md").write_text("# Stale rules")

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# APM rules")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]
        result = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root, managed_files=None
        )

        assert result.files_integrated == 0
        assert result.files_skipped == 1
        assert (rules_dir / "python.md").read_text() == "# Stale rules"

    def test_force_overwrites_unmanaged_rule_and_adopts_identical(self):
        """force=True overwrites an unmanaged rule; byte-identical rules stay adopted."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        (self.project_root / ".windsurf").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]

        # First deploy creates the file.
        first = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root
        )
        assert first.files_integrated == 1

        # Re-deploy without force adopts (byte-identical, no churn).
        adopt = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root
        )
        assert adopt.files_integrated == 0
        assert adopt.files_adopted == 1
        # Adopted files MUST still be recorded in target_paths so they stay
        # tracked in the lockfile manifest.  The #1662 regression was that
        # paths were NOT recorded, causing rules to fall out of managed_files.
        assert len(adopt.target_paths) == 1

        # Re-deploy WITH force still adopts byte-identical content (no churn).
        forced = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root, force=True
        )
        assert forced.files_integrated == 0
        assert forced.files_adopted == 1

        # An unmanaged differing rule is only overwritten under force.
        rule = self.project_root / ".windsurf" / "rules" / "python.md"
        rule.write_text("# User rules")
        kept = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root, managed_files=set()
        )
        assert kept.files_skipped == 1
        assert rule.read_text() == "# User rules"
        overwritten = self.integrator.integrate_instructions_for_target(
            windsurf, pkg_info, self.project_root, managed_files=set(), force=True
        )
        assert overwritten.files_integrated == 1
        assert "# Python" in rule.read_text()

    def test_verbose_breadcrumb_rewrite_vs_adopt(self):
        """adopt-vs-rewrite breadcrumbs are emitted only under verbose diagnostics.

        When diagnostics.verbose is True:
        - a rewrite emits a '[*] rewritten:' line
        - a subsequent adopt emits a '[=] adopted-unchanged:' line
        When diagnostics.verbose is False, neither line is emitted.
        """
        from unittest.mock import patch

        from apm_cli.integration.targets import KNOWN_TARGETS
        from apm_cli.utils.diagnostics import DiagnosticCollector

        (self.project_root / ".windsurf").mkdir()

        pkg = self.project_root / "package"
        inst_dir = pkg / ".apm" / "instructions"
        inst_dir.mkdir(parents=True)
        (inst_dir / "python.instructions.md").write_text("# Python")

        pkg_info = _make_package_info(pkg)
        windsurf = KNOWN_TARGETS["windsurf"]

        diag_verbose = DiagnosticCollector(verbose=True)
        captured: list[str] = []

        def _fake_echo(msg, **_kw):
            captured.append(msg)

        # First deploy (rewrite): verbose breadcrumb must appear.
        with patch("apm_cli.integration.instruction_integrator._rich_echo", side_effect=_fake_echo):
            result = self.integrator.integrate_instructions_for_target(
                windsurf, pkg_info, self.project_root, diagnostics=diag_verbose
            )
        assert result.files_integrated == 1
        assert any("[*] rewritten:" in m for m in captured), f"no rewrite breadcrumb in {captured}"

        # Second deploy (adopt, byte-identical): verbose breadcrumb must appear.
        captured.clear()
        with patch("apm_cli.integration.instruction_integrator._rich_echo", side_effect=_fake_echo):
            adopt = self.integrator.integrate_instructions_for_target(
                windsurf, pkg_info, self.project_root, diagnostics=diag_verbose
            )
        assert adopt.files_adopted == 1
        assert any("[=] adopted-unchanged:" in m for m in captured), (
            f"no adopt breadcrumb in {captured}"
        )

        # Non-verbose diagnostics: no breadcrumb lines at all.
        captured.clear()
        diag_quiet = DiagnosticCollector(verbose=False)
        with patch("apm_cli.integration.instruction_integrator._rich_echo", side_effect=_fake_echo):
            self.integrator.integrate_instructions_for_target(
                windsurf, pkg_info, self.project_root, diagnostics=diag_quiet
            )
        assert not captured, f"unexpected output under quiet diagnostics: {captured}"


def _style_package(root: Path, name: str, apply_to: str, body: str) -> Path:
    package = root / name
    sources = package / ".apm" / "instructions"
    sources.mkdir(parents=True)
    (sources / "style.instructions.md").write_text(
        f"---\napplyTo: '{apply_to}'\n---\n\n{body}\n", encoding="utf-8"
    )
    return package


def _collisions(diagnostics) -> list[str]:
    return [
        item.message
        for items in diagnostics.by_category().values()
        for item in items
        if "packages ship an instruction named 'style'" in item.message
    ]


@pytest.fixture
def claude_rules(tmp_path: Path, monkeypatch):
    """A Claude project, one integrator and one collector, as one install binds them."""
    from apm_cli.utils.diagnostics import DiagnosticCollector

    prove_overwrites(monkeypatch)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    integrator = InstructionIntegrator()
    diagnostics = DiagnosticCollector()

    def integrate(package_info) -> str:
        integrator.integrate_package_instructions_claude(
            package_info,
            project,
            managed_files={".claude/rules/style.md"},
            diagnostics=diagnostics,
        )
        return (project / ".claude" / "rules" / "style.md").read_text(encoding="utf-8")

    return integrate, diagnostics


def test_two_dependencies_sharing_a_display_name_still_collide(tmp_path: Path, claude_rules):
    """The first-declared copy is kept by identity, not by manifest name (#5343)."""
    integrate, diagnostics = claude_rules
    integrate(_make_package_info(_style_package(tmp_path, "a", "**/*.py", "Use tabs."), "kit"))
    rule = integrate(
        _make_package_info(_style_package(tmp_path, "b", "**/*.ts", "Use spaces."), "kit")
    )

    assert "Use tabs." in rule and "Use spaces." not in rule
    assert len(_collisions(diagnostics)) == 1


def test_two_skipped_dependencies_sharing_a_display_name_are_counted_apart(
    tmp_path: Path, claude_rules
):
    """#7075 review: the grouped line keys losers by package identity, never by display
    name, so two skipped packages both named 'kit' count as two."""
    integrate, diagnostics = claude_rules
    integrate(_make_package_info(_style_package(tmp_path, "a", "**/*.py", "Use tabs."), "lead"))
    for folder, body in (("b", "Use spaces."), ("c", "Use both.")):
        integrate(_make_package_info(_style_package(tmp_path, folder, "**/*.ts", body), "kit"))

    lines = _collisions(diagnostics)

    assert len(lines) == 1, lines
    assert "3 packages ship an instruction named 'style'" in lines[0], lines
    assert lines[0].endswith("skipped kit, kit."), lines


@pytest.mark.parametrize("local_first", [False, True], ids=["install-order", "replay-order"])
def test_the_project_s_own_instruction_overrides_a_dependency_rule(
    tmp_path: Path, claude_rules, local_first: bool
):
    """A local instruction wins in install and replay alike, with no collision warning (#5343)."""
    from apm_cli.install.project_package import build_project_local_package_info

    integrate, diagnostics = claude_rules
    dependency = _make_package_info(_style_package(tmp_path, "dep", "**/*.py", "Use tabs."))
    local = build_project_local_package_info(
        _style_package(tmp_path, "local", "**/*.ts", "Use spaces.")
    )
    order = [local, dependency] if local_first else [dependency, local]
    rules = [integrate(package_info) for package_info in order]

    assert "Use spaces." in rules[-1] and "Use tabs." not in rules[-1]
    assert _collisions(diagnostics) == []
