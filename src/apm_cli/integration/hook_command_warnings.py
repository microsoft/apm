"""Cause-specific diagnostics for unresolved hook command paths."""

from __future__ import annotations

from apm_cli.core.remediation import HOOK_PLUGIN_ROOT_UNRESOLVED
from apm_cli.integration.hook_command_paths import residual_plugin_root_has_path
from apm_cli.utils.console import _rich_warning
from apm_cli.utils.diagnostics import printable_ascii_text


def warn_unresolved_plugin_root(command: str, reference: str, package_name: str) -> None:
    """Warn with remediation matched to the unresolved reference shape."""
    package_label = printable_ascii_text(package_name)
    safe_reference = printable_ascii_text(reference)
    if not residual_plugin_root_has_path(command, reference):
        _rich_warning(
            f"Plugin-root reference has no path in package '{package_label}': "
            f"{safe_reference}. Add a package-relative path after the token, "
            "or remove the token if no package file is needed."
        )
        return
    _rich_warning(
        f"Unresolved plugin-root reference in package '{package_label}': "
        f"{safe_reference}. {HOOK_PLUGIN_ROOT_UNRESOLVED.sentence()}"
    )


def warn_empty_hook_source(hook_file, target_key: str, log) -> None:
    """Empty sources must not produce misleading success (#1499)."""
    _rich_warning(
        f"Hook file {hook_file.name} contributed no entries to {target_key} settings; skipped."
    )
    log.debug(  # named above by _rich_warning (#5642)
        "Hook file %s contributed no entries to %s settings (all events empty or non-list); skipping.",
        hook_file,
        target_key,
    )
