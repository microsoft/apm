"""Retire one package owner's entries from a merged hook config and its sidecar.

Split from :mod:`apm_cli.integration.hook_ownership` (length budget); the
ownership helpers it calls stay there.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apm_cli.integration import user_config_reader as user_config
from apm_cli.integration import write_seam
from apm_cli.integration.hook_ownership import (
    cleanup_config_target,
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
    keep: Callable[..., bool] | None = None,
    keep_events: frozenset[str] = frozenset(),
) -> None:
    """Remove one package owner while preserving user and sibling entries.

    Cleanup applies merge's link policy for the declared scope (#5587). An
    entry *keep* accepts (the other scope's in a shared config, #5595), or under a
    refused *keep_events* (#5584), stays.
    """
    from apm_cli.integration import config_file_provenance as provenance
    from apm_cli.integration.hook_merge_keeps import retained_records  # R179, R192
    from apm_cli.integration.hook_merge_keeps import sidecar_with_retained as rebuilt

    def retired(entry: Any, event: str) -> bool:
        if event in keep_events:
            return False
        owned = isinstance(entry, dict) and entry.get("_apm_source") in source_markers
        return owned and not (keep is not None and keep(entry, event))

    if not os.path.lexists(json_path) and not sidecar_path.exists():
        return
    json_path, root = cleanup_config_target(json_path, root, user_scope=user_scope)
    try:
        data, sidecar_data = read_cleanup_hook_configs(
            json_path, sidecar_path, root, user_scope=user_scope
        )

        hooks = data.get(container)
        if (event := _non_string_marker(hooks, sidecar_data)) is not None:
            raise ValueError(f"{json_path.name}: an ownership marker under {event!r} is not text")
        native_modified = False
        if isinstance(hooks, dict):
            if sidecar_data:
                reinject_apm_source_from_sidecar(hooks, sidecar_data)
            for event_name in list(hooks):
                entries = hooks[event_name]
                if not isinstance(entries, list):
                    continue
                filtered = [entry for entry in entries if not retired(entry, event_name)]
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
            retired(entry, event_name)
            for event_name, entries in sidecar_data.items()
            if isinstance(entries, list)
            for entry in entries
        )
        if isinstance(hooks, dict):
            sidecar_out = rebuilt(hooks, retained_records(hooks, sidecar_data, source_markers))
        else:
            sidecar_out = {
                event_name: [entry for entry in entries if not retired(entry, event_name)]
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
                    write_seam.atomic_write_text(json_path, user_config.render_user_json(data))
            stats["files_removed"] += 1
        if native_modified or sidecar_had_source:
            if sidecar_out:
                write_hook_sidecar(sidecar_path, sidecar_out)
            elif sidecar_path.exists():
                remove_hook_sidecar(sidecar_path)
            stats["files_removed"] += 1
    except (ValueError, OSError) as exc:  # a TypeError is a code defect: it must surface
        user_config.note_cleanup_failure(stats, exc)


def _non_string_marker(*documents: Any) -> str | None:
    """The first event whose entry carries a non-text ``_apm_source`` (never APM's)."""
    for document in documents:
        for event, entries in document.items() if isinstance(document, dict) else ():
            if isinstance(entries, list) and any(
                isinstance(entry, dict)
                and "_apm_source" in entry
                and not isinstance(entry["_apm_source"], str)
                for entry in entries
            ):
                return str(event)
    return None
