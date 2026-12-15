"""Symlink refusal and failure wording shared by the MCP stale-removal cleaners.

Moved out of ``integration/mcp_integrator.py`` unchanged to keep that module within its
line budget; ``mcp_integrator`` imports them back.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.utils.console import _rich_warning

if TYPE_CHECKING:
    from apm_cli.core.command_logger import CommandLogger


def _reject_symlink_config(
    config_path: Path,
    label: str,
    logger: CommandLogger | None,
    *,
    fail_on_write_error: bool,
) -> bool:
    """Reject MCP cleanup through a symlink without reading its target."""
    protected_markers = {".claude", ".config", ".cursor", ".vscode"}
    symlink_candidates = {config_path, config_path.parent}
    parts = config_path.parts
    for index, part in enumerate(parts):
        if part in protected_markers:
            current = Path(*parts[: index + 1])
            symlink_candidates.add(current)
            for child in parts[index + 1 :]:
                current = current / child
                symlink_candidates.add(current)
            break
    from apm_cli.utils.path_security import followed_user_link

    try:
        # -g writes through a link the user owns (#5578); the writer keeps it.
        has_symlink = any(
            path.is_symlink() and not followed_user_link(path) for path in symlink_candidates
        )
    except OSError:
        has_symlink = True
    if not has_symlink:
        return False
    from apm_cli.integration.hook_ownership import named_link

    message = (
        f"Refusing to clean symlinked MCP config: {label} "
        f"({named_link(config_path, str(config_path))}). "
        "Replace the symlink with a regular file or directory, then retry."
    )
    if fail_on_write_error:
        from apm_cli.install.errors import RequiredIntegrationError

        raise RequiredIntegrationError(message)
    if logger is not None:
        logger.warning(message)
    else:
        _rich_warning(message, symbol="warning")
    return True


def _shown(config_path: Path, label: str) -> str:
    """A refusal names the file: a descriptive label gives way to the full path (#5596)."""
    return str(config_path) if " " in label else label


def _cleanup_failure_message(label: str, exc: Exception) -> str:
    """Return an ASCII-safe cleanup failure with the underlying cause."""
    cause = str(exc) or exc.__class__.__name__
    ascii_cause = cause.encode("ascii", "backslashreplace").decode("ascii")
    return (
        f"MCP cleanup failed for {label}: {ascii_cause}. "
        "Check the config path and permissions, then retry."
    )
