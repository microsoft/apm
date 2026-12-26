"""APM compile command CLI."""

from __future__ import annotations

import dataclasses
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from apm_cli.core.remediation import (
    COMPILED_OUTPUTS_ORPHANED,
    ORPHANED_PACKAGES_PRUNE,
    TARGET_NOT_DEPLOYED,
    USER_INSTRUCTIONS_MISSING,
    USER_MANIFEST_INVALID,
    USER_PACKAGES_MISSING,
)
from apm_cli.core.scope import manifest_file

if TYPE_CHECKING:
    from collections.abc import Callable

    from ...core.target_detection import CompileTargetType
    from ...integration.targets import TargetProfile

from ...compilation import AgentsCompiler, CompilationConfig
from ...compilation.root_context_protection import catalog_root_context_markers
from ...constants import AGENTS_MD_FILENAME, APM_DIR, APM_MODULES_DIR
from ...core.command_logger import CommandLogger
from ...core.deprecations import deprecation_message
from ...core.target_catalog import (
    TARGET_CAPABILITIES,
    expand_all,
    get_target_capability,
    target_all_exclusion_help,
    target_help_fragment,
)
from ...core.target_detection import (
    CONFIG_TARGET_SOURCE,
    TargetParamType,
    merge_repeated_target_option,
    should_compile_agents_md,
)
from ...deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from ...install.locking import lifecycle_operation, serialized_lifecycle_unless
from ...primitives.discovery import (
    UnreadNotices,
    clear_discovery_cache,
    describe_parse_failures,
    discover_primitives,
)
from ...utils import perf_stats
from ...utils.console import (
    _rich_echo,
    _rich_error,
    _rich_info,
    _rich_panel,
    _rich_warning,
)
from .._helpers import (
    _check_orphaned_packages,
    _get_console,
    _rich_blank_line,
)
from .staging import report_staged_hash_drift
from .watcher import _watch_mode


def _display_single_file_summary(
    stats, c_status, c_hash, output_path, dry_run, write_blocked=False
):
    """Display compilation summary table for single-file mode."""
    try:
        console = _get_console()
        if not console:
            _rich_info(f"Processed {stats.get('primitives_found', 0)} primitives:")
            _rich_info(f"  * {stats.get('instructions', 0)} instructions")
            _rich_info(f"  * {stats.get('contexts', 0)} contexts")
            _rich_info(f"Constitution status: {c_status} hash={c_hash or '-'}")
            return

        import os

        from apm_cli.utils.console import new_table

        table = new_table(
            title="Compilation Summary",
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("Component", style="bold white", min_width=15)
        table.add_column("Count", style="cyan", min_width=8)
        table.add_column("Details", style="white", min_width=20)

        constitution_details = f"Hash: {c_hash or '-'}"
        table.add_row("Spec-kit Constitution", c_status, constitution_details)

        table.add_row(
            "Instructions",
            str(stats.get("instructions", 0)),
            "[+] All validated",
        )
        table.add_row(
            "Contexts",
            str(stats.get("contexts", 0)),
            "[+] All validated",
        )
        table.add_row(
            "Agents",
            str(stats.get("agents", 0)),
            "[+] All validated",
        )

        try:
            file_size = os.path.getsize(output_path) if not dry_run else 0
            size_str = f"{file_size / 1024:.1f}KB" if file_size > 0 else "Preview"
            output_details = f"{output_path.name} ({size_str})"
        except Exception:
            output_details = f"{output_path.name}"

        if write_blocked and dry_run:
            output_status = "* WOULD RETAIN"
        elif write_blocked:
            output_status = "* RETAINED"
        else:
            output_status = "* SUCCESS"
        table.add_row("Output", output_status, output_details)
        console.print(table)
    except Exception:
        _rich_info(f"Processed {stats.get('primitives_found', 0)} primitives:")
        _rich_info(f"  * {stats.get('instructions', 0)} instructions")
        _rich_info(f"  * {stats.get('contexts', 0)} contexts")
        _rich_info(f"Constitution status: {c_status} hash={c_hash or '-'}")


def _display_next_steps(output):
    """Display next steps panel after successful single-file compilation."""
    next_steps = [
        f"Review the generated {output} file",
        "Install MCP dependencies: apm install",
        "Execute agentic workflows: apm run <script> --param key=value",
    ]
    try:
        console = _get_console()
        if console:
            from rich.panel import Panel

            steps_content = "\n".join(f"* {step}" for step in next_steps)
            console.print(Panel(steps_content, title=" Next Steps", border_style="blue"))
        else:
            _rich_info("Next steps:")
            for step in next_steps:
                click.echo(f"  * {step}")
    except (ImportError, NameError):
        _rich_info("Next steps:")
        for step in next_steps:
            click.echo(f"  * {step}")


def _display_validation_errors(errors):
    """Display validation errors in a Rich table with actionable feedback."""
    try:
        console = _get_console()
        if console:
            from apm_cli.utils.console import new_table

            error_table = new_table(
                title="[x] Primitive Validation Errors",
                show_header=True,
                header_style="bold red",
            )
            error_table.add_column("File", style="bold red", min_width=20)
            error_table.add_column("Error", style="white", min_width=30)
            error_table.add_column("Suggestion", style="yellow", min_width=25)

            for error in errors:
                file_path = str(error) if hasattr(error, "__str__") else "Unknown"
                # Extract file path from error string if it contains file info
                if ":" in file_path:
                    parts = file_path.split(":", 1)
                    file_name = parts[0] if len(parts) > 1 else "Unknown"
                    error_msg = parts[1].strip() if len(parts) > 1 else file_path
                else:
                    file_name = "Unknown"
                    error_msg = file_path

                # Provide actionable suggestions based on error type
                suggestion = _get_validation_suggestion(error_msg)
                error_table.add_row(file_name, error_msg, suggestion)

            console.print(error_table)
            return

    except (ImportError, NameError):
        pass

    # Fallback to simple text output
    _rich_error("Validation errors found:")
    for error in errors:
        _rich_echo(f"  [x] {error}", color="red")


def _get_validation_suggestion(error_msg):
    """Get actionable suggestions for validation errors."""
    if "Missing 'description'" in error_msg:
        return "Add 'description: Your description here' to frontmatter"
    elif "applyTo" in error_msg and "globally" in error_msg:
        return "Add 'applyTo: \"**/*.py\"' to scope the instruction, or leave as-is for global"
    elif "Empty content" in error_msg:
        return "Add markdown content below the frontmatter"
    else:
        return "Check primitive structure and frontmatter"


def _resolve_compile_target(
    target: str | list[str] | None,
) -> CompileTargetType | None:
    """Map CLI target input to a compiler-understood target.

    The compiler understands single-string targets (``"vscode"``,
    ``"claude"``, ``"gemini"``, ``"all"``) and ``frozenset`` targets
    containing compiler-family names (``"agents"``, ``"claude"``,
    ``"gemini"``).

    Multi-target lists are mapped to the narrowest representation:
    a single string when only one compiler family is needed, or a
    ``frozenset`` of families when multiple are needed.  This avoids
    collapsing to ``"all"`` (which would incorrectly generate files
    for every family).

    Family resolution reads ``TargetCapability.compile_family`` from
    ``TARGET_CAPABILITIES`` so adding a new compile-eligible target only
    requires populating that field.

    Args:
        target: A single target string, a list of target strings, or ``None``.

    Returns:
        A single string, a ``frozenset`` of compiler families, or ``None``.
    """
    if target is None:
        return None  # will trigger detect_target() auto-detection
    requested_targets = [target] if isinstance(target, str) else target
    if len(requested_targets) > 1:
        deployment_all = {get_target_capability(name).name for name in expand_all("install")}
        requested_canonical = {
            get_target_capability(name).name for name in requested_targets if name != "all"
        }
        if "all" in requested_targets or deployment_all <= requested_canonical:
            explicit_targets = [
                name
                for name in requested_targets
                if name != "all" and get_target_capability(name).name not in deployment_all
            ]
            requested_targets = [*expand_all("compile"), *explicit_targets]

    target_set: set[str] = set()
    for requested in requested_targets:
        if requested == "all":
            target_set.add(requested)
            continue
        capability = get_target_capability(requested)
        if "compile" not in capability.commands:
            raise click.UsageError(
                f"Target '{requested}' is not a compile target.\n\n"
                "Fix with one of:\n\n"
                "  apm compile --target copilot\n"
                "  apm compile --dry-run"
            )
        target_set.add(capability.name)

    if target_set == {"all"}:
        return "all"

    # The "vscode" family handles copilot AND emits AGENTS.md as a
    # bonus; the "agents" family emits AGENTS.md only.  When both
    # appear in a multi-target compile we still need both family
    # tokens so the agents compiler routes correctly.
    def _family_of(name: str) -> str | None:
        return get_target_capability(name).compile_family

    families: set[str] = set()
    for name in target_set:
        family = _family_of(name)
        if family is None:
            continue
        families.add(family)
        if family == "vscode":
            # copilot also emits AGENTS.md; mirror legacy behavior.
            families.add("agents")

    if len(families) >= 2:
        # Collapse {"vscode","agents"} to bare "vscode" ONLY when the
        # original target list contains no non-Copilot agents-family
        # targets (e.g. codex, opencode, windsurf).  When mixed targets
        # like [copilot, codex] are requested, keep the frozenset so
        # downstream dedup logic knows non-Copilot targets also consume
        # AGENTS.md (issue #1678).
        if families == {"vscode", "agents"}:
            has_non_vscode_agents = any(
                name in target_set
                for name, capability in TARGET_CAPABILITIES.items()
                if capability.compile_family == "agents" and capability.primitive_profile == name
            )
            if not has_non_vscode_agents:
                return "vscode"
        return frozenset(families)
    if families == {"agents"} and "antigravity" in target_set and len(target_set) > 1:
        # Mixed Antigravity + AGENTS.md-only consumers share AGENTS.md but
        # do not all read .agents/rules/. Preserve mixed-target context so
        # downstream dedup stays disabled for AGENTS.md-only consumers.
        return frozenset({"agents"})
    if "claude" in families:
        return "claude"
    if "gemini" in families:
        return "gemini"
    if "vscode" in families:
        return "vscode"
    # Bare agents-family target: preserve the original target name so
    # single-element list routing matches single-string semantics. Iterate
    # TARGET_CAPABILITIES in insertion order so priority ties resolve
    # deterministically to the earliest-registered target.
    for name, capability in TARGET_CAPABILITIES.items():
        if (
            capability.compile_family == "agents"
            and capability.primitive_profile == name
            and name in target_set
        ):
            return name
    if families == {"agents"}:
        return frozenset(families)
    for requested in requested_targets:
        if requested == "all":
            continue
        capability = get_target_capability(requested)
        if capability.compile_family is None:
            return capability.name
    raise click.UsageError("No compile-capable target was selected.")


def _resolve_effective_target(
    target: str | list[str] | None,
    source_root: Path | None = None,
) -> tuple[CompileTargetType, str, str | list[str] | None]:
    """Resolve the CLI --target arg to the compiler-understood effective target.

    Mirrors the resolution the one-shot compile path performs (load
    apm.yml ``target:`` / ``targets:``, run :func:`_resolve_compile_target`
    on both, fall back to :func:`detect_target` for the auto-detect case)
    so the watch path can build ``CompilationConfig`` with the same
    ``target=`` value the one-shot path uses (#1345).

    Args:
        target: The raw ``--target`` CLI argument (None, str, or list).
        source_root: Project source root (where apm.yml lives).
            Defaults to ``Path(".")`` for back-compat.

    Returns:
        Tuple ``(effective_target, detection_reason, config_target)`` where
        ``effective_target`` is what to pass as ``target=`` to
        :meth:`CompilationConfig.from_apm_yml`, ``detection_reason`` is the
        provenance label, and ``config_target`` is the raw apm.yml value
        (str | list | None) for user-facing label rendering.
    """
    from ...core.target_detection import detect_target
    from ...models.apm_package import APMPackage, package_target_selection

    _root = source_root or Path(".")
    config_target = None
    apm_yml_path = manifest_file(_root)
    if apm_yml_path.exists():
        config_target = package_target_selection(APMPackage.from_apm_yml(apm_yml_path))
        if isinstance(config_target, list) and len(config_target) == 1:
            config_target = config_target[0]

    compile_target = _resolve_compile_target(target)
    if config_target == []:
        # targets: [] declares no team harness (req-mf-030), yet AGENTS.md is
        # harness-neutral team content (amendment 0.1.105, #6981): a plain compile
        # writes AGENTS.md only, never a harness's own root file.
        if compile_target is None:
            return frozenset({"agents"}), "apm.yml targets: [] (team AGENTS.md only)", config_target
        compile_config_target = None
    else:
        compile_config_target = _resolve_compile_target(config_target)
    if config_target is None and compile_target is None:
        # No targets: the team inferred from git picks the root files, never a
        # personal folder detected in this checkout (#6981, red-team D5).
        inferred = _inferred_compile_target(_root)
        if inferred is not None:
            return (*inferred, config_target)
        from .target_policy import saved_target_selection

        saved = saved_target_selection(_root)
        if saved is not None:
            # Outside git, install's decision owner picks the saved target (#7468).
            compile_target = _resolve_compile_target(saved)
            if isinstance(compile_target, frozenset):
                return compile_target, CONFIG_TARGET_SOURCE, config_target
            return (
                detect_target(project_root=_root, explicit_target=compile_target)[0],
                CONFIG_TARGET_SOURCE,
                config_target,
            )

    if isinstance(compile_target, frozenset):
        return compile_target, "explicit --target flag", config_target
    if isinstance(compile_config_target, frozenset) and compile_target is None:
        return compile_config_target, "apm.yml target", config_target

    detected_target, detection_reason = detect_target(
        project_root=_root,
        explicit_target=compile_target,
        config_target=compile_config_target if isinstance(compile_config_target, str) else None,
    )
    return detected_target, detection_reason, config_target


INFERRED_TEAM_REASON = "team inferred from apm.lock.yaml and git-tracked harness folders"
UNKNOWN_TEAM_REASON = "team unknown: harness-neutral AGENTS.md only"


def _inferred_compile_target(root: Path) -> tuple[CompileTargetType, str] | None:
    """The compile target of the team inferred from git, or ``None`` when none is known."""
    from ...compilation.root_context_protection import team_target_names, team_unknown
    from ...core.target_detection import detect_target

    names = team_target_names(root)
    if names is None:
        return None
    if not names:
        return frozenset({"agents"}), (
            UNKNOWN_TEAM_REASON if team_unknown(root) else INFERRED_TEAM_REASON
        )
    resolved = _resolve_compile_target(list(names))
    if isinstance(resolved, frozenset):
        return resolved, INFERRED_TEAM_REASON
    target = detect_target(project_root=root, explicit_target=None, config_target=resolved)[0]
    return target, INFERRED_TEAM_REASON


def _global_compile_targets(source_root: Path) -> tuple[list[TargetProfile], list[str] | None]:
    """Return the target profiles ``apm compile -g`` should write.

    The optional names preserve the manifest spelling for diagnostics.

    ``--target`` is rejected alongside ``--global``, so the user manifest's
    ``targets:`` is the only way to narrow user-scope output. Honoring it keeps
    the resolution chain consistent with ``apm install -g`` and stops compile
    from creating deploy roots for harnesses the user never declared (#2768).
    Declaring nothing keeps the historical every-known-target behavior.

    Declared names are normalized before lookup because ``apm.yml`` accepts the
    ``vscode`` alias, which is not a ``KNOWN_TARGETS`` key; matching raw tokens
    would drop it and silently compile nothing.

    The manifest is read strictly through the declaration owner: a broken user
    manifest fails closed instead of widening to every harness, and singular
    ``target: all`` expands to every target like ``apm install -g`` does.
    """
    from ...compilation.user_root_context import declared_compile_targets
    from ...core.target_catalog import normalize_target_name
    from ...integration.targets import KNOWN_TARGETS

    declared = declared_compile_targets(source_root)
    if declared is None:
        return list(KNOWN_TARGETS.values()), None
    canonical = dict.fromkeys(normalize_target_name(name) for name in declared)
    profiles = (KNOWN_TARGETS.get(name) for name in canonical)
    return [profile for profile in profiles if profile is not None], declared


@serialized_lifecycle_unless("dry_run")
def _handle_global_flag(dry_run: bool, logger: CommandLogger, *, clean: bool = False) -> int:
    """Handle --global compilation of user-scope root context files.

    Returns 0 on success, 1 on error (for sys.exit).
    """

    import yaml

    from ...compilation import compile_user_root_contexts
    from ...compilation.user_root_context import COPILOT_CUSTOM_INSTRUCTIONS_DIRS
    from ...core.errors import TargetResolutionError
    from ...core.scope import InstallScope, get_apm_dir
    from ...models.manifest_io import InvalidManifestError

    source_root = get_apm_dir(InstallScope.USER)
    apm_modules = source_root / "apm_modules"
    # A frozen install with no packages leaves the modules directory absent.
    if not apm_modules.is_dir() and (
        apm_modules.exists() or not manifest_file(source_root).is_file()
    ):
        display_path = _display_user_path(apm_modules)
        logger.error(
            f"User-scope apm_modules not found: {display_path}. {USER_PACKAGES_MISSING.sentence()}",
            symbol="error",
        )
        return 1

    # A malformed user manifest is authoritative-but-broken, so it fails closed
    # with the same framing 'apm install -g' uses rather than degrading to
    # "nothing declared" and compiling every harness.
    try:
        compile_targets, declared_targets = _global_compile_targets(source_root)
    except TargetResolutionError as exc:
        display_path = _display_user_path(manifest_file(source_root))
        summary = str(exc).split("\n\nFix with one of:", maxsplit=1)[0]
        logger.error(
            f"{summary}\n\n{USER_MANIFEST_INVALID.bind(path=display_path).sentence()}",
            symbol="error",
        )
        return 1
    except yaml.YAMLError as exc:
        display_path = _display_user_path(manifest_file(source_root))
        logger.error(
            f"Failed to parse {display_path}: {exc}. "
            f"{USER_MANIFEST_INVALID.bind(path=display_path).sentence()}",
            symbol="error",
        )
        return 1
    except InvalidManifestError as exc:
        logger.error(f"{exc}", symbol="error")
        return 1
    except OSError as exc:
        display_path = _display_user_path(manifest_file(source_root))
        logger.error(
            f"Failed to read {display_path}: {exc}. "
            f"{USER_MANIFEST_INVALID.bind(path=display_path).sentence()}",
            symbol="error",
        )
        return 1

    target_names = ", ".join(profile.name for profile in compile_targets)
    if declared_targets is None:
        provenance = target_names
        selection_source = "global default"
    else:
        declared_names = ", ".join(declared_targets)
        provenance = (
            declared_names
            if declared_names == target_names
            else f"{declared_names} -> {target_names}"
        )
        selection_source = _display_user_path(manifest_file(source_root))
    logger.verbose_detail(f"Global targets from {selection_source}: {provenance}")

    # After the manifest is validated: its own errors keep their framing.
    if not _dependency_policy_allows(logger, [source_root], user_scope=True):
        return 1

    results = compile_user_root_contexts(
        compile_targets,
        source_root,
        dry_run=dry_run,
        clean=clean,
        logger=None,
    )

    if not results:
        if declared_targets is not None:
            message = (
                f"Declared global targets ({target_names}) produce no user-scope "
                "root context output. No files changed."
            )
        else:
            message = (
                f"No user-scope targets produced output -- {USER_INSTRUCTIONS_MISSING.clause()}."
            )
        logger.info(message, symbol="info")
        return 0

    has_error = False
    written_count = 0
    would_write_count = 0
    unchanged_count = 0
    removed_count = 0
    for entry in results:
        status = entry.status
        tname = entry.target
        path = entry.path
        display_path = _display_user_path(path) if path is not None else None
        if status == "written":
            logger.success(f"{tname}: wrote {display_path}", symbol="check")
            written_count += 1
        elif status == "would-write":
            logger.info(f"{tname}: would write {display_path} (dry-run)", symbol="preview")
            would_write_count += 1
        elif status == "unchanged":
            logger.verbose_detail(f"{tname}: unchanged {display_path}")
            unchanged_count += 1
        elif status == "skipped-hand-authored":
            logger.info(f"{tname}: skipped (hand-authored) {display_path}", symbol="info")
        elif status == "skipped-no-instructions":
            logger.verbose_detail(f"{tname}: skipped (no global instructions)")
        elif status == "skipped-native-rules":
            logger.verbose_detail(f"{tname}: skipped (instructions already in native rules)")
        elif status == "skipped-env-reader":
            logger.info(
                f"{tname}: kept {display_path} because {COPILOT_CUSTOM_INSTRUCTIONS_DIRS} "
                "lists its directory, so Copilot CLI reads it.",
                symbol="info",
            )
        elif status == "skipped-redundant":
            logger.info(
                f"{tname}: retained redundant {display_path}. "
                "Run 'apm compile -g --clean --dry-run' to preview safe cleanup.",
                symbol="info",
            )
        elif status in {"skipped-modified", "skipped-symlink"}:
            reason = (
                "edited or unverifiable generated file"
                if status == "skipped-modified"
                else "symlink"
            )
            logger.warning(
                f"{tname}: kept {display_path} ({reason}); APM never overwrites or "
                "deletes it. Rename or remove it yourself if you no longer need it."
            )
        elif status in {"removed", "would-remove"}:
            removed_count += 1
            if status == "would-remove":
                logger.info(
                    f"{tname}: would remove redundant {display_path} (dry-run)", symbol="preview"
                )
            else:
                logger.success(f"{tname}: removed redundant {display_path}", symbol="check")
        elif status.startswith("error:"):
            logger.error(f"{tname}: {status[6:]}", symbol="error")
            has_error = True
        if entry.has_critical_security:
            has_error = True

    if not has_error:
        changed_count = written_count + would_write_count
        if changed_count:
            verb = "Would compile" if dry_run else "Compiled"
            message = f"{verb} {changed_count} user-scope root context file(s)"
            if unchanged_count:
                message += f"; {unchanged_count} unchanged"
            message += "."
            if dry_run:
                logger.info(message, symbol="preview")
            else:
                logger.success(message, symbol="check")
        elif not removed_count:
            logger.info("No user-scope root context files changed.", symbol="info")

    return 1 if has_error else 0


def _display_user_path(path: Path) -> str:
    """Render paths under HOME with a stable tilde prefix for CLI output.

    A link that resolves nowhere is named as itself: following a loop raises
    before Python 3.13, and a missing target is not the file kept (#7322).
    """
    from apm_cli.utils.user_link_policy import resolves_nowhere

    shown = path.parent.resolve() / path.name if resolves_nowhere(path) else path.resolve()
    try:
        rel = shown.relative_to(Path.home().resolve())
    except ValueError:
        return str(path)
    return f"~/{rel.as_posix()}"


def _fire_pre_compile(logger: CommandLogger, verbose: bool, source_root: Path) -> None:
    """Fire the ``pre-compile`` lifecycle event before sources are read.

    Trusted scripts on this event can generate primitives under ``.apm/``
    from the project's own toolchain, so compile reads what they wrote.
    Best-effort, like every lifecycle event: a failing script never stops
    the compile.
    """
    from ...core.lifecycle_scripts import build_runner_from_context, event_for_dependencies
    from ...models.apm_package import APMPackage

    manifest = manifest_file(source_root)
    if not manifest.exists():
        return
    project_root = str(source_root)
    runner = build_runner_from_context(
        logger=logger, verbose=verbose, project_root=project_root, events=("pre-compile",)
    )
    dependencies = []
    if runner.scripts_for_event("pre-compile"):
        try:
            dependencies = APMPackage.from_apm_yml(manifest).get_apm_dependencies()
        except (OSError, ValueError) as e:
            logger.verbose_detail(
                f"[i] pre-compile payload lists no packages: {type(e).__name__} reading apm.yml"
            )
    runner.fire(
        "pre-compile",
        event_for_dependencies(
            "pre-compile", dependencies, scope="project", working_directory=project_root
        ),
    )
    if runner.scripts_for_event("pre-compile"):
        from ...models.apm_package import invalidate_apm_yml_cache_entry

        # A script may have edited apm.yml: the recheck and the render read it again (#7468).
        invalidate_apm_yml_cache_entry(manifest)


def _pre_compile_then_validate(
    logger: CommandLogger, verbose: bool, source_root: Path | None, *, clean: bool, run: bool
) -> None:
    """When ``run``, fire pre-compile scripts, then check the project they may have populated.

    Under the lifecycle lock, right before rendering, the org dependency policy
    judges the current installed inventory again: a script or an install that
    finished while compile waited for the lock may have changed it.
    """
    if run and source_root is not None:
        _fire_pre_compile(logger, verbose, source_root)
        _validate_project(logger, source_root, allow_empty=clean)
    _enforce_dependency_policy(logger, [source_root or Path.cwd(), Path.cwd()])
    from .target_policy import recheck_target_policy

    if not recheck_target_policy(logger, source_root or Path.cwd()):
        sys.exit(1)  # compilation.target, judged again right before this render (#7468)


def _pre_compile_would_run(logger: CommandLogger, verbose: bool, source_root: Path) -> bool:
    """Whether the real compile would run a pre-compile script here: one the trust
    owner admits (trusted, not policy-suppressed); a dry run fires none (#7428)."""
    from ...core.lifecycle_scripts import build_runner_from_context

    if not manifest_file(source_root).exists():
        return False
    runner = build_runner_from_context(
        logger=logger, verbose=verbose, project_root=str(source_root), events=("pre-compile",)
    )
    return bool(runner.scripts_for_event("pre-compile"))


def _validate_project(
    logger: CommandLogger,
    source_root: Path,
    *,
    allow_empty: bool = False,
    previewed_scripts: Callable[[], bool] | None = None,
) -> None:
    """Check APM project exists and has content.

    Calls ``sys.exit(1)`` on fatal errors, under ``--dry-run`` too: a preview
    exits as the real compile would.  ``allow_empty`` lets
    ``compile --clean`` reach the compiler's APM-owned orphan cleanup;
    callers must keep validation and watch modes on the content-required path.
    *previewed_scripts* (a dry run of a compile that would fire pre-compile) says
    whether a trusted script would run first: then the content may come from it,
    so the preview prints that once and does not fail where the compile succeeds.
    """
    from ...compilation.constitution import find_constitution
    from ...core.scope import InstallScope, get_modules_dir

    if not manifest_file(source_root).exists():
        logger.error("Not an APM project - no apm.yml found")
        logger.progress(" To initialize an APM project, run:")
        logger.progress("   apm init")
        sys.exit(1)

    # Check if there are any instruction files to compile
    apm_modules_exists = (source_root / APM_MODULES_DIR).exists() or get_modules_dir(
        InstallScope.PROJECT
    ).exists()
    constitution_exists = find_constitution(source_root).exists()

    # Check if .apm directory has actual content
    apm_dir = source_root / APM_DIR
    local_apm_has_content = apm_dir.exists() and (
        any(apm_dir.rglob("*.instructions.md")) or any(apm_dir.rglob("*.agent.md"))
    )

    # If no primitive sources exist, check deeper to provide better feedback
    if not apm_modules_exists and not local_apm_has_content and not constitution_exists:
        if allow_empty:
            return
        if previewed_scripts is not None and previewed_scripts():
            logger.info(
                "No APM content yet: a trusted pre-compile script may generate it when "
                "compile runs (a dry run runs no scripts)."
            )
            return

        # Check if .apm directories exist but are empty
        has_empty_apm = (
            apm_dir.exists()
            and not any(apm_dir.rglob("*.instructions.md"))
            and not any(apm_dir.rglob("*.agent.md"))
        )

        if has_empty_apm:
            logger.error("No instruction files found in .apm/ directory")
            logger.progress(" To add instructions, create files like:")
            logger.progress("   .apm/instructions/coding-standards.instructions.md")
            logger.progress("   .apm/agents/backend-engineer.agent.md")
        else:
            logger.error("No APM content found to compile")
            logger.progress(" To get started:")
            logger.progress("   1. Install APM dependencies: apm install <owner>/<repo>")
            logger.progress("   2. Or create local instructions: mkdir -p .apm/instructions")
            logger.progress("   3. Then create .instructions.md or .agent.md files")
            root_contexts = ", ".join(catalog_root_context_markers())
            logger.progress(
                f" Hand-authored root context files ({root_contexts}) are never overwritten."
            )
            logger.progress(" To find local packages you can declare: apm init --discover")

        sys.exit(1)


def _rendered_dependencies(root: Path, *, user_scope: bool) -> list[tuple[str, Any]]:
    """``(key, DependencyReference)`` for every installed package compile renders from *root*."""
    from ...install.installed_dependencies import installed_dependency_subjects

    return [(s.key, s.ref) for s in installed_dependency_subjects(root, user_scope=user_scope)]


def _declared_across_roots(roots: list[Path], *, user_scope: bool) -> dict[str, Any]:
    """Declared dependencies of any root's manifest installed under any root's apm_modules.

    With ``--root`` the renderer reads the source manifest and the redirected
    installation together, so a package can be declared in one root and
    installed only in the other.
    """
    from ...core.scope import scope_manifest_path
    from ...models.apm_package import APMPackage

    found: dict[str, Any] = {}
    if len(roots) < 2:
        return found
    for root in roots:
        manifest = scope_manifest_path(root, user_scope=user_scope)
        if not manifest.is_file():
            continue
        try:
            declared = APMPackage.from_apm_yml(manifest).get_apm_dependencies()
        except ValueError:
            continue  # compile reports an invalid manifest itself
        for dep in declared:
            if dep.is_marketplace:
                continue  # resolves at install; the lock names it
            if any(dep.get_install_path(other / "apm_modules").is_dir() for other in roots):
                found.setdefault(dep.get_unique_key(), dep)
    return found


def _policy_subjects(roots: list[Path], *, user_scope: bool) -> dict[str, Any]:
    """Every installed package compile renders from *roots*, keyed by lock key."""
    unique_roots = list(dict.fromkeys(root.resolve() for root in roots))
    subjects = {
        key: ref
        for root in unique_roots
        for key, ref in _rendered_dependencies(root, user_scope=user_scope)
    }
    for key, ref in _declared_across_roots(unique_roots, user_scope=user_scope).items():
        subjects.setdefault(key, ref)  # the lock's effective source (replace:) wins
    return subjects


def _forget_compile_policy(logger: CommandLogger) -> None:
    """Start a new compilation: resolve the policy and report warnings afresh (watch mode)."""
    for name in ("_apm_compile_policy", "_apm_policy_warned"):
        if name in vars(logger):
            delattr(logger, name)


def _dependency_policy_allows(
    logger: CommandLogger, roots: list[Path], *, user_scope: bool = False
) -> bool:
    """Whether org policy lets compile render what is installed under *roots*.

    Compile renders installed dependency content (and the files it deployed)
    into agent context, so it applies the dependency check install, update
    and uninstall apply, routed through the trust policy owner so an unusable
    policy fails closed as install does. ``enforcement: warn`` reports and
    allows. Reports each denied package and the remediation when it refuses.
    A warning already reported to *logger* (this command) is not repeated.
    """
    from ...core.remediation import COMPILE_DEPENDENCY_DENIED
    from ...install.exec_gate import policy_denied_dependencies
    from .target_policy import compile_policy

    unique_roots = list(dict.fromkeys(root.resolve() for root in roots))
    subjects = _policy_subjects(unique_roots, user_scope=user_scope)
    if not subjects:
        return True
    # One resolution per command: the recheck under the lock re-reads the
    # inventory, not the policy (resolving reports its outcome once).
    resolved = compile_policy(logger, unique_roots[0], user_scope=user_scope)
    if resolved is None:
        return False
    policy = resolved[0]
    denied = policy_denied_dependencies(subjects.items(), policy) if policy is not None else {}
    enforcement = getattr(policy, "enforcement", "block")
    if not denied or enforcement == "off":
        return True
    blocking = enforcement != "warn"
    # The command judges twice (before and under its lock); warn once per package.
    warned = getattr(logger, "_apm_policy_warned", None)
    warned = warned if isinstance(warned, set) else set()
    for key, reason in sorted(denied.items()):
        message = f"{key}: {reason}"
        if blocking:
            logger.error(message)
        elif message not in warned:
            logger.warning(message)
            warned.add(message)
    if not blocking:
        logger._apm_policy_warned = warned
    if blocking:
        logger.refusal(
            "Compile blocked by org policy -- nothing was written. "
            f"{COMPILE_DEPENDENCY_DENIED.sentence()}"
        )
    return not blocking


def _enforce_dependency_policy(
    logger: CommandLogger, roots: list[Path], *, user_scope: bool = False
) -> None:
    """Exit 1 before anything is written when org policy refuses the compile."""
    if not _dependency_policy_allows(logger, roots, user_scope=user_scope):
        sys.exit(1)


def _run_validation_mode(logger: CommandLogger, verbose: bool, source_root: Path) -> None:
    """Run validation-only mode (``--validate`` flag).

    Discovers all primitives, validates them, and prints a structured
    summary.  Calls ``sys.exit(1)`` when validation errors are found.
    """
    logger.start("Validating APM context...", symbol="gear")
    clear_discovery_cache()
    perf_stats.reset()
    compiler = AgentsCompiler(".", source_dir=str(source_root))
    try:
        primitives = discover_primitives(str(source_root), report_failures=False)
    except Exception as e:
        logger.error(f"Failed to discover primitives: {e}")
        logger.progress(f" Error details: {type(e).__name__}")
        sys.exit(1)

    validation_errors = compiler.validate_primitives(primitives)
    # Only what compile would read can fail: it prunes excluded directories too.
    exclude = CompilationConfig.from_apm_yml(source_root).exclude
    compiled = (
        discover_primitives(str(source_root), exclude_patterns=exclude, report_failures=False)
        if exclude
        else primitives
    )
    unparsed = describe_parse_failures(compiled, source_root)
    if validation_errors:
        _display_validation_errors(validation_errors)
    for line in unparsed:
        logger.error(line)
    if validation_errors or unparsed:
        logger.error(f"Validation failed with {len(validation_errors) + len(unparsed)} errors")
        sys.exit(1)

    logger.success("All primitives validated successfully!")
    logger.progress(f"Validated {primitives.count()} primitives:")
    logger.progress(f"  * {len(primitives.chatmodes)} chatmodes")
    logger.progress(f"  * {len(primitives.instructions)} instructions")
    logger.progress(f"  * {len(primitives.contexts)} contexts")

    # Show MCP dependency validation count
    try:
        from ...models.apm_package import APMPackage

        apm_pkg = APMPackage.from_apm_yml(manifest_file(source_root))
        mcp_count = len(apm_pkg.get_mcp_dependencies())
        if mcp_count > 0:
            logger.progress(f"  * {mcp_count} MCP dependencies")
    except Exception:
        pass

    perf_stats.render_summary(logger, project_root=str(source_root))


def _run_watch_mode(
    logger: CommandLogger,
    target: str | list[str] | None,
    output: str,
    chatmode: str | None,
    no_links: bool,
    dry_run: bool,
    verbose: bool,
    clean: bool,
    source_root: Path | None = None,
) -> None:
    """Set up and run watch mode (``--watch`` flag).

    Resolves the effective compile target using the same logic as the
    one-shot path so that ``targets: [claude, cursor]`` in apm.yml does
    not silently regress on every recompile (#1345), then delegates to
    :func:`_watch_mode`.
    """
    if clean:
        logger.warning(f"--clean is ignored in watch mode; {COMPILED_OUTPUTS_ORPHANED.clause()}.")
    effective_target, _detection_reason, config_target = _resolve_effective_target(
        target, source_root=source_root
    )
    _watch_mode(
        output,
        chatmode,
        no_links,
        dry_run,
        verbose=verbose,
        effective_target=effective_target,
        target_label_user=target,
        target_label_config=config_target,
        cli_target=target,
        entry_logger=logger,
    )


def _report_distributed_dry_run_protection(
    logger: CommandLogger,
    stats: dict[str, object],
) -> None:
    """Report root files retained by a distributed dry run."""
    protected_count = int(stats.get("root_context_files_protected", 0))
    if not protected_count:
        return
    noun = "file" if protected_count == 1 else "files"
    logger.progress(
        f"Would retain {protected_count} hand-authored context {noun}; "
        "no protected files would be generated.",
        symbol="info",
    )


def _report_distributed_live_success(
    logger: CommandLogger,
    stats: dict[str, object],
    warnings: list[str],
    files_written: int,
    agents_generated: int,
) -> None:
    """Report generated, retained, and skipped distributed outputs."""
    nested_skips = max(
        int(stats.get("nested_git_placements_skipped", 0) or 0),
        sum(
            "Skipping AGENTS.md at " in warning and ": nested Git repository " in warning
            for warning in warnings
        ),
    )
    protected_count = int(stats.get("root_context_files_protected", 0) or 0)
    output_noun = "file" if files_written == 1 else "files"
    if nested_skips:
        generated_noun = "file" if agents_generated == 1 else "files"
        skipped_noun = "placement" if nested_skips == 1 else "placements"
        protected_note = ""
        if protected_count:
            protected_noun = "file" if protected_count == 1 else "files"
            protected_note = f"; retained {protected_count} hand-authored context {protected_noun}"
        logger.success(
            f"Compiled {files_written} output {output_noun} "
            f"({agents_generated} AGENTS.md {generated_noun}){protected_note}; "
            f"skipped {nested_skips} nested Git repository {skipped_noun}.",
            symbol="check",
        )
    elif protected_count:
        protected_noun = "file" if protected_count == 1 else "files"
        logger.success(
            f"Generated {files_written} output {output_noun}; "
            f"retained {protected_count} hand-authored context {protected_noun}.",
            symbol="check",
        )
    else:
        logger.success("Compilation completed successfully!", symbol="check")


def _report_compile_warnings(logger: CommandLogger, warnings: list[str]) -> None:
    """Print compile warnings; a hand-written AGENTS.md notice is one ``[i]`` (#6981)."""
    from ...compilation.root_context_protection import is_agents_md_protection_note

    for note in (w for w in warnings if is_agents_md_protection_note(w)):
        logger.progress(note, symbol="info")
    real = [w for w in warnings if not is_agents_md_protection_note(w)]
    if real:
        logger.warning(f"Compilation completed with {len(real)} warning(s):")
        for warning in real:
            logger.warning(f"  {warning}")


def _report_protected_no_write(
    logger: CommandLogger,
    stats: dict[str, object],
    warnings: list[str],
) -> None:
    """Report a distributed run where every root output was retained."""
    protected_count = int(stats["root_context_files_protected"])
    protected_noun = "file" if protected_count == 1 else "files"
    nested_skips = max(
        int(stats.get("nested_git_placements_skipped", 0) or 0),
        sum(
            "Skipping AGENTS.md at " in warning and ": nested Git repository " in warning
            for warning in warnings
        ),
    )
    skipped_note = ""
    if nested_skips:
        skipped_noun = "placement" if nested_skips == 1 else "placements"
        skipped_note = f" skipped {nested_skips} nested Git repository {skipped_noun};"
    logger.progress(
        f"Retained {protected_count} hand-authored context {protected_noun};"
        f"{skipped_note} no files generated.",
        symbol="info",
    )


def _coerce_provenance_targets(value: object) -> list[str]:
    """Return the user-facing target names shown on the provenance line."""
    if value is None:
        return []
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    if isinstance(value, list):
        return [str(t) for t in value]
    if isinstance(value, frozenset):
        return sorted(value)
    return []


def _report_target_without_compile_output(
    logger: CommandLogger, effective_target: CompileTargetType
) -> bool:
    """Report the no-op for a target without root-context output.

    Returns True when *effective_target* compiles nothing, so the caller
    stops before running the compiler. Experimental targets whose flag is
    off also get the canonical enable hint.
    """
    from ...core.target_detection import target_without_compile_output
    from ...install.target_hints import emit_disabled_experimental_target_hint

    capability = target_without_compile_output(effective_target)
    if capability is None:
        return False
    emit_disabled_experimental_target_hint(capability.name, (), logger, create_config=False)
    logger.progress(
        f"{capability.name} has no compile outputs -- skipping. "
        f"{TARGET_NOT_DEPLOYED.bind(target=capability.name).sentence()}",
        symbol="info",
    )
    return True


def _manifest_target(root: Path):
    """apm.yml's team target selection, or ``None`` without a manifest."""
    from ...models.apm_package import APMPackage, package_target_selection

    manifest = manifest_file(root)
    return (
        package_target_selection(APMPackage.from_apm_yml(manifest)) if manifest.exists() else None
    )


def _split_before_scripts(
    target, source_root: Path | None, logger, single_agents: bool = False
) -> tuple[str, ...] | None:
    """The personal harnesses apm.yml selects before the pre-compile scripts run, less
    those the command's entry policy check withheld, or ``None`` without a manifest yet
    (#7520): a later recheck that no longer sees one as personal never clears it."""
    from ...compilation.personal_instructions import personal_harnesses
    from .target_policy import withheld_personal

    root = (source_root or Path(".")).resolve()
    if not manifest_file(root).exists():
        return None
    withheld = withheld_personal(logger)
    names = personal_harnesses(root, target, single_agents)
    return tuple(name for name in names if name not in withheld)


def _team_compile_target(target, root: Path) -> tuple[object, bool]:
    """``(target for the shared compiler, personal only)``: where compile has personal
    harnesses, a ``--target`` beyond the team's ``targets:`` is deployed for you only,
    so it never reaches the team files."""
    from ...compilation.personal_instructions import compile_team_split, personal_compile_applies

    if not personal_compile_applies(root):
        return target, False
    split = compile_team_split(root, target)
    if split is None or split.mode == "legacy" or not split.outside:
        return target, False
    if not split.team:
        return target, True
    return list(split.team), False


@serialized_lifecycle_unless("dry_run")
def _compile_personal_instructions(
    target,
    dry_run: bool,
    source_root: Path | None,
    *,
    redirected: bool,
    local_only: bool,
    no_links: bool = False,
    with_constitution: bool = True,
    prepare=None,
    logger: CommandLogger | None = None,
    single_agents: bool = False,
    personal_before_scripts: tuple[str, ...] | None = None,
    notices: UnreadNotices | None = None,
) -> None:
    """The team's instructions for your personal harnesses, after the team compile (#6672).

    *prepare* runs first under the same lock: the pre-compile scripts and project
    check, when no team compile ran them (a personal-only ``--target``). *personal_before_scripts* is the
    personal harnesses taken before those scripts ran: a script that edits ``targets:``
    does not change them, as on main (#7520); the policy still judges the edited apm.yml
    before this render.
    """
    from ...compilation.personal_instructions import (
        compile_personal_instructions,
        personal_harnesses,
    )

    if prepare is not None:
        prepare()
    root = (source_root or Path(".")).resolve()
    if not manifest_file(root).exists():
        return
    from .target_policy import recheck_target_policy, withheld_personal

    if logger is not None and not recheck_target_policy(logger, root):
        sys.exit(1)  # compilation.target, judged again right before this render (#7468)
    config = CompilationConfig.from_apm_yml(root)
    harnesses = personal_before_scripts
    if harnesses is None:
        harnesses = personal_harnesses(root, target, single_agents)
    withheld = withheld_personal(logger)
    harnesses = tuple(name for name in harnesses if name not in withheld)
    compile_personal_instructions(
        root,
        target,
        dry_run=dry_run,
        info=lambda message: _rich_info(message, symbol="info"),
        warn=lambda message: _rich_warning(message, symbol="warning"),
        redirected=redirected,
        local_only=local_only,
        exclude=config.exclude or (),
        resolve_links=config.resolve_links and not no_links,
        with_constitution=with_constitution,
        harnesses=harnesses,
        notices=notices,
    )


def _compile_provenance(
    detection_reason: str, target, config_target, effective_target, root: Path
) -> tuple[list[str], str]:
    """The targets and source the ``[i] Targets:`` line names, as the user wrote them."""
    if detection_reason == "explicit --target flag":
        _provenance_targets = _coerce_provenance_targets(target)
        _provenance_source = "--target flag"
    elif detection_reason == "apm.yml target":
        _provenance_targets = _coerce_provenance_targets(config_target)
        _provenance_source = "apm.yml"
    elif detection_reason == CONFIG_TARGET_SOURCE:
        from .target_policy import saved_target_selection

        _provenance_targets = _coerce_provenance_targets(saved_target_selection(root))
        _provenance_source = CONFIG_TARGET_SOURCE
    elif detection_reason in (INFERRED_TEAM_REASON, UNKNOWN_TEAM_REASON):
        from ...compilation.root_context_protection import team_target_names

        _provenance_targets = list(team_target_names(root) or ["agents"])
        _provenance_source = detection_reason
    else:
        if isinstance(effective_target, frozenset):
            _provenance_targets = sorted(effective_target)
        elif isinstance(effective_target, str):
            _provenance_targets = [effective_target]
        else:
            _provenance_targets = []
        _provenance_source = f"auto-detect ({detection_reason})"
    return _provenance_targets, _provenance_source


@serialized_lifecycle_unless("dry_run")
@lockfile_writer(LockfileWriter.COMPILE)
def _run_compilation(
    logger: CommandLogger,
    target: str | list[str] | None,
    output: str,
    dry_run: bool,
    no_links: bool,
    chatmode: str | None,
    with_constitution: bool,
    single_agents: bool,
    verbose: bool,
    local_only: bool,
    clean: bool,
    no_dedup: bool,
    source_root: Path | None = None,
    *,
    run_scripts: bool = False,
    notices: UnreadNotices | None = None,
) -> None:
    """Main compilation flow: target resolution, config, compile, and output.

    With ``run_scripts``, the ``pre-compile`` lifecycle event fires first and
    the project check follows it, both under this function's lifecycle lock,
    so what the scripts generate is what compile reads.

    Handles both distributed (default) and single-file (``--single-agents``)
    strategies, emits the canonical target-provenance line, runs the
    compiler, reports results, and hard-fails on critical security findings.
    Compile reconciles apm.lock.yaml, so like every lockfile writer it refuses
    a lockfile it may not rewrite before it changes anything.
    """
    if not dry_run:
        from ...deps.lockfile_generator import require_current_cli

        require_current_cli(Path.cwd(), command="apm compile")
    _pre_compile_then_validate(logger, verbose, source_root, clean=clean, run=run_scripts)
    from ...core.target_detection import (
        REASON_NO_TARGET_FOLDER,
        ResolvedTargets,
        format_provenance,
        get_target_description,
    )

    logger.start("Starting context compilation...", symbol="cogs")

    _src = source_root or Path(".")
    report_staged_hash_drift(logger, _src)

    # Resolve effective target using the shared helper (mirrors watch-mode path).
    effective_target, detection_reason, config_target = _resolve_effective_target(
        target, source_root=_src
    )

    # Emit canonical provenance line BEFORE compilation -- mirrors
    # `apm install` so users see the same `[i] Targets: ...
    # (source: ...)` line on both surfaces.  Use the user-facing
    # source values (target / config_target) NOT the compiler-family
    # expansion in effective_target -- install shows the schema names
    # the user wrote (e.g. "copilot"), so compile must too, otherwise
    # parity drifts (compile would print "agents, vscode" for the
    # same input).
    _provenance_targets, _provenance_source = _compile_provenance(
        detection_reason, target, config_target, effective_target, _src
    )

    if _provenance_targets:
        _rich_info(
            format_provenance(
                ResolvedTargets(
                    targets=sorted(set(_provenance_targets)),
                    source=_provenance_source,
                    auto_create=True,
                )
            ),
            symbol="info",
        )

    if _report_target_without_compile_output(logger, effective_target):
        return

    # Build config with distributed compilation flags (Task 7)
    config = CompilationConfig.from_apm_yml(
        output_path=output if output != AGENTS_MD_FILENAME else None,
        chatmode=chatmode,
        resolve_links=not no_links if no_links else None,
        dry_run=dry_run,
        single_agents=single_agents,
        trace=verbose,
        local_only=local_only,
        debug=verbose,
        clean_orphaned=clean,
        target=effective_target,
        no_dedup=no_dedup,
    )
    config.with_constitution = with_constitution

    # Show target-aware progress message for the chosen strategy.
    if config.strategy == "distributed" and not single_agents:
        if isinstance(effective_target, frozenset):
            # Multi-target compile (from CLI `--target a,b` OR apm.yml
            # `target: [a, b]`): show what the compiler will produce.
            if isinstance(target, list):
                _target_label = f"--target {','.join(target)}"
            elif isinstance(config_target, list):
                _target_label = f"apm.yml target: [{', '.join(config_target)}]"
            else:
                _target_label = "multi-target"
            from ...core.target_detection import (
                should_compile_claude_md,
                should_compile_gemini_md,
            )

            _parts = []
            if should_compile_agents_md(effective_target):
                _parts.append("AGENTS.md")
            if should_compile_claude_md(effective_target):
                _parts.append("CLAUDE.md")
            if should_compile_gemini_md(effective_target):
                _parts.append("GEMINI.md")
            logger.progress(f"Compiling for {' + '.join(_parts)} ({_target_label})")
        elif (
            isinstance(effective_target, str)
            and effective_target == "vscode"
            and detection_reason == REASON_NO_TARGET_FOLDER
        ):
            logger.progress(f"Compiling for AGENTS.md only ({detection_reason})")
            logger.progress(
                " Create .github/, .claude/, .codex/, .opencode/ or .cursor/ folder for full integration",
                symbol="light_bulb",
            )
        else:
            description = get_target_description(effective_target)
            logger.progress(f"Compiling for {description} - {detection_reason}")

        if dry_run:
            logger.dry_run_notice("showing placement without writing files")
        if verbose:
            logger.verbose_detail("Verbose mode: showing source attribution and optimizer analysis")
    else:
        logger.progress("Using single-file compilation (legacy mode)", symbol="page")

    # Perform compilation
    clear_discovery_cache()
    perf_stats.reset()
    compiler = AgentsCompiler(".", source_dir=str(_src))
    result = compiler.compile(config, logger=logger, notices=notices)
    compile_has_critical = result.has_critical_security

    if result.success:
        # Handle different compilation modes
        if (config.strategy == "distributed" and not single_agents) or not should_compile_agents_md(
            effective_target
        ):
            # Distributed compilation results - output already shown by professional formatter
            # Just show final success message
            if dry_run:
                _report_distributed_dry_run_protection(logger, result.stats)
            else:
                # Defense-in-depth (#820): don't claim "completed
                # successfully" when zero files were emitted.  With
                # parse_target_field as the upstream gatekeeper this is
                # unreachable in normal flow, but silent zero-effect
                # success is the worst-case package-manager DX.
                #
                agents_generated = int(
                    result.stats.get(
                        "agents_files_generated",
                        result.stats.get("agents_files_written", 0),
                    )
                    or 0
                )
                _files_written = agents_generated + sum(
                    int(result.stats.get(key, 0) or 0)
                    for key in (
                        "claude_files_written",
                        "gemini_files_written",
                        "copilot_root_instructions_written",
                    )
                )
                if _files_written > 0:
                    _report_distributed_live_success(
                        logger,
                        result.stats,
                        result.warnings,
                        _files_written,
                        agents_generated,
                    )
                elif result.stats.get("root_context_files_protected"):
                    _report_protected_no_write(logger, result.stats, result.warnings)
                elif clean and result.stats.get("claude_empty_due_to_no_primitives"):
                    # The compiler already reported the expected cleanup outcome.
                    pass
                elif result.stats.get("claude_native_rules_only"):
                    # Claude reads .claude/rules/ directly; nothing to warn about (#3994).
                    pass
                elif result.stats.get("agents_md_suppressed_by_dedup"):
                    # The compiler already explained the deduplicated AGENTS.md skip (#4209).
                    pass
                elif result.stats.get("primitives_found") == 0:
                    # Nothing to compile is not a misconfigured target (#3994).
                    logger.progress("No instructions to compile -- nothing written.", symbol="info")
                else:
                    # Zero-output compile is the silent-success failure
                    # mode #820 guards against.  Don't claim success;
                    # surface what the user can act on.  The cause is
                    # usually one of: target dirs not present (auto-
                    # detect found nothing), explicit target rejected
                    # by policy, or no primitives in the project.
                    logger.warning(
                        "Compilation completed but produced no output "
                        "files. Check that target directories exist "
                        "(e.g. .github/, .claude/) or set 'targets:' "
                        "in apm.yml / pass --target explicitly."
                    )

        else:
            # Traditional single-file compilation - keep existing logic
            # Perform initial compilation in dry-run to get generated body (without constitution)
            intermediate_config = dataclasses.replace(
                config,
                dry_run=True,
                strategy="single-file",
            )
            intermediate_result = compiler.compile(
                intermediate_config,
                root_outputs=frozenset({"agents"}),
            )

            if intermediate_result.success:
                agents_write_blocked = bool(
                    intermediate_result.stats.get("agents_root_context_write_blocked", 0)
                )
                # Perform constitution injection / preservation
                output_path = Path(config.output_path)
                if agents_write_blocked:
                    final_content = intermediate_result.content
                    c_status, c_hash = "NOT APPLIED", None
                else:
                    from ...compilation.injector import ConstitutionInjector

                    injector = ConstitutionInjector(base_dir=".")
                    final_content, c_status, c_hash = injector.inject(
                        intermediate_result.content,
                        with_constitution=config.with_constitution,
                        output_path=output_path,
                    )

                if not dry_run and not agents_write_blocked:
                    # Only rewrite when content materially changes (creation, update, missing constitution case)
                    if c_status in ("CREATED", "UPDATED", "MISSING"):
                        # Defense-in-depth: scan compiled output before writing
                        from ...security.gate import WARN_POLICY, SecurityGate

                        verdict = SecurityGate.scan_text(
                            final_content, str(output_path), policy=WARN_POLICY
                        )
                        if verdict.has_findings:
                            actionable = verdict.critical_count + verdict.warning_count
                            if verdict.has_critical:
                                compile_has_critical = True
                            if actionable:
                                logger.warning(
                                    f"Compiled output contains {actionable} hidden character(s) "
                                    f"-- run 'apm audit --file {output_path}' to inspect"
                                )
                        try:
                            # Honour managed_section mode (issue #1764).
                            if config.agents_md_mode == "managed_section":
                                compiler._write_output_file_with_config(
                                    str(output_path), final_content, config
                                )
                                if compiler.errors:
                                    raise OSError(compiler.errors[-1])
                            else:
                                from ...compilation.output_writer import CompiledOutputWriter

                                CompiledOutputWriter(compiler.base_dir).write(
                                    output_path, final_content
                                )
                            from ...compilation.claude_agents_md import refresh_compiled_digest

                            refresh_compiled_digest(
                                compiler.base_dir, compiler.base_dir / output_path
                            )
                        except (OSError, ValueError) as e:
                            logger.error(f"Failed to write final AGENTS.md: {e}")
                            sys.exit(1)
                    else:
                        logger.progress(
                            "No changes detected; preserving existing AGENTS.md for idempotency"
                        )

                # Report success at the top
                if agents_write_blocked:
                    action = "would be retained" if dry_run else "retained"
                    logger.progress(
                        f"AGENTS.md not generated -- protected hand-authored root file {action}",
                        symbol="info",
                    )
                elif dry_run:
                    logger.success(
                        "Context compilation completed successfully (dry run)",
                        symbol="check",
                    )
                else:
                    logger.success(
                        f"Context compiled successfully to {output_path}",
                    )

                stats = (
                    intermediate_result.stats
                )  # timestamp removed; stats remain version + counts

                # Add spacing before summary table
                _rich_blank_line()

                _display_single_file_summary(
                    stats,
                    c_status,
                    c_hash,
                    output_path,
                    dry_run,
                    write_blocked=agents_write_blocked,
                )

                if dry_run and not agents_write_blocked:
                    preview = final_content[:500] + ("..." if len(final_content) > 500 else "")
                    _rich_panel(preview, title=" Generated Content Preview", style="cyan")
                elif not agents_write_blocked:
                    _display_next_steps(output)

    # Display warnings for all compilation modes
    _report_compile_warnings(logger, result.warnings)

    if result.errors:
        logger.error(f"Compilation failed with {len(result.errors)} errors:")
        for error in result.errors:
            logger.error(f"  {error}")
        sys.exit(1)

    # Check for orphaned packages after successful compilation
    try:
        orphaned_packages = _check_orphaned_packages()
        if orphaned_packages:
            _rich_blank_line()
            logger.warning(
                f"Found {len(orphaned_packages)} orphaned package(s) that were included in compilation:"
            )
            for pkg in orphaned_packages:
                logger.progress(f"  * {pkg}")
            logger.progress(f" {ORPHANED_PACKAGES_PRUNE.sentence()}")
    except Exception:
        pass  # Continue if orphan check fails

    # Hard-fail when critical security findings were detected in compiled
    # output. Consistent with apm install and apm unpack behavior.
    if compile_has_critical:
        logger.error(
            "Compiled output contains critical hidden characters"
            " -- run 'apm audit' to inspect, 'apm audit --strip' to clean"
        )
        perf_stats.render_summary(logger, project_root=str(_src))
        sys.exit(1)

    if result.success and not dry_run:
        from ...install.manifest_reconcile import reconcile_project_deployed_state
        from ...utils.diagnostics import DiagnosticCollector

        reconciled = DiagnosticCollector(verbose=verbose)
        reconcile_project_deployed_state(
            Path(_src).resolve(),
            explicit_target=target,
            deploy_root=Path(".").resolve(),
            lock_root=Path(".").resolve(),
            diagnostics=reconciled,
        )
        reconciled.render_summary()

    perf_stats.render_summary(logger, project_root=str(_src))


@click.command(help="Compile APM context into distributed AGENTS.md files")
@click.option(
    "--output",
    "-o",
    default=AGENTS_MD_FILENAME,
    help="Output file path (for single-file mode)",
)
@click.option(
    "--target",
    "-t",
    type=TargetParamType(preserve_tokens=True),
    multiple=True,
    callback=merge_repeated_target_option,
    default=None,
    help=f"Target platform (comma-separated). {target_help_fragment('compile')} "
    "'antigravity' (alias 'agy') deploys to .agents/ and is explicit-only -- not part of 'all'. "
    f"{target_all_exclusion_help()}; "
    "combine explicit-only targets when needed.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help=(
        "Preview compilation without writing files or running pre-compile scripts "
        "(shows placement decisions)"
    ),
)
@click.option("--no-links", is_flag=True, help="Skip markdown link resolution")
@click.option("--chatmode", help="Chatmode to prepend to AGENTS.md files")
@click.option("--watch", is_flag=True, help="Auto-regenerate on changes")
@click.option("--validate", is_flag=True, help="Validate primitives without compiling")
@click.option(
    "--with-constitution/--no-constitution",
    default=True,
    show_default=True,
    help="Include Spec Kit constitution block at top if memory/constitution.md present",
)
# Distributed compilation options (Task 7)
@click.option(
    "--single-agents",
    is_flag=True,
    help="Force single-file compilation (legacy mode)",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    help="Show detailed source attribution and optimizer analysis",
)
@click.option(
    "--local-only",
    is_flag=True,
    help="Ignore dependencies, compile only local primitives",
)
@click.option(
    "--clean",
    is_flag=True,
    help=(
        "Remove orphaned output files (AGENTS.md, CLAUDE.md) no longer generated. "
        "With --global, remove an unchanged redundant generated Claude root. "
        "Hand-authored files are never deleted; use --dry-run to preview removals."
    ),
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
@click.option(
    "--all",
    "compile_all",
    is_flag=True,
    default=False,
    help="Compile for all canonical targets. Equivalent to --target all.",
)
@click.option(
    "--force-instructions/--no-force-instructions",
    "no_dedup",
    default=False,
    help=(
        "Include instructions in AGENTS.md even when .claude/rules/ or "
        ".github/instructions/ already deliver them, in .github/copilot-instructions.md even when the "
        "matching .github/instructions/ file is deployed, or in .agents/rules/ "
        "for Antigravity. Overrides the "
        "default deduplication that normally omits these sections to avoid "
        "duplicate context. Affects the Claude, Copilot, and Antigravity "
        "deduplication paths. Alias: --no-dedup."
    ),
)
@click.option(
    "--no-dedup",
    "no_dedup",
    is_flag=True,
    default=False,
    help="Alias for --force-instructions.",
    hidden=True,
)
@click.option(
    "--root",
    "root",
    type=click.Path(file_okay=False, resolve_path=True),
    default=None,
    metavar="DIR",
    help=(
        "Write AGENTS.md / CLAUDE.md outputs under DIR instead of $PWD; "
        "sources (apm.yml, .apm/, project tree for placement scoring) "
        "continue resolving from $PWD. Pairs with 'apm install --root' "
        "for scratch-dir verification. Cannot be combined with --watch. "
        "Pre-compile lifecycle scripts do not run."
    ),
)
@click.option(
    "--check",
    "check",
    is_flag=True,
    default=False,
    help=(
        "Exit non-zero when the APM-owned AGENTS.md content is out of date with "
        "its sources; writes nothing (like 'uv lock --check'). Hand-written text "
        "is never judged."
    ),
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help=(
        "Compile user-scope root context files (~/.claude/CLAUDE.md, etc.) "
        "from the APM user home, using its manifest targets or every "
        "supported target when undeclared. Cannot be combined with project-scoped "
        "output flags such as --target, --all, --watch, --root, or --output; "
        "use with --dry-run to preview changes."
    ),
)
@click.pass_context
def compile(  # noqa: PLR0913 -- Click handler
    ctx,
    output,
    target,
    dry_run,
    no_links,
    chatmode,
    watch,
    validate,
    with_constitution,
    single_agents,
    verbose,
    local_only,
    clean,
    legacy_skill_paths,
    compile_all,
    no_dedup,
    root,
    global_,
    check,
):
    """Compile APM context into distributed AGENTS.md files.

    By default, uses distributed compilation to generate multiple focused AGENTS.md
    files across your directory structure following the Minimal Context Principle.

    Use --global / -g to compile user-scope root context files from globally
    installed packages.

    Use --single-agents for traditional single-file compilation when needed.

    Target platforms:
    * vscode/agents: Generates AGENTS.md + .github/ structure (VSCode/GitHub Copilot)
    * claude: Generates CLAUDE.md + .claude/ structure (Claude Code)
    * all: Generates both targets (default)

    Advanced options:
    * --dry-run: Preview compilation without writing files (shows placement decisions)
    * --verbose: Show detailed source attribution and optimizer analysis
    * --local-only: Ignore dependencies, compile only local .apm/ primitives
    * --clean: Remove orphaned AGENTS.md files no longer generated; for
      --target claude, also removes a stale APM-generated CLAUDE.md when
      deduplication suppresses CLAUDE.md generation entirely (instructions
      already in .claude/rules/ with no constitution or other keep-alive).
      Hand-authored files are never deleted. Combine with --dry-run to
      preview removals before they happen.
      With --global, only an unchanged generated Claude root fully covered
      by matching user rules is removed; edited roots are retained.
    """
    logger = CommandLogger("compile", verbose=verbose, dry_run=dry_run)
    from ...install.checkout_listing import share_checkout_listing

    share_checkout_listing()  # each git ls-files question asked once per compile (#7446)

    if check:
        from .check import refused_with_check, run_check

        flags = {
            "--global": global_,
            "--root": root,
            "--target": target,
            "--all": compile_all,
            "--dry-run": dry_run,
            "--watch": watch,
            "--clean": clean,
            "--output": output != AGENTS_MD_FILENAME,
        }
        if refused := refused_with_check(flags):
            logger.error(refused)
            sys.exit(2)
        sys.exit(run_check(logger, Path.cwd()))

    # --all flag: equivalent to --target all, with deprecation path
    if compile_all:
        if target is not None:
            logger.error("Cannot use --all together with --target")
            sys.exit(2)
        target = "all"
    elif (isinstance(target, str) and target == "all") or (
        isinstance(target, list) and "all" in target
    ):
        # Surface deprecation through the same UX channel as other
        # warnings so users actually see it (convergence item 9).
        # warnings.warn(DeprecationWarning) is invisible by default in
        # CLI output and would only ever fire for downstream library
        # consumers running with -W default, which we have none of.
        logger.warning(deprecation_message("compile-target-all"))

    # --global: compile user-scope root context files from ~/.apm/apm_modules.
    # Must be checked before --watch / --root guards so we return early.
    if global_:
        from click.core import ParameterSource

        from ...integration.targets import user_scope_link_policy

        ctx.with_resource(user_scope_link_policy(True))

        allowed_with_global = {"global_", "dry_run", "verbose", "clean"}
        flag_names = {
            "chatmode": "--chatmode",
            "clean": "--clean",
            "compile_all": "--all",
            "legacy_skill_paths": "--legacy-skill-paths",
            "local_only": "--local-only",
            "no_dedup": "--force-instructions/--no-force-instructions",
            "no_links": "--no-links",
            "output": "--output",
            "root": "--root",
            "single_agents": "--single-agents",
            "target": "--target",
            "validate": "--validate",
            "verbose": "--verbose",
            "watch": "--watch",
            "with_constitution": "--with-constitution/--no-constitution",
        }
        for name in sorted(set(ctx.params) - allowed_with_global):
            if ctx.get_parameter_source(name) is ParameterSource.DEFAULT:
                continue
            flag = flag_names.get(name, f"--{name.replace('_', '-')}")
            raise click.UsageError(f"--global is not valid with {flag}")
        rc = _handle_global_flag(dry_run=dry_run, logger=logger, clean=clean)
        if rc != 0:
            ctx.exit(rc)
        return

    # --root + --watch is rejected: ``_watch_mode`` uses bare-relative
    # paths (``Path(APM_DIR)``, ``AgentsCompiler(".")``) and the watch
    # loop would scan the deploy root rather than the source tree. The
    # flag combination has no real use case -- watch is interactive
    # development; --root is for CI scratch-dir verification.
    if root and watch:
        raise click.UsageError("--root is not valid with --watch")

    # --root: see apm_cli.install.root_redirect.compile_root_redirect.
    # Bracket the handler so writes land under *root* while sources keep
    # resolving from the captured original $PWD via the source-root
    # override. ``--dry-run`` is threaded through so the context manager
    # skips the ``mkdir`` side-effect on previews. The manager is entered
    # manually (rather than via ``with``) so the existing top-level
    # try/except below does not need a 300-line re-indent; the matching
    # ``finally`` at the end of the handler restores cwd + clears the
    # override on every exit path (return, sys.exit, exception).
    from ...core.scope import InstallScope, get_source_root
    from ...install.root_redirect import compile_root_redirect

    _root_redirect = compile_root_redirect(root, dry_run=dry_run)
    _root_redirect.__enter__()
    try:
        # Source root: where apm.yml, .apm/, and the project tree are read
        # from. Equals $PWD unless --root redirects writes elsewhere.
        source_root = get_source_root(InstallScope.PROJECT)
        # Advisory only: a committed deployed file whose apm_modules link
        # target is missing needs apm install (#3143); exit codes are unchanged.
        from ...compilation.link_resolver import warn_missing_module_links

        warn_missing_module_links(source_root, logger)

        # pre-compile scripts run inside _run_compilation, which checks the
        # project after them so a first compile finds what they generate.
        # --validate, --watch and --dry-run run no scripts, and neither does
        # --root, which promises to write only under its directory.
        run_scripts = not validate and not watch and not dry_run and not root
        if not run_scripts:
            _validate_project(
                logger,
                source_root,
                allow_empty=clean and not validate and not watch,
                # The compile this previews fires pre-compile first (#7428).
                previewed_scripts=(
                    (lambda: _pre_compile_would_run(logger, verbose, source_root))
                    if dry_run and not validate and not watch and not root
                    else None
                ),
            )

        if validate:
            _run_validation_mode(logger, verbose, source_root)
            return

        # --root installs under the redirected cwd; judge both roots.
        _enforce_dependency_policy(logger, [source_root, Path.cwd()])
        from .target_policy import compile_target_policy_allows

        if not compile_target_policy_allows(
            logger, target, source_root, single_agents=single_agents
        ):
            sys.exit(1)  # compilation.target, judged as install judges it (#7438)

        if watch:
            if _team_compile_target(target, source_root) != (target, False):
                raise click.UsageError(
                    "--watch compiles the team's targets only: --target names a harness "
                    "outside 'targets:' in apm.yml, whose personal file watch does not write"
                )
            _run_watch_mode(
                logger,
                target,
                output,
                chatmode,
                no_links,
                dry_run,
                verbose,
                clean,
                source_root=source_root,
            )
            return

        # One lifecycle lock spans the split and both phases (the inner phases
        # re-enter it), so a concurrent `targets` change cannot land between them.
        with nullcontext() if dry_run else lifecycle_operation():
            team_target, personal_only = _team_compile_target(target, source_root)
            personal_before_scripts = _split_before_scripts(
                target, source_root, logger, single_agents
            )
            notices = UnreadNotices(logger)  # one line per dependency, whoever reads it first
            if not personal_only:
                _run_compilation(
                    logger,
                    team_target,
                    output,
                    dry_run,
                    no_links,
                    chatmode,
                    with_constitution,
                    single_agents,
                    verbose,
                    local_only,
                    clean,
                    no_dedup,
                    source_root=source_root,
                    run_scripts=run_scripts,
                    notices=notices,
                )
            prepare = None
            if personal_only and run_scripts:

                def prepare() -> None:
                    _pre_compile_then_validate(logger, verbose, source_root, clean=clean, run=True)

            if target is None and _manifest_target(source_root or Path(".")) == []:
                # targets: []: a plain compile writes the team's AGENTS.md only; your
                # personal file is `apm compile --target <harness>`'s (#6981 part 2).
                return
            _compile_personal_instructions(
                target,
                dry_run,
                source_root,
                redirected=bool(root),
                local_only=local_only,
                no_links=no_links,
                with_constitution=with_constitution,
                prepare=prepare,
                logger=logger,
                single_agents=single_agents,
                personal_before_scripts=personal_before_scripts,
                notices=notices,
            )

    except ImportError as e:
        logger.error(f"Compilation module not available: {e}")
        logger.progress("This might be a development environment issue.")
        sys.exit(1)
    except click.ClickException:
        raise
    except Exception as e:
        logger.error(f"Error during compilation: {e}")
        sys.exit(1)
    finally:
        # Restore cwd + clear the source-root override regardless of how
        # the handler exits (return, sys.exit -> SystemExit, exception).
        _root_redirect.__exit__(None, None, None)
