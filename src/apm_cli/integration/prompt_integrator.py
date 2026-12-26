"""Prompt integration functionality for APM packages."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from apm_cli.integration import write_seam
from apm_cli.integration.base_integrator import BaseIntegrator, IntegrationResult
from apm_cli.integration.write_seam import write_text_lf
from apm_cli.utils.console import _rich_warning
from apm_cli.utils.diagnostics import printable_ascii_text
from apm_cli.utils.path_security import PathTraversalError, ensure_path_within
from apm_cli.utils.paths import portable_relpath
from apm_cli.utils.sealed_probe import read_package_text
from apm_cli.utils.sealed_probe import reraise_integrity as _reraise_integrity
from apm_cli.utils.yaml_io import loads_frontmatter

if TYPE_CHECKING:
    import frontmatter

    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.integration.targets import TargetProfile
    from apm_cli.utils.diagnostics import DiagnosticCollector


def read_deployment_prompt(source: Path) -> tuple[str, frontmatter.Post | None]:
    """Keep body offsets for diagnostics. The writer handles malformed frontmatter."""
    text = ""
    try:
        text = read_package_text(source)
        return text, loads_frontmatter(text, preserve_body=True, from_path=True)
    except Exception as exc:
        _reraise_integrity(exc)
        return text, None


class PromptIntegrator(BaseIntegrator):
    """Handles integration of APM package prompts into target prompt directories."""

    _LF_NORMALIZED_DEPLOY = True

    @staticmethod
    def _prepare_kiro_prompt(
        source: Path,
        package_name: str,
        diagnostics: DiagnosticCollector | None,
    ) -> tuple[str, str] | None:
        """Return the original prompt and the body that Kiro deploys."""

        def warn(message: str) -> None:
            message = printable_ascii_text(message)
            if diagnostics is not None:
                diagnostics.warn(message=message, package=printable_ascii_text(package_name))
            else:
                _rich_warning(message)

        try:
            if source.is_symlink():
                raise ValueError("symlink source")
            original = read_package_text(source)
            post = loads_frontmatter(original, preserve_body=True)
        except (OSError, UnicodeError, ValueError, yaml.YAMLError) as exc:
            warn(f"Skipping Kiro prompt {source.name}: {exc}. Fix the source prompt and reinstall.")
            return None
        if _is_workflow_shape(post.metadata):
            return None

        dropped = sorted(str(key) for key in post.metadata if key not in {"name", "description"})
        if dropped:
            warn(
                f"Kiro prompt {source.name}: stripped frontmatter fields {', '.join(dropped)} "
                "(Kiro CLI does not interpret them). Configure tool/model behavior in Kiro; "
                "use native ${1}..${10}, $ARGUMENTS or ${@} in the prompt body for arguments."
            )
        if "${input:" in post.content:
            warn(
                f"Kiro prompt {source.name}: ${{input:name}} is not expanded by Kiro CLI. "
                "Replace it with native ${1}..${10}, $ARGUMENTS or ${@}."
            )
        return original, post.content

    def find_prompt_files(self, package_path: Path, source_plan=None) -> list[Path]:
        """Find all .prompt.md files in a package.

        Searches in:
        - Package root directory
        - .apm/prompts/ subdirectory

        Args:
            package_path: Path to the package directory

        Returns:
            List[Path]: List of absolute paths to .prompt.md files
        """
        return self.filter_authorized_files(
            self.find_files_by_glob(package_path, "*.prompt.md", subdirs=[".apm/prompts"]),
            source_plan,
        )

    def copy_prompt(self, source: Path, target: Path) -> int:
        """Copy prompt file verbatim with link resolution.

        Args:
            source: Source file path
            target: Target file path

        Returns:
            int: Number of links resolved
        """
        if source.is_symlink():
            raise ValueError(f"Refusing to read symlink source: {source}")
        content = read_package_text(source)
        content, links_resolved = self.resolve_links(content, source, target)
        write_text_lf(target, content)
        return links_resolved

    @staticmethod
    def _prompts_dir(target, mapping, project_root: Path) -> Path:
        return project_root / (mapping.deploy_root or target.root_dir) / mapping.subdir

    def verbatim_destinations(
        self, package_info, project_root: Path, target, source_plan=None
    ) -> dict[Path, Path] | None:
        """``{target_path: source}`` this integrator copies for *target*, or ``None`` if it renders.

        The same directory and ``get_target_filename`` the file-based prompt
        path uses; Kiro prompts and the Copilot App workflow surface are not
        byte copies, so they are ``None``.
        """
        mapping = target.primitives.get("prompts")
        if not mapping:
            return {}
        if target.name == "copilot-app" or mapping.format_id == "kiro_prompt":
            return None
        prompts_dir = self._prompts_dir(target, mapping, project_root)
        name = getattr(getattr(package_info, "package", None), "name", "")
        files = self.find_prompt_files(package_info.install_path, source_plan)
        return self.unique_destinations(
            (prompts_dir / self.get_target_filename(f, name), f) for f in files
        )

    def get_target_filename(self, source_file: Path, package_name: str) -> str:
        """Generate target filename (clean, no suffix).

        Args:
            source_file: Source file path
            package_name: Name of the package (not used in simple naming)

        Returns:
            str: Target filename (e.g., accessibility-audit.prompt.md)
        """
        # Use original filename  -- no -apm suffix
        return source_file.name

    # ------------------------------------------------------------------
    # Target-driven API (data-driven dispatch)
    # ------------------------------------------------------------------

    def integrate_prompts_for_target(
        self,
        target: TargetProfile,
        package_info,
        project_root: Path,
        *,
        force: bool = False,
        managed_files: set[str] | None = None,
        diagnostics=None,
        scope=None,
        source_plan=None,
        skill_pairing=None,
        skill_targets=None,
    ) -> IntegrationResult:
        """Integrate prompts for a single *target*."""
        mapping = target.primitives.get("prompts")
        if not mapping:
            return IntegrationResult(0, 0, 0, [])

        # GitHub Copilot desktop App: deploy to SQLite (or WS-IPC when
        # the App is running) instead of files. The branch fully owns
        # lifecycle for this target -- it does not share the file-based
        # collision / link-resolution machinery.
        if target.name == "copilot-app":
            # Delegate to the workflow integrator -- file-based and
            # SQLite-row deploy share NOTHING except the source
            # artefact. See copilot_app_workflow_integrator.py.
            from apm_cli.integration.copilot_app_workflow_integrator import (
                CopilotAppWorkflowIntegrator,
            )

            # Detect --global / user-scope by name; we accept either the
            # InstallScope enum or a string. Avoids a hard import cycle.
            user_scope = False
            if scope is not None:
                user_scope = getattr(scope, "name", str(scope)).upper() == "USER"
            return CopilotAppWorkflowIntegrator().integrate(
                target,
                package_info,
                project_root=project_root,
                user_scope=user_scope,
                force=force,
                diagnostics=diagnostics,
            )

        if not target.auto_create and not (project_root / target.root_dir).is_dir():
            return IntegrationResult(0, 0, 0, [])

        return self.integrate_package_prompts(
            package_info,
            project_root,
            force=force,
            managed_files=managed_files,
            diagnostics=diagnostics,
            target=target,
            source_plan=source_plan,
            skill_pairing=skill_pairing,
            skill_targets=skill_targets,
        )

    def sync_for_target(
        self,
        target: TargetProfile,
        apm_package,
        project_root: Path,
        managed_files: set[str] | None = None,
        evidence: DeploymentEvidence | None = None,
    ) -> dict[str, int]:
        """Remove APM-managed prompt files for a single *target*."""
        mapping = target.primitives.get("prompts")
        if not mapping:
            return {"files_removed": 0, "errors": 0}

        if target.name == "copilot-app":
            from apm_cli.integration.copilot_app_workflow_integrator import (
                CopilotAppWorkflowIntegrator,
            )

            return CopilotAppWorkflowIntegrator().sync(managed_files or set())

        effective_root = mapping.deploy_root or target.root_dir
        prefix = f"{effective_root}/{mapping.subdir}/"
        legacy_dir = project_root / effective_root / mapping.subdir
        return self.sync_remove_files(
            project_root,
            managed_files,
            prefix=prefix,
            legacy_glob_dir=legacy_dir,
            legacy_glob_pattern="*-apm.prompt.md",
            targets=[target],
            evidence=evidence,
        )

    # ------------------------------------------------------------------
    # copilot-app SQLite path -- MOVED to copilot_app_workflow_integrator.py.
    # The methods below are kept as thin shims for back-compat with any
    # external caller / test that imported them directly. They will be
    # removed in a future major.
    # ------------------------------------------------------------------

    def _integrate_prompts_for_copilot_app(
        self,
        target: TargetProfile,
        package_info,
        *,
        project_root: Path,
        user_scope: bool,
        force: bool,
        diagnostics,
    ) -> IntegrationResult:
        """Back-compat shim -- forwards to CopilotAppWorkflowIntegrator.integrate.

        The real implementation moved to
        apm_cli.integration.copilot_app_workflow_integrator. Kept here so
        external callers / tests that still reference the method-on-PromptIntegrator
        attribute continue to work. New code should construct
        CopilotAppWorkflowIntegrator directly.
        """
        from apm_cli.integration.copilot_app_workflow_integrator import (
            CopilotAppWorkflowIntegrator,
        )

        return CopilotAppWorkflowIntegrator().integrate(
            target,
            package_info,
            project_root=project_root,
            user_scope=user_scope,
            force=force,
            diagnostics=diagnostics,
        )

    def _sync_copilot_app(self, managed_files: set[str]) -> dict[str, int]:
        """Back-compat shim -- forwards to CopilotAppWorkflowIntegrator.sync."""
        from apm_cli.integration.copilot_app_workflow_integrator import (
            CopilotAppWorkflowIntegrator,
        )

        return CopilotAppWorkflowIntegrator().sync(managed_files)

    # ------------------------------------------------------------------
    # Legacy per-target API (DEPRECATED)
    #
    # These methods hardcode a specific target and bypass scope
    # resolution.  Use the target-driven API (*_for_target) with
    # profiles from resolve_targets() instead.
    #
    # Kept for backward compatibility with external consumers.
    # Do NOT add new per-target methods here.
    # ------------------------------------------------------------------

    # DEPRECATED: use integrate_prompts_for_target(...) instead.
    def integrate_package_prompts(
        self,
        package_info,
        project_root: Path,
        force: bool = False,
        managed_files: set = None,  # noqa: RUF013
        diagnostics=None,
        logger=None,
        target: TargetProfile | None = None,
        source_plan=None,
        skill_pairing=None,
        skill_targets=None,
    ) -> IntegrationResult:
        """Integrate all prompts from a package into the target prompts directory.

        Deploys with clean filenames. Skips files that exist locally and
        are not tracked in any package's deployed_files (user-authored),
        unless force=True.

        Args:
            package_info: PackageInfo object with package metadata
            project_root: Root directory of the project
            force: If True, overwrite user-authored files on collision
            managed_files: Set of relative paths known to be APM-managed
            target: Target profile that determines the prompt deploy directory.

        Returns:
            IntegrationResult: Results of the integration operation
        """
        if target is None:
            from apm_cli.integration.targets import KNOWN_TARGETS

            target = KNOWN_TARGETS["copilot"]
        mapping = target.primitives.get("prompts")
        if mapping is None:
            return IntegrationResult(0, 0, 0, [])

        # Find all prompt files in the package
        prompt_files = self.find_prompt_files(package_info.install_path, source_plan)

        if not prompt_files:
            return IntegrationResult(
                files_integrated=0,
                files_updated=0,
                files_skipped=0,
                target_paths=[],
            )
        # Only a primitive with files to deploy renders links (#5838).
        self.init_target_link_resolver(
            package_info, project_root, target, source_plan, skill_pairing, skill_targets
        )

        effective_root = mapping.deploy_root or target.root_dir
        prompts_dir = self._prompts_dir(target, mapping, project_root)
        is_kiro_prompt = mapping.format_id == "kiro_prompt"

        # Process each prompt file
        files_integrated = 0
        files_skipped = 0
        files_adopted = 0
        target_paths = []
        total_links_resolved = 0

        for source_file in prompt_files:
            # Skip workflow-shape prompts at file-based targets: an
            # author who added execution metadata (interval, mode, ...)
            # meant the Copilot App workflows table, NOT a slash command
            # in a file-based prompt directory.  Without this guard, the same source
            # file ships to both surfaces and the App-only metadata
            # leaks into a slash-command users would not expect.
            rendered = None
            if is_kiro_prompt:
                prepared = self._prepare_kiro_prompt(
                    source_file, package_info.package.name, diagnostics
                )
                if prepared is None:
                    files_skipped += 1
                    continue
                original, rendered = prepared
            else:
                _, post = read_deployment_prompt(source_file)
                if post is not None and _is_workflow_shape(post.metadata):
                    files_skipped += 1
                    continue

            target_filename = self.get_target_filename(source_file, package_info.package.name)
            if is_kiro_prompt:
                target_filename = source_file.name.removesuffix(".prompt.md") + mapping.extension
            target_path = prompts_dir / target_filename
            if is_kiro_prompt and (
                target_path.is_symlink()
                or not self.validate_deploy_path(
                    (Path(effective_root) / mapping.subdir / target_filename).as_posix(),
                    project_root,
                    targets=[target],
                )
            ):
                message = printable_ascii_text(
                    f"Rejected Kiro prompt target path: {target_path}. "
                    "Remove symlinks from the destination file or its parent directories "
                    "and reinstall."
                )
                if diagnostics is not None:
                    diagnostics.warn(
                        message=message, package=printable_ascii_text(package_info.package.name)
                    )
                else:
                    _rich_warning(message)
                files_skipped += 1
                continue
            # Defense-in-depth: target_filename is derived from source
            # file name; assert containment under prompts_dir to mirror
            # the guard already present in command/instruction
            # integrators.
            try:
                ensure_path_within(target_path, prompts_dir)
            except PathTraversalError as exc:
                if diagnostics is not None:
                    diagnostics.warn(
                        message=f"Rejected prompt target path: {exc}",
                        package=package_info.package.name,
                    )
                files_skipped += 1
                continue
            rel_path = portable_relpath(target_path, project_root)

            if rendered is not None:
                body = rendered
                rendered, links_resolved = self.resolve_links(body, source_file, target_path)
                self._map_source_links(source_file, target_path, original, body)
            skip, adopted = self._check_adopt_or_skip(
                target_path,
                source_file,
                rel_path,
                managed_files,
                force,
                diagnostics,
                target_paths,
                expected_content=rendered,
            )
            if skip:
                files_adopted += int(adopted)
                files_skipped += int(not adopted)
                continue

            write_seam.mkdir(prompts_dir, parents=True, exist_ok=True)
            if rendered is not None:
                write_text_lf(target_path, rendered)
            else:
                links_resolved = self.copy_prompt(source_file, target_path)
            self.note_rendered_write(target_path)
            self._report_missing_contexts(target_path, diagnostics)
            total_links_resolved += links_resolved
            files_integrated += 1
            target_paths.append(target_path)

        return IntegrationResult(
            files_integrated=files_integrated,
            files_updated=0,
            files_skipped=files_skipped,
            target_paths=target_paths,
            links_resolved=total_links_resolved,
            files_adopted=files_adopted,
        )

    # DEPRECATED: use sync_for_target(...) instead.
    def sync_integration(
        self,
        apm_package,
        project_root: Path,
        managed_files: set = None,  # noqa: RUF013
    ) -> dict[str, int]:
        """Remove APM-managed prompt files.

        Only removes files listed in *managed_files* (from apm.lock
        deployed_files).  Falls back to legacy ``*-apm.prompt.md`` glob
        when *managed_files* is ``None`` (old lockfile).
        """
        prompts_dir = project_root / ".github" / "prompts"
        return self.sync_remove_files(
            project_root,
            managed_files,
            prefix=".github/prompts/",
            legacy_glob_dir=prompts_dir,
            legacy_glob_pattern="*-apm.prompt.md",
            evidence=None,
        )


# ---------------------------------------------------------------------------
# Schedule frontmatter helpers -- MOVED to copilot_app_workflow_integrator.
#
# Re-exported here for back-compat with tests / external consumers that still
# import them from this module. New code should import from
# apm_cli.integration.copilot_app_workflow_integrator directly.
# ---------------------------------------------------------------------------

from apm_cli.integration.copilot_app_workflow_integrator import (  # noqa: E402
    Schedule,
    _derive_package_owner,
    _is_workflow_shape,
    _parse_schedule,
    _parse_workflow_frontmatter,
)

__all__ = [
    "PromptIntegrator",
    "Schedule",
    "_derive_package_owner",
    "_is_workflow_shape",
    "_parse_schedule",
    "_parse_workflow_frontmatter",
]
