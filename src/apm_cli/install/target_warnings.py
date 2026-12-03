"""Target-capability warnings emitted during package integration."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import HOOKS_SKIPPED_UNAPPROVED
from apm_cli.integration.targets import (
    target_compile_family,
    target_supports_primitive,
    target_warns_unsupported_primitives,
)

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


def warn_unsupported_primitives(
    package_info: Any,
    package_name: str,
    targets: Any,
    ctx: InstallContext | None,
    diagnostics: DiagnosticCollector,
) -> None:
    """Warn once per target for profiles that intentionally omit package primitives.

    The warning goes through *diagnostics* only; the install summary renders
    it once. Instructions are not named for a target with a compile family: they
    reach it through ``apm compile``.
    """
    flagged = [target for target in targets if target_warns_unsupported_primitives(target)]
    if not flagged or ctx is None:
        return
    warned = getattr(ctx, "unsupported_warned_targets", None)
    if not isinstance(warned, set):
        warned = set()
        ctx.unsupported_warned_targets = warned
    limited_targets = [target for target in flagged if target.name not in warned]
    if not limited_targets:
        return
    apm_dir = Path(package_info.install_path) / ".apm"
    # Each package dir and the target primitives that can carry it: prompts
    # deploy as commands where a target declares them.
    primitive_dirs = {
        "agents": ("agents",),
        "prompts": ("prompts", "commands"),
        "instructions": ("instructions",),
        "hooks": ("hooks",),
    }
    for target in limited_targets:
        found_types = [
            subdir
            for subdir, carriers in primitive_dirs.items()
            if not any(target_supports_primitive(target, carrier) for carrier in carriers)
            and not (subdir == "instructions" and target_compile_family(target))
            and (apm_dir / subdir).is_dir()
            and any((apm_dir / subdir).iterdir())
        ]
        if not found_types:
            continue
        package_label = package_name or getattr(package_info, "name", "unknown")
        types_text = ", ".join(sorted(set(found_types)))
        message = (
            f"{target.name} target does not support these primitives; "
            f"{package_label} ({types_text}) will not deploy them"
        )
        diagnostics.warn(message)
        warned.add(target.name)
        ctx.cowork_nonsupported_warned = True
