"""Manifest write and dry-run bootstrap helpers for install."""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apm_cli.constants import APM_YML_FILENAME
from apm_cli.core.command_logger import InstallLogger
from apm_cli.models.dependency.manifest_host import ManifestHostScope, manifest_host_scope_for


def _load_manifest_for_add(apm_yml_path: Path, logger=None) -> tuple[dict, ManifestHostScope]:
    """Read apm.yml round-trip and return it with its ``default_host`` scope.

    OpenAPM req-mf-019: the manifest's ``default_host:`` selects the host that
    shorthand entries resolve against and that canonical writes strip (#3843).
    Exits 1 with an error when the manifest is unreadable or the host invalid.
    """
    from apm_cli.models.manifest_io import load_manifest_roundtrip

    try:
        data = load_manifest_roundtrip(apm_yml_path) or {}
    except Exception as e:
        (logger or InstallLogger()).error(f"Failed to read {APM_YML_FILENAME}: {e}")
        sys.exit(1)
    try:
        return data, manifest_host_scope_for(data)
    except ValueError as e:
        (logger or InstallLogger()).error(str(e))
        sys.exit(1)


def _build_prospective_package(
    data: dict,
    dep_section: str,
    dependencies: list,
    *,
    manifest_path: Path,
    source_root: Path,
    create_config: bool,
):
    """Build the dry-run package as if *dependencies* were written to apm.yml.

    Local paths resolve against *source_root*, the caller's real project (or
    user) directory, even when the preview manifest lives in a temp file.
    """
    from apm_cli.models.apm_package import APMPackage

    data[dep_section]["apm"] = dependencies
    return APMPackage.from_mapping(
        data,
        package_path=source_root,
        source_path=source_root,
        manifest_path=manifest_path,
        create_config=create_config,
        warning_handler=None,  # The disk parse emits the manifest diagnostic.
    )


def _merge_packages_into_yml(
    validated_packages,
    apm_yml_entries,
    current_deps,
    data,
    dep_section,
    apm_yml_path,
    *,
    dev=False,
    logger=None,
):
    """Append *validated_packages* to the dependency list and write apm.yml."""
    dep_label = "devDependencies" if dev else "apm.yml"
    # Only a bundle route this command took records a superseded path, and it imported
    # its module: any other install neither loads nor asks it.
    route = sys.modules.get("apm_cli.install.bundle_route")
    if route is not None:
        route.drop_superseded_declarations(current_deps)
    for package in validated_packages:
        current_deps.append(apm_yml_entries.get(package, package))
        if logger:
            logger.verbose_detail(f"Added {package} to {dep_label}")

    data[dep_section]["apm"] = current_deps

    try:
        from apm_cli.install.manifest_journal import publish_journaled_manifest
        from apm_cli.utils.yaml_io import dump_yaml_roundtrip

        # An install journaling this apm.yml publishes it atomically (#5454).
        if not publish_journaled_manifest(apm_yml_path, data):
            dump_yaml_roundtrip(data, apm_yml_path)
        if logger:
            logger.success(
                f"Updated {APM_YML_FILENAME} with {len(validated_packages)} new package(s)"
            )
    except Exception as e:
        (logger or InstallLogger()).error(f"Failed to write {APM_YML_FILENAME}: {e}")
        sys.exit(1)


def _prepare_dry_run_manifest_path(
    manifest_path: Path,
    *,
    dry_run: bool,
    has_packages: bool,
) -> tuple[Path, tempfile.TemporaryDirectory | None]:
    """Redirect an absent manifest to temporary storage during previews."""
    if not (dry_run and has_packages and not manifest_path.exists()):
        return manifest_path, None

    temp_dir = tempfile.TemporaryDirectory(prefix="apm-dry-run-")
    return Path(temp_dir.name) / manifest_path.name, temp_dir


def _prepare_user_scope_for_install(
    *,
    dry_run: bool,
    logger: InstallLogger,
    ensure_user_dirs: Callable[[], None],
) -> None:
    """Prepare user-scope install paths unless the invocation is read-only."""
    from apm_cli.core.scope import get_apm_home

    scope_label = f"{get_apm_home()}/"
    if not dry_run:
        ensure_user_dirs()
        logger.progress(f"Installing to user scope ({scope_label})")
    else:
        logger.progress(f"Previewing user-scope install ({scope_label})")


def _report_bootstrap_manifest(
    *,
    logger: InstallLogger,
    manifest_display: str,
    manifest_targets: list[str],
    dry_run: bool,
) -> None:
    """Render bootstrap messages with dry-run-safe wording."""
    if dry_run:
        logger.progress(f"Dry run: Would create {manifest_display}")
    else:
        logger.success(f"Created {manifest_display}")
    if not manifest_targets:
        return
    target_list = ", ".join(manifest_targets)
    if dry_run:
        logger.progress(f"Dry run: Would set targets: {target_list} (in {manifest_display})")
        return
    logger.progress(f"Targets set: {target_list} (persisted to {manifest_display})")


def preflight_bootstrap_targets(
    packages: tuple[str, ...],
    target: str | list[str] | None,
    *,
    mcp_name: str | None,
    global_: bool,
) -> list[str] | None:
    """``targets:`` for the manifest ``apm install <pkg>`` will bootstrap, or None.

    Runs before ``--root`` is created, user-scope directories are prepared,
    config is written or the workspace lock is taken, so a refused
    ``--target`` leaves nothing behind (#3878). ``--mcp`` installs and local
    bundles never bootstrap this manifest and are left to their own paths.
    """
    from apm_cli.agent_plugins.errors import AgentPluginError
    from apm_cli.bundle.local_bundle import detect_local_bundle, looks_like_local_bundle
    from apm_cli.core.scope import InstallScope, get_manifest_path

    if not packages or mcp_name:
        return None
    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    manifest_path = get_manifest_path(scope)
    if manifest_path.exists():
        return None
    if len(packages) == 1 and (probe := Path(packages[0])).exists():
        if probe.is_file() and looks_like_local_bundle(probe):
            # An archive: never extracted here. The local-bundle path alone
            # extracts it, reports it and cleans its folder (clean_up_on_exit).
            return None
        try:
            if detect_local_bundle(probe) is not None:  # never an archive: nothing extracted
                return None
        except (AgentPluginError, OSError, ValueError):
            return None  # The local-bundle path reports it.
    manifest_display = str(manifest_path) if global_ else APM_YML_FILENAME
    return bootstrap_manifest_targets(target, manifest_display)


def bootstrap_install_manifest(
    *,
    derived_project_name: str,
    project_name: str,
    manifest_path: Path,
    manifest_display: str,
    manifest_targets: list[str] | None,
    target: str | list[str] | None,
    logger: InstallLogger,
    dry_run: bool,
    transaction: Any,
) -> None:
    """Create the apm.yml ``apm install <package>`` adds to, journaled first (#5454)."""
    from apm_cli.models.manifest_bootstrap import bootstrap_config, write_minimal_manifest

    if manifest_targets is None and target:
        # The early preflight saw the apm.yml a killed install created; replay removed it.
        manifest_targets = bootstrap_manifest_targets(target, manifest_display)
    if project_name != derived_project_name:
        logger.verbose_detail(
            f'Using default project name "{project_name}" because '
            f"derived name {derived_project_name!a} is invalid"
        )
    config = bootstrap_config(project_name) | (
        {"targets": manifest_targets} if manifest_targets else {}
    )
    write_minimal_manifest(config, target_path=manifest_path, publish=transaction.publish_manifest)
    _report_bootstrap_manifest(
        logger=logger,
        manifest_display=manifest_display,
        manifest_targets=manifest_targets,
        dry_run=dry_run,
    )


def bootstrap_manifest_targets(
    target: str | list[str] | None, manifest_display: str
) -> list[str] | None:
    """Spell the ``targets:`` a bootstrapped manifest records, or refuse (#3878)."""
    import click

    from apm_cli.models.manifest_targets import IdeTargetError, option_target_names

    try:
        return option_target_names(target)
    except IdeTargetError as exc:
        raise click.ClickException(
            f"Cannot create {manifest_display} for --target {exc.token}: {exc} Nothing was written."
        ) from None
