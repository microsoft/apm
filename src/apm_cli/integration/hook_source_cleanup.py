"""Retire one package owner's entries from a merged hook config and its sidecar.

Split from :mod:`apm_cli.integration.hook_ownership` (length budget); the
ownership helpers it calls stay there.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apm_cli.integration import write_seam
from apm_cli.integration.hook_ownership import (
    cleanup_config_target,
    extract_apm_source_sidecar,
    read_cleanup_hook_configs,
    reinject_apm_source_from_sidecar,
    remove_emptied_hook_file,
    remove_hook_sidecar,
    write_hook_sidecar,
)


def clean_source_entries(
    json_path: Path,
    source_markers: frozenset[str],
    stats: dict[str, Any],
    *,
    container: str,
    sidecar_path: Path,
    dry_run: bool = False,
    defaults: dict[str, Any] | None = None,
    root: Path | None = None,
    user_scope: bool,
    keep: Callable[[Any], bool] | None = None,
    keep_events: frozenset[str] = frozenset(),
) -> None:
    """Remove one package owner while preserving user and sibling entries.

    Cleanup applies merge's link policy for the declared scope (#5587). Entries *keep*
    accepts (the other scope's, #5595) or under a refused *keep_events* (#5584) stay.
    """
    from apm_cli.integration import config_file_provenance as provenance

    def retired(entry: Any) -> bool:
        owned = isinstance(entry, dict) and entry.get("_apm_source") in source_markers
        return owned and not (keep is not None and keep(entry))

    if not os.path.lexists(json_path) and not sidecar_path.exists():
        return
    json_path, root = cleanup_config_target(json_path, root, user_scope=user_scope)
    try:
        data, sidecar_data = read_cleanup_hook_configs(
            json_path, sidecar_path, root, user_scope=user_scope
        )

        hooks = data.get(container)
        native_modified = False
        if isinstance(hooks, dict):
            if sidecar_data:
                reinject_apm_source_from_sidecar(hooks, sidecar_data)
            for event_name in list(hooks):
                entries = hooks[event_name]
                if not isinstance(entries, list) or event_name in keep_events:
                    continue
                filtered = [entry for entry in entries if not retired(entry)]
                if len(filtered) == len(entries):
                    continue
                native_modified = True
                if filtered:
                    hooks[event_name] = filtered
                else:
                    del hooks[event_name]
            if not hooks:
                data.pop(container, None)

        sidecar_had_source = any(
            retired(entry)
            for event_name, entries in sidecar_data.items()
            if isinstance(entries, list) and event_name not in keep_events
            for entry in entries
        )
        if isinstance(hooks, dict):
            sidecar_out = extract_apm_source_sidecar(hooks)
        else:
            sidecar_out = {
                event_name: [e for e in entries if event_name in keep_events or not retired(e)]
                for event_name, entries in sidecar_data.items()
                if isinstance(entries, list)
            }
            sidecar_out = {
                event_name: entries for event_name, entries in sidecar_out.items() if entries
            }

        if dry_run:
            # Match the config and sidecar writes that a real cleanup would make.
            stats["files_removed"] += int(native_modified) + int(
                native_modified or sidecar_had_source
            )
            return
        if native_modified:
            if not remove_emptied_hook_file(json_path, data, defaults or {}, root, stats):
                with provenance.recorded_config_write(json_path, skeleton=defaults or {}):
                    write_seam.atomic_write_text(json_path, json.dumps(data, indent=2) + "\n")
            stats["files_removed"] += 1
        if native_modified or sidecar_had_source:
            if sidecar_out:
                write_hook_sidecar(sidecar_path, sidecar_out)
            elif sidecar_path.exists():
                remove_hook_sidecar(sidecar_path)
            stats["files_removed"] += 1
    except (json.JSONDecodeError, OSError, TypeError):
        stats["errors"] += 1
