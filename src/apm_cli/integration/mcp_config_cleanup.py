"""Symlink refusal, failure wording and the Hermes YAML cleaner for MCP stale removal.

Moved out of ``integration/mcp_integrator.py`` unchanged to keep that module within its
line budget; ``mcp_integrator`` imports them back.
"""

from __future__ import annotations

import builtins
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from apm_cli.core.conflict_detector import object_server_table
from apm_cli.integration.write_seam import atomic_write_text
from apm_cli.utils.console import _rich_warning
from apm_cli.utils.yaml_io import load_yaml_str, yaml_to_str

if TYPE_CHECKING:
    from apm_cli.core.command_logger import CommandLogger

# Same logger name as before the split, so log filters and captures still match.
_log = logging.getLogger("apm_cli.integration.mcp_integrator")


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


def _clean_hermes_mcp_config(
    config_path: Path,
    stale_names: builtins.set,
    logger,
    fail_on_write_error: bool = False,
    verify: Callable[[str], builtins.set] | None = None,
) -> int:
    """Atomically remove stale servers from Hermes' YAML config.

    *verify* is the ownership owner's check on the text read here (#4792).
    """
    label = "Hermes config.yaml"
    if (
        _reject_symlink_config(
            config_path,
            label,
            logger,
            fail_on_write_error=fail_on_write_error,
        )
        or not config_path.exists()
    ):
        return 0
    try:
        text = config_path.read_text(encoding="utf-8")
        if verify is not None:
            stale_names = verify(text)
        config = load_yaml_str(text)
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise ValueError("Hermes config root must be a mapping")
        if object_server_table(config, "mcp_servers") is None:
            raise ValueError("Hermes mcp_servers must be a mapping")
        servers = config.get("mcp_servers") or {}
        removed = [name for name in stale_names if name in servers]
        for name in removed:
            del servers[name]
        if removed:
            config["mcp_servers"] = servers
            atomic_write_text(config_path, yaml_to_str(config), new_file_mode=0o600)
            for name in removed:
                logger.progress(f"Removed stale MCP server '{name}' from {label}")
        return len(removed)
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        _log.debug("Failed to clean stale MCP servers from %s", label, exc_info=True)
        if fail_on_write_error:
            from apm_cli.install.errors import RequiredIntegrationError

            raise RequiredIntegrationError(_cleanup_failure_message(label, exc)) from exc
        return 0
