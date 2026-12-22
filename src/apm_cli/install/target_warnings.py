"""Target-capability warnings emitted during package integration."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import HOOKS_SKIPPED_UNAPPROVED
from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS, uncarried_primitives

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext
    from apm_cli.install.logging import InstallLogger
    from apm_cli.utils.diagnostics import DiagnosticCollector


def log_hooks_skip(
    package_name: str, package_info: Any, targets: Any, logger: InstallLogger | None
) -> None:
    """Warn about skipped hooks only when the package actually ships them.

    Aligned with :meth:`HookIntegrator.find_hook_files`: checks for
    ``*.json`` in ``.apm/hooks/`` and ``hooks/``.
    """
    _install = Path(package_info.install_path)
    has_hooks = False
    for hook_dir in [_install / ".apm" / "hooks", _install / "hooks"]:
        if hook_dir.is_dir() and any(hook_dir.glob("*.json")):
            has_hooks = True
            break
    if not has_hooks:
        return
    _pkg_label = package_name or getattr(package_info, "name", "unknown")
    if logger:
        from apm_cli.security.trust import approve_command

        approve = HOOKS_SKIPPED_UNAPPROVED.bind(package=_pkg_label).with_command(
            approve_command(_pkg_label)
        )
        logger.warning(
            f"{_pkg_label}: hooks skipped (not approved in executables.allow). "
            f"{approve.sentence()}",
            symbol="warning",
        )


def log_canvas_skip(
    package_name: str,
    package_info: Any,
    logger: InstallLogger | None,
    ctx: InstallContext | None = None,
) -> None:
    """Warn about skipped canvas extensions when the package ships them.

    A hard-denied canvas is named as denied (#4052); approving cannot lift it.
    """
    _install = Path(package_info.install_path)
    extensions_root = _install / ".apm" / "extensions"
    try:
        has_canvas = extensions_root.is_dir() and any(
            (d / "extension.mjs").is_file() for d in extensions_root.iterdir() if d.is_dir()
        )
    except OSError:
        has_canvas = False
    if not has_canvas:
        return
    _pkg_label = package_name or getattr(package_info, "name", "unknown")
    if logger:
        from apm_cli.install.exec_skip_reasons import executable_skip_reason
        from apm_cli.security.executables import EXEC_TYPE_CANVAS

        reason = executable_skip_reason(
            ctx, package_name, _pkg_label, EXEC_TYPE_CANVAS, "canvas extension(s)"
        )
        logger.warning(f"{_pkg_label}: {reason}", symbol="warning")


# The install summary line for the package primitive kinds a target cannot carry.
UNSUPPORTED_PRIMITIVES_WARNING = (
    "{target} target does not support these primitives; {package} ({types}) will not deploy them"
)


# One line per install for a target APM once wrote hooks for but no longer does
# (Windsurf, #6694), naming every package whose hooks it skips.
RETIRED_HOOKS_WARNING = (
    "{target} target never reads the hooks file APM wrote for it, so APM writes none; "
    "hooks from {packages} are not deployed"
)


def _retired_hook_target(name: str) -> bool:
    # Imported on use: install's import budget (test_cli_lazy_dispatch).
    from apm_cli.integration.hook_native_formats import retired_hook_target

    return retired_hook_target(name)


def _kind_finders(
    diagnostics: DiagnosticCollector, agent_package: str
) -> dict[str, Callable[[Path], list[Path]]]:
    """Each package primitive kind and the integrator discovery install deploys it from.

    Discovery is not narrowed by the deployment source plan: that plan keeps only
    what the targets carry, which would hide the kinds this warning reports.
    Fresh integrators, so a caller's integrator doubles cannot answer for them.
    Agent discovery reports a skipped agent source file here too, so a target that
    deploys no agents still names it; a target that does names it once (I9).
    """
    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.instruction_integrator import InstructionIntegrator
    from apm_cli.integration.prompt_integrator import PromptIntegrator

    return {
        "agents": lambda path: AgentIntegrator().find_agent_files(
            path, diagnostics=diagnostics, package_name=agent_package
        ),
        "prompts": PromptIntegrator().find_prompt_files,
        "instructions": InstructionIntegrator().find_instruction_files,
        "hooks": HookIntegrator().find_hook_files,
    }


def warn_unsupported_primitives(
    package_info: Any,
    package_name: str,
    targets: Any,
    ctx: InstallContext | None,
    diagnostics: DiagnosticCollector,
) -> None:
    """Warn once per target and package about the primitive kinds the target cannot carry.

    One line per target names every such kind the package ships, after the
    carry-equivalence rule of ``integration.primitive_carriers``. The warning goes
    through *diagnostics* only; the install summary renders it once. Install
    still succeeds: those kinds are simply not deployed to that target.
    """
    if ctx is None:
        return
    warned = getattr(ctx, "unsupported_warned_targets", None)
    if not isinstance(warned, set):
        warned = set()
        ctx.unsupported_warned_targets = warned
    package_label = package_name or getattr(package_info, "name", "unknown")
    from apm_cli.install.harness_overlay import note_withheld_hooks, withheld_kinds

    package_path = Path(package_info.install_path)
    package = getattr(package_info, "package", None)
    finders = _kind_finders(diagnostics, getattr(package, "name", None) or package_label)
    # A personal harness's withheld kinds are the overlay's to name, not a gap (S4).
    for target in targets:
        if "hooks" in withheld_kinds(ctx, target.name):
            note_withheld_hooks(
                ctx, target.name, package_label, len(finders["hooks"](package_path))
            )
    gaps = [
        (target, kinds)
        for target in targets
        if (target.name, package_label) not in warned
        and (
            kinds := tuple(
                kind
                for kind in uncarried_primitives(target, PRIMITIVE_CARRIERS)
                if kind not in withheld_kinds(ctx, target.name)
            )
        )
    ]
    if not gaps:
        return
    shipped: dict[str, bool] = {}

    def ships(kind: str) -> bool:
        # Discover a kind only once some target cannot carry it.
        if kind not in shipped:
            shipped[kind] = bool(finders[kind](package_path))
        return shipped[kind]

    for target, kinds in gaps:
        found = [kind for kind in kinds if ships(kind)]
        if "hooks" in found and _retired_hook_target(target.name):
            found.remove("hooks")
            diagnostics.warn_grouped(
                f"retired-hooks:{target.name}",
                package_label,
                lambda packages, name=target.name: RETIRED_HOOKS_WARNING.format(
                    target=name, packages=", ".join(packages)
                ),
            )
        if not found:
            warned.add((target.name, package_label))
            continue
        diagnostics.warn(
            UNSUPPORTED_PRIMITIVES_WARNING.format(
                target=target.name, package=package_label, types=", ".join(found)
            )
        )
        warned.add((target.name, package_label))
        ctx.cowork_nonsupported_warned = True
