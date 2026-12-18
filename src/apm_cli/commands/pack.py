"""Click commands for ``apm pack`` and ``apm unpack``."""

import json as json_mod
import shlex
import sys
from pathlib import Path

import click

from apm_cli.core.remediation import (
    AGENT_PLUGIN_BUNDLE_CONSUMER,
    BUNDLE_TARGET_MISMATCH,
    CLAUDE_PLUGIN_BUNDLE_SHARE,
    DEPLOYMENT_RECORDS_STALE,
)
from apm_cli.core.scope import manifest_file

from ..bundle.formats import BundleFormat, cli_format_choices, resolve_bundle_format
from ..bundle.unpacker import unpack_bundle
from ..core.build_orchestrator import (
    BuildError,
    BuildOptions,
    BuildOrchestrator,
    LockCommitCheckError,
    MetadataEnrichmentError,
    OutputKind,
)
from ..core.command_logger import CommandLogger
from ..core.deprecations import deprecation_message
from ..core.plugin_manifest import plugin_manifest_notes_once
from ..core.target_detection import TargetParamType
from ..deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from ..install.locking import serialized_lifecycle_unless
from ..utils.json_output import with_schema_version

MARKETPLACE_DOCS_URL = (
    "https://microsoft.github.io/apm/consumer/installing-from-marketplaces/#install-patterns"
)

_PACK_HELP = """\
Pack distributable artifacts from your APM project.

Reads apm.yml to decide what to produce:

\b
  dependencies: block  ->  bundle (directory or archive; see --archive and --archive-format)
  marketplace: block   ->  selected marketplace artifacts
  targets:             ->  ecosystem-specific plugin.json (claude/copilot/codex)
  both blocks present  ->  bundle plus selected marketplace artifacts

The lockfile (apm.lock.yaml) pins bundle contents. An enriched copy
is embedded in each bundle.

Examples:

\b
  # Bundle only (most common -- just dependencies: in apm.yml):
  apm pack                              # Legacy Claude plugin bundle (current default)
  apm pack --format agent-plugin        # Portable Agent Plugins v1 bundle
  apm pack --format apm -o ./dist       # Legacy APM bundle layout

\b
  # Marketplace only (marketplace: in apm.yml, no dependencies:):
  apm pack
  apm pack --offline --dry-run

\b
  # Both (apm.yml has dependencies: AND marketplace: blocks):
  apm pack
  apm pack --archive --offline

\b
  # Marketplace output paths are normally configured in apm.yml:
  # marketplace.claude.output / marketplace.codex.output

Exit codes:

\b
  0  Success
  1  Build or runtime error (including apm.yml parse or schema errors)
  2  Usage error (invalid flags or arguments)
  3  Version alignment check failed (--check-versions)
  4  Marketplace working-tree drift detected (--check-clean)
  5  Strict marketplace metadata check failed (--strict-metadata)
  6  Strict lockfile commit check failed (--strict-lock)
"""


def _echo_pack_json(envelope: dict, indent: "int | None" = None) -> None:
    """Print the one ``apm pack --json`` document on stdout."""
    click.echo(json_mod.dumps(with_schema_version(envelope), indent=indent))


def _emit_json_error_or_raise(
    ctx, json_output: bool, code: str, message: str, warnings: "list[str] | None" = None
):
    """Emit a JSON error envelope to stdout or raise ClickException."""
    if json_output:
        from ..marketplace.builder import BuildReport

        _echo_pack_json(
            BuildReport.failure_to_json_dict(
                errors=[{"code": code, "message": message}], warnings=warnings
            )
        )
        ctx.exit(1)
    else:
        raise click.ClickException(message)


def _parse_path_overrides(
    marketplace_path_overrides: "tuple[str, ...]",
    ctx,
    json_output: bool,
) -> "dict[str, str] | None":
    """Parse --marketplace-path KEY=VALUE pairs.

    Returns a dict mapping format name -> path, or ``None`` on the first
    validation error (after emitting the error via *ctx*).
    """
    from ..marketplace.output_profiles import known_output_names
    from ..utils.path_security import validate_path_segments

    path_overrides: dict[str, str] = {}
    for override in marketplace_path_overrides:
        if "=" not in override:
            msg = f"--marketplace-path must be FORMAT=PATH, got: {override!r}"
            _emit_json_error_or_raise(ctx, json_output, "cli_error", msg)
            return None
        fmt_name, path_val = override.split("=", 1)
        fmt_name = fmt_name.strip()
        path_val = path_val.strip()
        if fmt_name not in known_output_names():
            msg = (
                f"Unknown marketplace format '{fmt_name}' in --marketplace-path. "
                f"Known formats: {', '.join(sorted(known_output_names()))}"
            )
            _emit_json_error_or_raise(ctx, json_output, "unknown_format", msg)
            return None
        # Security: validate path to prevent traversal attacks
        try:
            validate_path_segments(path_val, context="--marketplace-path", allow_current_dir=True)
        except Exception as exc:
            _emit_json_error_or_raise(ctx, json_output, "path_error", str(exc))
            return None
        path_overrides[fmt_name] = path_val
    return path_overrides


def _parse_marketplace_filter(
    marketplace_filter: "str | None",
    ctx,
    json_output: bool,
) -> "tuple[str, ...] | None":
    """Parse the --marketplace filter value.

    Returns:
      - ``None``           -- build all configured outputs
      - empty ``tuple``    -- skip marketplace entirely (``--marketplace none``)
      - non-empty tuple    -- build only the named formats
      - ``None`` on validation error (after emitting the error via *ctx*)
    """
    from ..marketplace.output_profiles import known_output_names

    if marketplace_filter is None:
        return None
    if marketplace_filter.strip().lower() == "none":
        return ()
    if marketplace_filter.strip().lower() == "all":
        return None  # all configured
    requested = [f.strip() for f in marketplace_filter.split(",") if f.strip()]
    known = known_output_names()
    for r in requested:
        if r not in known:
            msg = (
                f"Unknown marketplace format '{r}' in --marketplace. "
                f"Known formats: {', '.join(sorted(known))}"
            )
            _emit_json_error_or_raise(ctx, json_output, "unknown_format", msg)
            return None
    return tuple(requested)


@click.command(name="pack", help=_PACK_HELP)
@click.option(
    "--claude-plugin",
    "select_claude_plugin",
    is_flag=True,
    default=False,
    help="Select the legacy Claude plugin bundle output (current no-flag default).",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(cli_format_choices(), case_sensitive=False),
    default=None,
    help=(
        "Bundle format selector. 'agent-plugin' emits portable Agent Plugins v1; "
        "'plugin' is the compatibility alias for the legacy Claude plugin bundle; "
        "'claude' / 'claude-plugin' also emit that bundle; and 'apm' emits the "
        "legacy APM bundle layout. The current no-flag default is 'claude-plugin'."
    ),
)
@click.option(
    "--target",
    "-t",
    type=TargetParamType(),
    default=None,
    help="[Deprecated] Target platform filter. Bundles are now target-agnostic; the consumer's project decides where files land at install time. Value is recorded in pack.target as informational metadata only and is ignored by 'apm install'. The flag will be removed in a future release.",
)
@click.option(
    "--archive",
    is_flag=True,
    default=False,
    help=(
        "Produce a .zip archive instead of a directory (previous default: .tar.gz; "
        "use --archive-format tar.gz for legacy CI pipelines)."
    ),
)
@click.option(
    "--archive-format",
    "archive_format",
    type=click.Choice(["zip", "tar.gz"]),
    default="zip",
    show_default=True,
    help=(
        "Archive format when --archive is set. "
        "'zip' (default) is Claude Code and plugin-host compatible and matches apm publish output. "
        "'tar.gz' is typically smaller for text-heavy bundles and preserves the previous "
        "default for CI pipelines that rely on it."
    ),
)
@click.option(
    "-o",
    "--output",
    type=click.Path(),
    default="./build",
    help="Bundle output directory (default: ./build).",
)
@click.option(
    "--dry-run", is_flag=True, default=False, help="Show what would be packed without writing"
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Allow overwriting on collision: last-writer-wins in plugin bundles; "
    "overwrites any existing plugin.json at the generated manifest path.",
)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed packing information.")
@click.option(
    "--offline",
    is_flag=True,
    default=False,
    help="Marketplace: use cached refs, skip network.",
)
@click.option(
    "--include-prerelease",
    is_flag=True,
    default=False,
    help="Marketplace: include pre-release version tags.",
)
@click.option(
    "--check-versions",
    is_flag=True,
    default=False,
    help=(
        "Release gate: verify per-package versions agree with the configured "
        "marketplace.versioning.strategy (lockstep | tag_pattern | per_package). "
        "Exits 3 on misalignment. Composes with --check-clean and --dry-run."
    ),
)
@click.option(
    "--check-clean",
    is_flag=True,
    default=False,
    help=(
        "Release gate: regenerate every configured marketplace output to a "
        "temp representation and diff against the effective on-disk path, "
        "including --marketplace-path overrides. This check is always read-only. "
        "Exits 4 for drift or uncertifiable remote metadata."
    ),
)
@click.option(
    "--strict-metadata",
    is_flag=True,
    default=False,
    help=(
        "Marketplace: fail before writing when remote description/version metadata "
        "cannot be fetched. Exits 5; --check-clean always rejects uncertifiable "
        "metadata with exit 4."
    ),
)
@click.option(
    "--strict-lock",
    is_flag=True,
    default=False,
    help=(
        "Marketplace: fail before writing when a remote Git catalog commit differs "
        "from apm.lock.yaml or has no single lock row to compare. Local and "
        "archive-only entries never fail. Exits 6."
    ),
)
@click.option(
    "-m",
    "--marketplace",
    "marketplace_filter",
    type=str,
    default=None,
    help=(
        "Comma-separated marketplace outputs to build (e.g. 'claude,codex'). "
        "Use 'all' for every configured output, 'none' to skip marketplace. "
        "Default: build all configured outputs."
    ),
)
@click.option(
    "--marketplace-path",
    "marketplace_path_overrides",
    type=str,
    multiple=True,
    help=(
        "Override output path for a format: FORMAT=PATH (repeatable). "
        "Example: --marketplace-path claude=dist/marketplace.json"
    ),
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit machine-readable JSON to stdout; logs go to stderr.",
)
@click.option(
    "--legacy-skill-paths",
    "legacy_skill_paths",
    is_flag=True,
    default=False,
    help=(
        "Deploy skill files to per-client paths (e.g. .cursor/skills/) instead of "
        "the shared .agents/skills/ directory. Compatibility flag for projects that "
        "need per-client skill layouts."
    ),
)
@click.pass_context
def pack_cmd(  # noqa: C901, PLR0912, PLR0913 -- Click handler, one param per CLI option
    ctx,
    select_claude_plugin,
    fmt,
    target,
    archive,
    archive_format,
    output,
    dry_run,
    force,
    verbose,
    offline,
    include_prerelease,
    marketplace_filter,
    marketplace_path_overrides,
    json_output,
    legacy_skill_paths,
    check_versions,
    check_clean,
    strict_metadata,
    strict_lock,
):
    """Pack APM artifacts: bundle and/or marketplace.json."""
    effective_dry_run = dry_run or check_clean
    implicit_check_clean_dry_run = check_clean and not dry_run
    logger = CommandLogger("pack", verbose=verbose, dry_run=effective_dry_run)

    try:
        bundle_format = resolve_bundle_format(
            fmt,
            claude_plugin=select_claude_plugin,
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc

    # Error when --archive-format is explicitly set but --archive is not.
    if (
        not archive
        and ctx.get_parameter_source("archive_format") is click.core.ParameterSource.COMMANDLINE
    ):
        raise click.UsageError(
            f"--archive-format has no effect without --archive;"
            f" add --archive to produce a .{archive_format} archive."
        )

    # -- Parse --marketplace-path overrides --
    path_overrides_result = _parse_path_overrides(marketplace_path_overrides, ctx, json_output)
    if path_overrides_result is None:
        return
    path_overrides = path_overrides_result

    # -- Parse --marketplace filter --
    marketplace_formats = _parse_marketplace_filter(marketplace_filter, ctx, json_output)
    # _parse_marketplace_filter raises/exits on error via _emit_json_error_or_raise
    project_root = Path(".").resolve()
    from ..deps.lockfile_generator import (
        LockfileGeneratorError,
        check_current_cli,
        refusal_exit,
    )

    try:
        check_current_cli(project_root, command="apm pack")
    except LockfileGeneratorError as exc:
        if not json_output:
            raise refusal_exit(exc) from exc
        _emit_json_error_or_raise(ctx, json_output, "lockfile_generator", str(exc))
    # Authoring-path nudge (#1777): warn when the author's own package declares
    # no license. Under --json it goes to the report's warnings (#4203). Never blocks pack.
    from ..export.authoring import warn_if_license_undeclared

    authoring_warnings: list[str] = []
    warn_if_license_undeclared(
        manifest_file(project_root),
        authoring_warnings.append if json_output else logger.warning,
    )
    # Issue #1207 D1: when --target is not given, detect the project's
    # actual target so the embedded ``pack.target`` reflects what was
    # tested rather than a hardcoded "copilot".  ``pack.target`` is now
    # informational metadata only -- consumer-side install resolves the
    # deploy target from the consumer project's context, not from the
    # bundle.
    if target is None:
        from ..core.target_detection import detect_target

        try:
            detected, _reason = detect_target(project_root)
            # "minimal" means no target folder was found: record no target.
            effective_target = detected if detected and detected != "minimal" else None
        except Exception:
            effective_target = None
    else:
        logger.warning(deprecation_message("pack-target"))
        effective_target = target
    options = BuildOptions(
        project_root=project_root,
        apm_yml_path=manifest_file(project_root),
        bundle_format=bundle_format,
        bundle_target=effective_target,
        bundle_archive=archive,
        bundle_archive_format=archive_format,
        bundle_output=Path(output),
        bundle_force=force,
        marketplace_offline=offline,
        marketplace_include_prerelease=include_prerelease,
        marketplace_strict_metadata=strict_metadata,
        marketplace_strict_lock=strict_lock,
        marketplace_formats=marketplace_formats,
        marketplace_path_overrides=path_overrides if path_overrides else None,
        dry_run=effective_dry_run,
        verbose=verbose,
    )

    try:
        with plugin_manifest_notes_once():
            result = BuildOrchestrator().run(options, logger=logger)
    except MetadataEnrichmentError as exc:
        if json_output:
            from ..marketplace.builder import BuildReport

            _echo_pack_json(
                BuildReport.failure_to_json_dict(
                    errors=[{"code": "metadata_incomplete", "message": str(exc)}],
                    warnings=[*authoring_warnings, *exc.metadata_enrichment.warnings],
                    dry_run=effective_dry_run,
                    metadata_enrichment=exc.metadata_enrichment,
                )
            )
        else:
            logger.error(str(exc))
        ctx.exit(5)
    except LockCommitCheckError as exc:
        _emit_lock_check_failure(logger, exc.lock_check, json_output, authoring_warnings)
        ctx.exit(6)
    except BuildError as exc:
        _emit_json_error_or_raise(
            ctx, json_output, "build_error", str(exc), warnings=authoring_warnings
        )
        return

    # -- Release gates (--check-versions / --check-clean) --
    version_alignment_payload: dict | None = None
    drift_payload: dict | None = None
    drift_metadata_enrichment = None
    gate_errors: list[dict] = []
    version_gate_failed = False
    drift_gate_failed = False
    prepared_marketplace = next(
        (
            sub.prepared
            for sub in result.producer_results
            if sub.kind is OutputKind.MARKETPLACE and sub.prepared is not None
        ),
        None,
    )

    if check_versions or check_clean:
        from ..marketplace.builder import BuildOptions as MktBuildOptions
        from ..marketplace.builder import MarketplaceBuilder
        from ..marketplace.drift_check import check_marketplace_drift, render_diff_lines
        from ..marketplace.migration import (
            ConfigSource,
            detect_config_source,
        )
        from ..marketplace.version_check import check_version_alignment
        from ..marketplace.yml_schema import MarketplaceYmlError

        # Try to load the marketplace config; if absent, skip both gates with [i].
        gate_config = None
        try:
            source = detect_config_source(project_root)
            if source != ConfigSource.NONE:
                from ..marketplace.migration import load_marketplace_config

                # The build above loaded this config and collected its load
                # warnings. The render loop below reports them, except under an
                # implicit --check-clean dry run (non-JSON), which skips every
                # producer: only there does this reload report them (#4046).
                report_reload = implicit_check_clean_dry_run and not json_output
                gate_config = load_marketplace_config(
                    project_root,
                    warn_callback=logger.warning if report_reload else lambda _message: None,
                )
        except MarketplaceYmlError as exc:
            _emit_json_error_or_raise(
                ctx, json_output, "build_error", str(exc), warnings=authoring_warnings
            )
            return

        if gate_config is None:
            if check_versions:
                logger.info(
                    "Version alignment check skipped: no marketplace block; nothing to check."
                )
            if check_clean:
                logger.info(
                    "Marketplace drift check skipped: no marketplace block; nothing to check."
                )
        else:
            if check_versions:
                v_report = check_version_alignment(gate_config, project_root)
                version_alignment_payload = v_report.to_json_dict()
                if v_report.ok:
                    if not json_output:
                        if v_report.expected is not None:
                            logger.success(
                                f"Version alignment OK [strategy={v_report.strategy}, "
                                f"expected={v_report.expected}]"
                            )
                        else:
                            logger.success(f"Version alignment OK [strategy={v_report.strategy}]")
                        for row in v_report.packages:
                            tag_str = f"  -> tag {row.rendered_tag}" if row.rendered_tag else ""
                            logger.info(f"    {row.path}  {row.version}{tag_str}  [{row.reason}]")
                else:
                    version_gate_failed = True
                    if not json_output:
                        if v_report.expected is not None:
                            logger.error(
                                f"Version alignment failed [strategy={v_report.strategy}, "
                                f"expected={v_report.expected}]"
                            )
                        else:
                            logger.error(f"Version alignment failed [strategy={v_report.strategy}]")
                        for row in v_report.packages:
                            tag_str = f"  -> tag {row.rendered_tag}" if row.rendered_tag else ""
                            version_str = row.version if row.version is not None else "<none>"
                            logger.info(f"    {row.path}  {version_str}{tag_str}  [{row.reason}]")
                        for message in v_report.error_messages():
                            logger.error(f"    {message}")
                    for msg in v_report.error_messages():
                        gate_errors.append({"code": "version_misaligned", "message": msg})

            if check_clean:
                # Use a builder with dry_run=True so the gate itself
                # never mutates the working tree.
                prepared_resolve_result = None
                if prepared_marketplace is not None and prepared_marketplace.outputs:
                    drift_builder = prepared_marketplace.builder
                    prepared_resolve_result = prepared_marketplace.resolve_result
                else:
                    mkt_opts = MktBuildOptions(
                        dry_run=True,
                        offline=options.marketplace_offline,
                        include_prerelease=options.marketplace_include_prerelease,
                    )
                    drift_builder = MarketplaceBuilder.from_config(
                        gate_config, project_root=project_root, options=mkt_opts
                    )
                d_report = check_marketplace_drift(
                    drift_builder,
                    gate_config,
                    project_root,
                    options.marketplace_path_overrides,
                    resolve_result=prepared_resolve_result,
                )
                drift_payload = d_report.to_json_dict()
                drift_metadata_enrichment = d_report.metadata_enrichment
                if d_report.ok:
                    if not json_output:
                        formats = ", ".join(o.format for o in d_report.outputs)
                        logger.success(f"Marketplace working tree clean [outputs={formats}]")
                        for out in d_report.outputs:
                            logger.info(f"    {out.path}  [unchanged]")
                else:
                    drift_gate_failed = True
                    if not json_output:
                        dirty_formats = ", ".join(
                            o.format for o in d_report.outputs if o.status != "unchanged"
                        )
                        if any(out.status == "uncertifiable" for out in d_report.outputs):
                            logger.error(
                                "Marketplace clean check failed: remote metadata unavailable "
                                f"[outputs={dirty_formats}]"
                            )
                        else:
                            logger.error(
                                f"Marketplace working tree dirty [outputs={dirty_formats}]"
                            )
                        for out in d_report.outputs:
                            if out.status == "unchanged":
                                logger.info(f"    {out.path}  [unchanged]")
                            elif out.status == "missing":
                                logger.info(f"    {out.path}  [missing on disk; would be created]")
                                _emit_drift_recipe(
                                    logger,
                                    out.path,
                                    out.format,
                                    (options.marketplace_path_overrides or {}).get(out.format),
                                )
                            elif out.status == "uncertifiable":
                                logger.error(
                                    f"    {out.path}  [cannot certify regenerated metadata]"
                                )
                                for warning in out.metadata_warnings:
                                    logger.warning(f"    {warning}")
                            else:
                                count = len(out.differences)
                                logger.info(f"    {out.path}  [drift: {count} differences]")
                                for line in render_diff_lines(out):
                                    logger.info(line)
                                _emit_drift_recipe(
                                    logger,
                                    out.path,
                                    out.format,
                                    (options.marketplace_path_overrides or {}).get(out.format),
                                )
                    for out in d_report.outputs:
                        if out.status == "unchanged":
                            continue
                        code = (
                            "marketplace_metadata_uncertifiable"
                            if out.status == "uncertifiable"
                            else "marketplace_drift"
                        )
                        messages = out.error_messages()
                        gate_errors.extend(
                            {"code": code, "message": message} for message in messages
                        )

    # -- JSON output mode: consistent envelope --
    if json_output:
        envelope = {
            "ok": True,
            "dry_run": effective_dry_run,
            "warnings": [*authoring_warnings, *result.warnings],
            "errors": [],
            "metadata_enrichment": {"certifiable": True, "outcomes": []},
            "marketplace": {"outputs": []},
            "bundle": None,
            "plugin_manifests": {"written": [], "skipped": [], "dry_run": []},
            "version_alignment": version_alignment_payload,
            "drift": drift_payload,
            "lock_check": None,
        }
        for sub in result.producer_results:
            if sub.kind is OutputKind.MARKETPLACE and sub.payload is not None:
                payload = sub.payload.to_json_dict()
                envelope["marketplace"] = payload.get("marketplace", {"outputs": []})
                envelope["metadata_enrichment"] = payload.get(
                    "metadata_enrichment",
                    envelope["metadata_enrichment"],
                )
                if sub.prepared is not None and sub.prepared.lock_check is not None:
                    envelope["lock_check"] = sub.prepared.lock_check.to_json_dict()
            elif sub.kind is OutputKind.PLUGIN_MANIFEST and isinstance(sub.payload, dict):
                envelope["plugin_manifests"] = sub.payload
            elif sub.kind is OutputKind.BUNDLE and sub.payload is not None:
                envelope["bundle"] = {
                    "path": Path(sub.payload.bundle_path).as_posix(),
                    "files": list(sub.payload.files),
                }
        if drift_metadata_enrichment is not None:
            envelope["metadata_enrichment"] = drift_metadata_enrichment.to_json_dict()
            metadata_warnings = set(drift_metadata_enrichment.warnings)
            envelope["warnings"] = [
                warning for warning in envelope["warnings"] if warning not in metadata_warnings
            ]
        if gate_errors:
            envelope["errors"] = list(envelope["errors"]) + gate_errors
            envelope["ok"] = False
        _echo_pack_json(envelope, indent=2)
        if version_gate_failed:
            ctx.exit(3)
        if drift_gate_failed:
            ctx.exit(4)
        return

    if implicit_check_clean_dry_run:
        logger.dry_run_notice("--check-clean is read-only; no pack outputs were written.")

    for sub in result.producer_results:
        lock_check = getattr(sub.prepared, "lock_check", None)
        if implicit_check_clean_dry_run:
            # No producer output is rendered, so the lock check reports itself.
            _render_lock_check(logger, lock_check, include_warnings=True)
            continue
        if sub.kind is OutputKind.BUNDLE:
            _render_bundle_result(
                logger,
                sub.payload,
                bundle_format,
                target,
                effective_dry_run,
                archive=archive,
                show_zip_migration_notice=(
                    archive
                    and archive_format == "zip"
                    and ctx.get_parameter_source("archive_format")
                    is not click.core.ParameterSource.COMMANDLINE
                ),
            )
        elif sub.kind is OutputKind.MARKETPLACE:
            if (
                check_clean
                and drift_metadata_enrichment is not None
                and not drift_metadata_enrichment.certifiable
            ):
                _render_lock_check(logger, lock_check, include_warnings=True)
                continue
            _render_marketplace_result(
                logger, sub.payload, effective_dry_run, sub.warnings, sub.outputs
            )
            _render_lock_check(logger, lock_check)

    # Gate exit codes (after non-JSON rendering above): 3 wins over 4.
    if version_gate_failed:
        ctx.exit(3)
    if drift_gate_failed:
        ctx.exit(4)


def _emit_lock_check_failure(logger, report, json_output: bool, warnings: list[str]) -> None:
    """Report a ``--strict-lock`` refusal; nothing has been written yet."""
    errors = [
        {
            "code": "lock_commit_mismatch"
            if entry.status == "mismatch"
            else "lock_commit_unverified",
            "message": report.failure_message(entry),
        }
        for entry in report.strict_failures
    ]
    if json_output:
        from ..marketplace.builder import BuildReport

        envelope = BuildReport.failure_to_json_dict(
            errors=errors, warnings=warnings, dry_run=logger.dry_run
        )
        envelope["lock_check"] = report.to_json_dict()
        _echo_pack_json(envelope)
        return
    logger.error(
        f"Lockfile commit check failed for {len(errors)} catalog entr"
        f"{'y' if len(errors) == 1 else 'ies'} (--strict-lock); no pack outputs were written."
    )
    for error in errors:
        logger.error(f"    {error['message']}")


def _render_lock_check(logger, report, *, include_warnings: bool = False) -> None:
    """Summarize catalog entries the lockfile commit check could not verify.

    *include_warnings* also prints the mismatch warnings, for paths that skip
    the marketplace result rendering that normally carries them.
    """
    if report is None:
        return
    if include_warnings:
        for warning in report.warnings:
            logger.warning(warning)
    summary = report.summary()
    if summary is None:
        return
    logger.info(summary)
    for entry in report.not_verified:
        logger.verbose_detail(f"    {entry.package}: {report.reason(entry)}")


def _emit_drift_recipe(
    logger,
    out_path: str,
    output_format: str,
    output_override: str | None,
) -> None:
    """Emit the canonical recovery recipe when marketplace.json drift is detected.

    Teaches producers the amend+force-with-lease pattern so they can fix the
    drift without a noisy follow-up commit.
    """
    pack_command = "apm pack"
    if output_override is not None:
        pack_command += f" --marketplace-path {shlex.quote(f'{output_format}={output_override}')}"
    stage_command = f"git add -- {shlex.quote(out_path)}"

    click.echo("")  # a blank separator carries no status prefix
    logger.info("    To recover cleanly (fold into the current commit):")
    click.echo("")
    logger.info(f"      {pack_command}                       # regenerate locally")
    logger.info(f"      {stage_command}")
    logger.info("      git commit --amend --no-edit   # fold into the current commit")
    logger.info("      git push --force-with-lease    # safe re-push")
    click.echo("")
    logger.info("    Or as a follow-up commit:")
    click.echo("")
    logger.info(f"      {pack_command} && {stage_command}")
    logger.info("      git commit -m 'chore(marketplace): regen'")
    click.echo("")
    logger.info("    Why this exists: marketplace.json is checked in (lockfile pattern)")
    logger.info("    so consumers can resolve packages without running 'apm pack'. CI")
    logger.info("    enforces that the checked-in copy matches the apm.yml source of truth.")


def _bundle_size_suffix(bundle_path) -> str:
    """Return a small size suffix for existing archive files."""
    if not bundle_path:
        return ""
    path = Path(bundle_path)
    if not path.is_file():
        return ""
    size = path.stat().st_size
    if size < 1024:
        return f" ({size} bytes)"
    if size < 1024 * 1024:
        return f" ({size / 1024:.1f} KiB)"
    return f" ({size / (1024 * 1024):.1f} MiB)"


def _ships_plugin_manifest(pack_result) -> bool:
    """Whether the bundle carries Claude's plugin manifest (the declared route's anchor)."""
    from ..core.plugin_manifest import PLUGIN_ECOSYSTEM_PATHS

    manifest = PLUGIN_ECOSYSTEM_PATHS["claude"]
    return any(str(path).replace("\\", "/").endswith(manifest) for path in pack_result.files)


def _lock_note(pack_result) -> str:
    """Every bundle embeds apm.lock.yaml; name it when the file list omits it (#3994)."""
    return "" if "apm.lock.yaml" in pack_result.files else " plus apm.lock.yaml"


def _render_bundle_result(
    logger,
    pack_result,
    fmt,
    target,
    dry_run,
    *,
    archive: bool = False,
    show_zip_migration_notice: bool = False,
):
    """Mirror the legacy ``apm pack`` output for the bundle producer.

    *archive* is the run's ``--archive`` decision: a directory whose name ends in
    ``.zip`` (a version such as ``1.2.3-rc.zip``) is still a directory (#6826).
    """
    if pack_result is None:
        return

    for warn_msg in getattr(pack_result, "warnings", ()) or ():
        logger.warning(warn_msg)

    mapping_summary = _mapping_summary(pack_result.path_mappings)

    if dry_run:
        if pack_result.mapped_count:
            logger.dry_run_notice(
                f"Would remap {pack_result.mapped_count} file(s){mapping_summary}"
            )
            for mapped, original in pack_result.path_mappings.items():
                logger.verbose_detail(f"    {original} -> {mapped}")
        if pack_result.files:
            logger.dry_run_notice(
                f"Would pack {len(pack_result.files)} file(s){_lock_note(pack_result)} -> "
                f"{pack_result.bundle_path}"
            )
            for f in pack_result.files:
                logger.tree_item(f"  {f}")
        else:
            _warn_empty(logger, target, pack_result)
        return

    if pack_result.mapped_count:
        logger.progress(f"Mapped {pack_result.mapped_count} file(s){mapping_summary}")
        for mapped, original in pack_result.path_mappings.items():
            logger.verbose_detail(f"    {original} -> {mapped}")

    if not pack_result.files:
        _warn_empty(logger, target, pack_result)
    else:
        size_suffix = _bundle_size_suffix(pack_result.bundle_path)
        logger.success(
            f"Packed {len(pack_result.files)} file(s){_lock_note(pack_result)} -> "
            f"{pack_result.bundle_path}{size_suffix}"
        )
        for f in pack_result.files:
            logger.verbose_detail(f"    {f}")
        if show_zip_migration_notice and str(pack_result.bundle_path).endswith(".zip"):
            logger.info(
                "Note: --archive now produces .zip by default. "
                "Use --archive-format tar.gz to restore the previous format for legacy pipelines."
            )
            logger.verbose_detail(
                "    Tip: use --archive-format tar.gz for smaller archives on text-heavy bundles."
            )
        if fmt == BundleFormat.AGENT_PLUGIN:
            logger.progress(
                "Agent Plugin bundle ready -- contains canonical plugin.json, "
                "mcp.json, supported skills/, and an embedded apm.lock.yaml "
                "for integrity verification."
            )
        elif fmt == BundleFormat.CLAUDE_PLUGIN:
            logger.progress(
                "Claude plugin bundle ready -- contains plugin.json, "
                "plugin-native directories, and an embedded apm.lock.yaml "
                "for integrity verification."
            )
        # Issue #1207: target-agnostic bundles install into any consumer
        # project.  Print a copy-pasteable share line so packing creates
        # the social hand-off naturally.
        if pack_result.bundle_path:
            # A bare 'build/x' would parse as owner/repo; spell it as a path.
            share = Path(pack_result.bundle_path)
            share_arg = str(share) if share.is_absolute() else f"./{share.as_posix()}"
            # The declared route loads a Claude plugin bundle natively; `apm install
            # <bundle>` registers no plugin (#6823). The lines below are pasted as is.
            if fmt == BundleFormat.CLAUDE_PLUGIN and not _ships_plugin_manifest(pack_result):
                # No .claude-plugin/plugin.json: the declared route would park it at -g
                # (#6823 FfeAw); the imperative install deploys it loose at either scope.
                # Absolute, like the declared block: it runs from any consumer folder.
                bundle_path = _literal_shell_arg(str(share.resolve()))
                # Soft-wrapped like the declared block: pasted as printed (#6826).
                logger.info(f"Share with: apm install {bundle_path}", soft_wrap=True)
            elif fmt == BundleFormat.CLAUDE_PLUGIN and archive:
                # The declared route reads a folder, never an archive (#6823).
                logger.info(
                    f"Share with: extract {share_arg} with an archive tool, then declare "
                    "the extracted folder that holds plugin.json under dependencies.apm "
                    f"in the consumer's apm.yml; then {CLAUDE_PLUGIN_BUNDLE_SHARE.clause()}."
                )
            elif fmt == BundleFormat.CLAUDE_PLUGIN and (
                reason := _undeclarable_reason(share.resolve())
            ):
                # A path the dependency parser rejects would print a recipe that fails:
                # name the parser's reason and the move instead (#6826).
                logger.info(
                    f"Share with: the bundle path can't be declared in apm.yml ({reason}); "
                    "move or repack the bundle to a folder apm.yml can declare, then declare "
                    "that folder under dependencies.apm in the consumer's apm.yml; then "
                    f"{CLAUDE_PLUGIN_BUNDLE_SHARE.clause()}."
                )
            elif fmt == BundleFormat.CLAUDE_PLUGIN:
                from ..utils.yaml_io import yaml_flow_scalar

                # Absolute: install resolves a local entry from the consumer's apm.yml,
                # which may sit anywhere; soft-wrapped so a long path stays one scalar
                # on a narrow terminal (#6826).
                entry = yaml_flow_scalar(str(share.resolve()))
                logger.info(
                    "Share with: declare the bundle in the consumer's apm.yml:\n"
                    f"dependencies:\n  apm:\n    - {entry}\n"
                    f"then {CLAUDE_PLUGIN_BUNDLE_SHARE.clause()}.",
                    soft_wrap=True,
                )
                # A second `dependencies:` key is rejected (an `apm init` manifest has one).
                logger.info(
                    "If the consumer's apm.yml already has a 'dependencies:' key, add only "
                    f"the '- {entry}' line to its 'apm:' list (create the list if it is "
                    "missing); paste the block above only when there is no 'dependencies:' "
                    "key.",
                    soft_wrap=True,
                )
            elif fmt == BundleFormat.AGENT_PLUGIN:
                logger.info(f"Share: consumers {AGENT_PLUGIN_BUNDLE_CONSUMER.clause()}.")
            else:
                logger.info(
                    f"Share with: apm unpack {share_arg} (deprecated legacy layout; "
                    "pack without --format apm to share with 'apm install')"
                )


# Characters PowerShell reads specially in an unquoted argument.
_POWERSHELL_SPECIAL = frozenset("'\"$`;&(){}@#,|<>")


def _literal_shell_arg(path: str) -> str:
    """*path* as one argument a pasted shell expands nothing in (#6826).

    Single quotes are literal in POSIX shells and PowerShell; inside them POSIX
    spells a quote with shlex's splice and PowerShell doubles it.
    """
    if sys.platform != "win32":
        return shlex.quote(path)
    if not any(ch.isspace() or ch in _POWERSHELL_SPECIAL for ch in path):
        return path
    return "'" + path.replace("'", "''") + "'"


def _undeclarable_reason(path: Path) -> str | None:
    """Why *path* cannot be declared under dependencies.apm, or None when it can."""
    from ..models.dependency.reference import DependencyReference
    from ..utils.diagnostics import printable_ascii_text

    try:
        DependencyReference.parse(str(path))
    except ValueError as exc:
        return printable_ascii_text(str(exc))
    return None


def _render_marketplace_result(logger, report, dry_run, extra_warnings=None, outputs=None):
    """Render the marketplace producer's report.

    Emits per-output success/dry-run lines first, then a vendor-neutral
    catalog of artifact paths plus a single docs pointer. The catalog
    block is suppressed in dry-run mode (no files were actually written).
    """
    seen_warnings = set()
    for warn_msg in extra_warnings or []:
        seen_warnings.add(warn_msg)
        logger.warning(warn_msg)
    for warn_msg in getattr(report, "warnings", ()) or ():
        if warn_msg in seen_warnings:
            continue
        seen_warnings.add(warn_msg)
        logger.warning(warn_msg)

    output_reports = tuple(getattr(report, "outputs", ()) or ())
    written: list[tuple[str | None, Path]] = []
    if not output_reports:
        package_count = len(getattr(report, "resolved", ()) or ()) if report is not None else None
        for output in outputs or []:
            message = f"marketplace.json -> {output}"
            if package_count is not None:
                message = f"marketplace.json ({package_count} package(s)) -> {output}"
            if dry_run:
                logger.dry_run_notice(f"Would write {message}")
            else:
                logger.success(f"Built {message}")
                written.append((None, Path(output)))
    else:
        for output_report in output_reports:
            message = (
                f"marketplace.json [{output_report.profile}] "
                f"({len(output_report.resolved)} package(s)) -> {output_report.output_path}"
            )
            if dry_run or output_report.dry_run:
                logger.dry_run_notice(f"Would write {message}")
            else:
                logger.success(f"Built {message}")
                written.append((output_report.profile, Path(output_report.output_path)))

    if written and not dry_run:
        _render_marketplace_catalog(logger, written)


def _render_marketplace_catalog(logger, written: list[tuple[str | None, Path]]) -> None:
    """Append a vendor-neutral catalog of marketplace artifacts.

    Renders one ``[i]`` info header, one ``[i]`` two-column row per
    artifact, and a single ``[i]`` pointer to the docs anchor that
    enumerates per-assistant install commands. Never names a vendor CLI
    surface inline -- APM is vendor-agnostic and the install command
    varies by AI assistant.
    """
    info = getattr(logger, "info", None)
    if info is None:
        return

    info("Marketplace artifacts ready:")
    if any(profile for profile, _ in written):
        label_width = max(len(profile or "") for profile, _ in written)
        for profile, path in written:
            tag = (profile or "").ljust(label_width)
            info(f"  [{tag}] {path}")
    else:
        for _, path in written:
            info(f"  {path}")

    info("How consumers install from this marketplace varies by AI assistant.")
    info(f"See: {MARKETPLACE_DOCS_URL}")


@click.command(
    name="unpack",
    help=(
        "[Deprecated] Extract an APM bundle into the current project. "
        "Reads only '--format apm' bundles; install plugin bundles (the default) "
        "with 'apm install <bundle-path>'. This command will be removed in a future release."
    ),
)
@click.argument("bundle_path", type=click.Path(exists=True))
@click.option(
    "-o",
    "--output",
    type=click.Path(),
    default=".",
    help="Target directory (default: current directory).",
)
@click.option("--skip-verify", is_flag=True, default=False, help="Skip bundle completeness check.")
@click.option(
    "--dry-run", is_flag=True, default=False, help="Show what would be unpacked without writing"
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Deploy despite critical hidden-character findings.",
)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed unpacking information")
@click.pass_context
@serialized_lifecycle_unless("dry_run")
@lockfile_writer(LockfileWriter.UNPACK)
def unpack_cmd(ctx, bundle_path, output, skip_verify, dry_run, force, verbose):
    """Extract an APM bundle into the project."""
    from ..core.command_logger import InstallLogger
    from ..install.bundle_admission import apm_bundle_admission, record_unpacked_files
    from ..install.errors import InstallFailureAlreadyRendered, PolicyViolationError

    logger = InstallLogger(verbose=verbose, dry_run=dry_run, command="unpack")
    logger.warning(deprecation_message("unpack"))
    try:
        logger.start(f"Unpacking {bundle_path} -> {output}")

        result = unpack_bundle(
            bundle_path=Path(bundle_path),
            output_dir=Path(output),
            skip_verify=skip_verify,
            dry_run=dry_run,
            force=force,
            admit=apm_bundle_admission(Path(output), logger, dry_run=dry_run),
        )

        # Surface bundle metadata and warn on target mismatch
        _log_bundle_meta(result, Path(output), logger)

        if result.canvas_blocked > 0:
            from apm_cli.core.experimental import is_enabled

            if not is_enabled("canvas"):
                logger.warning(
                    f"Blocked {result.canvas_blocked} canvas extension file(s): canvas "
                    "extensions are an experimental feature and are disabled. Enable "
                    "them with 'apm experimental enable canvas'."
                )

        if dry_run:
            logger.dry_run_notice("No files written")
            if result.files:
                logger.progress(f"Would unpack {len(result.files)} file(s):")
                _log_unpack_file_list(result, logger)
            else:
                logger.warning("No files in bundle")
            return

        if not result.files:
            logger.warning("No files were unpacked")
        else:
            _log_unpack_file_list(result, logger)
            if result.skipped_count > 0:
                logger.warning(f"  {result.skipped_count} file(s) skipped (missing from bundle)")
            if result.security_critical > 0:
                logger.warning(
                    f"  Deployed with --force despite {result.security_critical} "
                    f"critical hidden-character finding(s)"
                )
            elif result.security_warnings > 0:
                logger.warning(
                    f"  {result.security_warnings} hidden-character warning(s) "
                    f"-- run 'apm audit' to inspect"
                )
            verified_msg = " (verified)" if result.verified else ""
            logger.success(f"Unpacked {len(result.files)} file(s){verified_msg}")
        record_unpacked_files(Path(output), result.written_files, logger)
        logger.render_summary()

    except PolicyViolationError as exc:
        logger.refusal(str(exc))
        logger.render_summary()
        sys.exit(1)
    except InstallFailureAlreadyRendered:
        sys.exit(1)
    except (FileNotFoundError, ValueError) as exc:
        logger.error(str(exc))
        sys.exit(1)


def _log_unpack_file_list(result, logger):
    """Log unpacked files grouped by dependency, using tree-style output."""
    if result.dependency_files:
        for dep_name, dep_files in result.dependency_files.items():
            logger.progress(f"  {dep_name}")
            for f in dep_files:
                logger.tree_item(f"    - {f}")
    else:
        for f in result.files:
            logger.tree_item(f"  - {f}")


def _mapping_summary(path_mappings):
    """Build a compact ': src/ -> dst/' suffix from path mappings, or empty string."""
    if not path_mappings:
        return ""
    # Derive source and destination prefixes from the first mapping entry
    src_sample = next(iter(path_mappings.values()))
    dst_sample = next(iter(path_mappings))
    src_root = src_sample.split("/")[0] + "/"
    dst_root = dst_sample.split("/")[0] + "/"
    return f": {src_root} -> {dst_root}"


def _warn_empty(logger, target, result):
    """Emit a contextual warning when the bundle has no files."""
    if target:
        # User explicitly asked for a target but got nothing
        # Check if there are source files under other prefixes
        if result.path_mappings or result.mapped_count:
            # Mapping was attempted but somehow produced nothing
            logger.warning(f"No files to pack for target '{target}'")
        else:
            logger.warning(f"No files to pack for target '{target}'")
            logger.verbose_detail(
                "    Hint: check that apm.lock.yaml has deployed_files entries "
                f"({DEPLOYMENT_RECORDS_STALE.clause()})"
            )
    else:
        logger.warning("No deployed files found -- empty bundle created")


def _log_bundle_meta(result, output_dir, logger):
    """Show bundle provenance and warn if target mismatches the project."""
    meta = result.pack_meta
    if not meta:
        return

    bundle_target = meta.get("target", "")  # architecture-authority-exempt: bundle-pack-metadata
    dep_count = len(result.dependency_files) if result.dependency_files else 0
    file_count = len(result.files) if result.files else 0

    # Map internal canonical names to user-facing names for display
    _DISPLAY = {"vscode": "copilot", "agents": "copilot"}
    display_bundle = _DISPLAY.get(bundle_target, bundle_target)

    logger.progress(f"Bundle target: {display_bundle} ({dep_count} dep(s), {file_count} file(s))")

    # Detect project target from output directory
    try:
        from ..core.target_detection import detect_target

        project_target, _reason = detect_target(output_dir.resolve())
    except Exception:
        return  # can't detect -- skip mismatch check

    display_project = _DISPLAY.get(project_target, project_target)

    # Normalize to canonical internal names for comparison
    _CANONICAL = {"copilot": "vscode", "agents": "vscode"}
    norm_bundle = _CANONICAL.get(bundle_target, bundle_target)
    norm_project = _CANONICAL.get(project_target, project_target)

    if norm_bundle == "all" or norm_project in ("all", "minimal"):
        return  # universal bundle or no strong project signal

    if norm_bundle != norm_project:
        logger.warning(
            f"Bundle target '{display_bundle}' differs from project target '{display_project}'"
        )
        logger.verbose_detail(
            f"    {BUNDLE_TARGET_MISMATCH.bind(target=display_project).sentence()}"
        )
