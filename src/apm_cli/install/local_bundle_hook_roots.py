"""Local-bundle hooks whose plugin-root references cannot be rewritten (#6823).

The local-bundle route registers no plugin, so nothing sets
``${CLAUDE_PLUGIN_ROOT}`` for its hooks: the hook integrator rewrites each
reference to the copy of the script it deploys. A command with a reference that
names no file the bundle ships, or one without a path, would be written with the
variable unresolved. Those commands are skipped and named before integration;
the hooks whose rewrite succeeds are kept.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..integration.hook_command_paths import (
    iter_plugin_root_paths,
    normalize_quoted_plugin_root,
    plugin_root_relative_path,
    splice_references,
    unresolved_plugin_root_references,
)
from ..integration.hook_source_selection import resolve_plugin_root_hook_script
from ..utils.path_security import PathTraversalError
from ..utils.sealed_probe import read_package_text


def _rewritable(command: str, stage: Path) -> bool:
    """Whether every plugin-root reference in *command* names a file in *stage*."""
    command = normalize_quoted_plugin_root(command)
    matches = list(iter_plugin_root_paths(command))
    for match in matches:
        try:
            source = resolve_plugin_root_hook_script(stage, plugin_root_relative_path(match[1]))
        except PathTraversalError:
            return False
        if not source.is_file() or source.is_symlink():
            return False
    rest = splice_references(command, [(m.start(), m.end(), "") for m in matches])
    return not unresolved_plugin_root_references(rest)


def _hook_configs(stage: Path) -> list[Path]:
    configs = [stage / "hooks.json", *sorted((stage / "hooks").glob("*.json"))]
    return [path for path in configs if path.is_file() and not path.is_symlink()]


def _warn(logger: Any, message: str) -> None:
    if logger is False:
        return
    if logger is None:
        from ..utils.console import _rich_warning

        _rich_warning(message)
        return
    logger.warning(message)


def _shown(command: str) -> str:
    """The skipped command as APM prints any hook command: values masked (#6868 FYebK)."""
    from ..hook_contract import display_hook_command
    from ..utils.credential_rendering import credential_env_values, mask_known_values

    # The display owner masks every value; this run's credential env values are
    # masked by value too, so a secret that survives shaping never prints.
    return mask_known_values(display_hook_command(command), credential_env_values(os.environ))


def _shown_name(name: object) -> str:
    """An event or file name as printed: printable ASCII only."""
    from ..utils.diagnostics import printable_ascii_text

    return printable_ascii_text(str(name))


def skip_unrewritable_hooks(stage: Path, bundle_arg: str, fix: str, logger: Any) -> None:
    """Drop each staged hook command the integrator could not rewrite, naming it.

    *logger* ``False`` filters without naming (a preview the real install repeats).
    """
    for config in _hook_configs(stage):
        try:
            data = json.loads(read_package_text(config))
        except (OSError, ValueError):
            continue  # the hook contract reports a malformed file itself
        events = data.get("hooks") if isinstance(data, dict) else None
        if not isinstance(events, dict):
            continue
        changed = False
        for event, entries in events.items():
            for entry in entries if isinstance(entries, list) else ():
                hooks = entry.get("hooks") if isinstance(entry, dict) else None
                if not isinstance(hooks, list):
                    continue
                kept = []
                for hook in hooks:
                    command = hook.get("command") if isinstance(hook, dict) else None
                    if isinstance(command, str) and not _rewritable(command, stage):
                        _warn(
                            logger,
                            f"Skipped hook command '{_shown(command)}' "
                            f"({_shown_name(event)} in {_shown_name(config.name)}) from "
                            f"{bundle_arg}: it runs from "
                            "${CLAUDE_PLUGIN_ROOT}, which this install can neither set nor "
                            f"rewrite to a script it deploys. {fix}",
                        )
                        changed = True
                        continue
                    kept.append(hook)
                entry["hooks"] = kept
        if changed:
            config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
