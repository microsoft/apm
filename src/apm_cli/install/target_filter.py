"""Consumer dependency target filtering for install integration."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import HOOK_RECONCILE_INCOMPLETE
from apm_cli.models.apm_package import canonical_package_targets

if TYPE_CHECKING:
    from apm_cli.core.command_logger import InstallLogger
    from apm_cli.integration.targets import TargetProfile

    from ..utils.diagnostics import DiagnosticCollector


@dataclass(frozen=True)
class EffectivePackageTargets:
    """One restriction-only projection of every target authorization input."""

    targets: tuple[TargetProfile, ...]
    excluded_targets: tuple[TargetProfile, ...]
    consumer_allowed_targets: frozenset[str]
    consumer_restriction_active: bool
    package_declared_targets: tuple[str, ...]
    package_allowed_targets: frozenset[str]
    package_restriction_active: bool


def log_package_target_restriction(
    logger: InstallLogger | None,
    target_selection: EffectivePackageTargets,
    package_name: str,
) -> None:
    """Name the package and its declared and effective targets when it narrows them."""
    if logger is None or not target_selection.package_restriction_active:
        return
    declared = (
        ", ".join(target_selection.package_declared_targets)
        if target_selection.package_declared_targets
        else "unrestricted"
    )
    effective = ", ".join(target.name for target in target_selection.targets) or "none"
    logger.verbose_detail(
        f"Package target restriction for {package_name}: [{declared}]; "
        f"effective targets: [{effective}]"
    )


def filter_targets_for_dependency(
    targets: list[TargetProfile],
    dep_target_subset: list[str] | None,
    diagnostics: DiagnosticCollector,
    package_name: str,
) -> tuple[list[TargetProfile], set[str], bool]:
    """Apply the consumer-manifest dependency target filter."""
    if not dep_target_subset:
        return targets, set(), False

    allowed_dep_targets = set(dep_target_subset)
    filtered_targets = [target for target in targets if target.name in allowed_dep_targets]
    if not filtered_targets:
        requested = ", ".join(sorted(allowed_dep_targets))
        active = ", ".join(sorted(target.name for target in targets))
        diagnostics.warn(
            f"Per-dependency targets [{requested}] do not overlap active install targets; skipping",
            package=package_name,
            detail=f"active targets: [{active}]",
        )
    return filtered_targets, allowed_dep_targets, True


def warn_target_reconcile_failure(
    diagnostics: DiagnosticCollector,
    package_name: str,
    reconcile_stats: dict,
    message: str = "Could not fully reconcile hooks excluded by target restrictions",
) -> None:
    """Report incomplete hook cleanup alongside target restriction diagnostics."""
    if not reconcile_stats.get("errors", 0):
        return
    for refusal in reconcile_stats.get("refusals", []):
        # Housekeeping keeps an unparseable user config byte-for-byte: one named [!] (#5596).
        diagnostics.warn(refusal, package=package_name)
    refused = set(reconcile_stats.get("refused_paths") or ())
    failed_paths = [
        p for p in reconcile_stats.get("failed_paths") or ["unknown"] if p not in refused
    ]
    if refused and not failed_paths:
        return
    failed_targets = reconcile_stats.get("failed_targets") or ["unknown"]
    if not isinstance(failed_targets, list):
        failed_targets = ["unknown"]
    if not isinstance(failed_paths, list):
        failed_paths = ["unknown"]
    diagnostics.warn(
        message,
        package=package_name,
        detail=(
            f"targets: [{', '.join(failed_targets)}]; "
            f"configs: [{', '.join(failed_paths)}]; {HOOK_RECONCILE_INCOMPLETE.clause()}"
        ),
    )


def announced_reconcile(hook_integrator: Any, logger: Any, package_name: str, scope: Any) -> Any:
    """The hook integrator's package-target reconcile, naming each emptied hook file it deletes.

    Returns ``None`` when the integrator has no such reconcile (#4852).
    """
    from apm_cli.core.scope import InstallScope

    reconcile = getattr(hook_integrator, "reconcile_package_target_restriction", None)
    if not callable(reconcile):
        return None
    user_scope = scope is InstallScope.USER

    def run(*args: Any, **kwargs: Any) -> Any:
        claims = _kept_claims(args, kwargs)
        if logger is not None and len(args) >= 3 and not kwargs.get("dry_run"):
            # Before the retire drops the records, as every retire path reaches here.
            from apm_cli.integration.hook_moved_entry import moved_lines_before_retire

            for line in moved_lines_before_retire(*args[:3]):
                logger.warning(line, symbol="warning")
        stats = reconcile(*args, **kwargs)
        _restore_claims(claims, stats)
        run.retired += _announce_retired(logger, package_name, stats, args, kwargs, scope)
        deleted = stats.get("deleted_paths") if isinstance(stats, dict) else None
        if logger is not None and deleted:
            prefix = "~/" if user_scope else ""
            logger.hook_config_cleanup(package_name, [prefix + path for path in deleted])
        return stats

    run.retired = 0  # entries retired by direct reconciles, for the package's change count
    return run


def _kept_claims(args: tuple, kwargs: dict) -> list:
    """Per target, the records of a package's kept entries, taken before a retire (R134).

    The same keep step every other retire path takes: an edited or moved entry
    the retire leaves in place stays recorded, so the next run names it again.
    A read error keeps nothing, and the retire runs and reports as before.
    """
    from apm_cli.integration import write_seam
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_ownership import kept_entry_claims

    if len(args) < 3 or kwargs.get("dry_run") or write_seam.is_previewing():
        return []
    package_info, project_root, targets = args[:3]
    try:
        integrator = HookIntegrator()
        name = integrator._get_package_name(package_info, project_root)
        marker, legacy = integrator._get_hook_source_markers(package_info, project_root, name)
        claims = [
            (
                getattr(target, "name", None),
                kept_entry_claims(project_root, target, {marker, *legacy}),
            )
            for target in targets or ()
        ]
    except (OSError, ValueError, TypeError):
        return []
    return [(target, claim) for target, claim in claims if claim]


def _restore_claims(claims: list, stats: Any) -> None:
    """Put *claims* back once the retire rewrote each sidecar; a failed target kept its own."""
    from apm_cli.integration.hook_ownership import restore_records

    failed = set(stats.get("failed_targets", ())) if isinstance(stats, dict) else set()
    for target, claim in claims:
        if target not in failed:
            restore_records(*claim)


def retired_hook_lines(entries: Any, project_root: Path, scope: Any) -> list[tuple[str, str, str]]:
    """``(config, event, matcher)`` of retired hook entries, the config shown as install names it.

    Relative to the deploy root, with ``~/`` at user scope as for deleted hook configs (#5541).
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.utils.paths import portable_relpath, relative_posix

    prefix = "~/" if scope is InstallScope.USER else ""
    lines = []
    for path, event, matcher in entries:
        shown = relative_posix(Path(path), Path(project_root)) or portable_relpath(
            Path(path), Path(project_root)
        )
        # An outside-root fallback (a -g link elsewhere) is absolute: shown as is.
        lines.append((shown if Path(shown).is_absolute() else prefix + shown, event, matcher))
    return lines


def _announce_retired(
    logger: Any, package_name: str, stats: Any, args: tuple, kwargs: dict, scope: Any
) -> int:
    """Name the entries a direct target reconcile retired; their count (#5541)."""
    retired = stats.get("retired_entries") if isinstance(stats, dict) else None
    root = kwargs.get("project_root", args[1] if len(args) > 1 else None)
    if logger is None or not retired or root is None:
        return 0
    return logger.hook_entries_retired(package_name, retired_hook_lines(retired, root, scope))


# A package declaring this target ships portable, cross-client skills.
CROSS_CLIENT_SKILLS_TARGET = "agent-skills"


def package_allows_target(target: TargetProfile, package_allowed: frozenset[str]) -> bool:
    """Return whether a package's declared targets admit *target*.

    A declaration of ``agent-skills`` describes cross-client skills, so it also
    admits targets whose catalog capability sets ``accepts_agent_skills_packages``
    (currently ``grok-bot``): only the skills primitive deploys there, which is
    exactly what the package declared.
    """
    if target.name in package_allowed:
        return True
    return (
        CROSS_CLIENT_SKILLS_TARGET in package_allowed
        and target.capability.accepts_agent_skills_packages
    )


def recorded_package_targets(package: object) -> list[str]:
    """Return the package's own ``targets:`` restriction as the lockfile records it (#4850).

    Empty when the package admits every target (no ``targets:`` or ``all``),
    the same restriction :func:`resolve_effective_package_targets` applies.
    """
    declared = canonical_package_targets(package)
    return sorted(declared) if declared and "all" not in declared else []


def recorded_targets_exclude(target: TargetProfile, recorded: Iterable[str]) -> bool:
    """Return whether a recorded package restriction keeps *target* out (#4850)."""
    allowed = frozenset(recorded)
    if not allowed or "all" in allowed:
        return False
    return not package_allows_target(target, allowed)


def _no_target_hint(declared: list[str], requested: str) -> str:
    """Actionable hint for a package left with no deployable requested target."""
    names = ", ".join(sorted(declared))
    hint = f"Install with --target {sorted(declared)[0]}, or ask the package author to add {requested} to its targets (declared: {names})."
    if CROSS_CLIENT_SKILLS_TARGET in declared:
        hint += f" The grok-bot target accepts packages that declare {CROSS_CLIENT_SKILLS_TARGET}."
    return hint


def resolve_effective_package_targets(
    targets: list[TargetProfile],
    dep_target_subset: list[str] | None,
    package_source: object,
    diagnostics: DiagnosticCollector | None,
    package_name: str,
) -> EffectivePackageTargets:
    """Intersect active, consumer-authorized, and package-declared targets.

    Project-active targets are the maximum authority. Consumer dependency
    targets may narrow that set, and package targets may narrow it again.
    Package metadata never activates a target absent from either upstream set.
    An omitted declaration and the legacy ``all`` spelling add no restriction.

    A declaration that leaves nothing to deploy to only warns here; whether an
    explicit ``--target`` request must fail is decided once per install by
    :func:`explicit_target_failure`.
    """
    active_targets = tuple(targets)
    if diagnostics is None:
        consumer_allowed = set(dep_target_subset or ())
        consumer_restriction_active = bool(dep_target_subset)
        consumer_targets = (
            tuple(target for target in active_targets if target.name in consumer_allowed)
            if consumer_restriction_active
            else active_targets
        )
    else:
        filtered, consumer_allowed, consumer_restriction_active = filter_targets_for_dependency(
            list(active_targets),
            dep_target_subset,
            diagnostics,
            package_name,
        )
        consumer_targets = tuple(filtered)

    package = getattr(package_source, "package", package_source)
    declared_targets = canonical_package_targets(package)
    package_restriction_active = bool(declared_targets) and "all" not in declared_targets
    package_allowed = frozenset(declared_targets) if package_restriction_active else frozenset()
    effective_targets = (
        tuple(
            target for target in consumer_targets if package_allows_target(target, package_allowed)
        )
        if package_restriction_active
        else consumer_targets
    )

    if (
        diagnostics is not None
        and package_restriction_active
        and consumer_targets
        and not effective_targets
    ):
        requested = ", ".join(sorted(package_allowed))
        authorized = ", ".join(sorted(target.name for target in consumer_targets))
        diagnostics.warn(
            f"Package targets [{requested}] do not overlap authorized active targets; skipping",
            package=package_name,
            detail=(
                f"authorized targets: [{authorized}]; enable a declared target "
                "or choose a compatible dependency"
            ),
        )

    effective_names = {target.name for target in effective_targets}
    return EffectivePackageTargets(
        targets=effective_targets,
        excluded_targets=tuple(
            target for target in active_targets if target.name not in effective_names
        ),
        consumer_allowed_targets=frozenset(consumer_allowed),
        consumer_restriction_active=consumer_restriction_active,
        package_declared_targets=declared_targets,
        package_allowed_targets=package_allowed,
        package_restriction_active=package_restriction_active,
    )


def explicit_target_failure(
    targets: list[TargetProfile],
    nodes: list,
    root_nodes: list,
) -> str | None:
    """Return an error message when an explicit ``--target`` would deploy nothing.

    *nodes* are every resolved dependency node; *root_nodes* are the packages
    the user named on the command line (empty for a whole-manifest install).
    Fails when no package has an effective target, or when a named package and
    its whole dependency subtree have none. Pure: it reads declared targets
    only, so it can run before any primitive is written.
    """
    if not targets:
        return None
    from apm_cli.install.package_resolution import effective_dependency_selection

    def _declared_and_effective(node: object) -> tuple[list[str], bool]:
        package = getattr(node, "package", None)
        if package is None:
            return [], True
        selection = resolve_effective_package_targets(
            targets,
            effective_dependency_selection(node.dependency_ref).target_subset,
            package,
            None,
            "",
        )
        deployable = bool(selection.targets) or not selection.package_restriction_active
        return list(selection.package_declared_targets), deployable

    def _subtree(root: object) -> list:
        seen: set[int] = set()
        stack = [root]
        ordered = []
        while stack:
            current = stack.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            ordered.append(current)
            stack.extend(getattr(current, "children", ()))
        return ordered

    requested = targets[0].name
    for root in root_nodes:
        members = _subtree(root)
        if not any(_declared_and_effective(member)[1] for member in members):
            declared = _declared_and_effective(root)[0]
            return _failure_message(root, declared, targets, requested)
    if nodes and not any(_declared_and_effective(node)[1] for node in nodes):
        root = nodes[0]
        return _failure_message(root, _declared_and_effective(root)[0], targets, requested)
    return None


def _failure_message(
    node: object, declared: list[str], targets: list[TargetProfile], requested: str
) -> str:
    name = node.dependency_ref.get_unique_key()
    wanted = ", ".join(sorted(target.name for target in targets))
    shown = ", ".join(sorted(declared)) or "none"
    message = (
        f"{name} declares targets [{shown}] but you requested [{wanted}]; nothing was deployed"
    )
    if declared:
        message += f"\n{_no_target_hint(declared, requested)}"
    return message
