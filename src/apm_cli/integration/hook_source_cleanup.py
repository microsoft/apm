"""Retire one package owner's entries from a merged hook config and its sidecar.

Split from :mod:`apm_cli.integration.hook_ownership` (length budget); the
ownership helpers it calls stay there.
"""

from __future__ import annotations

import os
from collections import Counter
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

OwnedHooks = tuple[Counter, frozenset[int]]


def _hook_keys(container: Any, keep: Callable[[dict], bool]) -> Counter:
    keys: Counter = Counter()
    for event, entries in container.items() if isinstance(container, dict) else ():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict) and keep(entry):
                keys[(str(event), str(entry.get("matcher") or ""))] += 1
    return keys


def owned_hooks(container: Any, markers: frozenset[str]) -> OwnedHooks:
    """The ``(event, matcher)`` entries a package owns in a merged config, before a merge."""
    ids: set[int] = set()

    def owned(entry: dict) -> bool:
        if entry.get("_apm_source") in markers:
            ids.add(id(entry))
            return True
        return False

    return _hook_keys(container, owned), frozenset(ids)


def still_owned(before: OwnedHooks, container: Any, markers: frozenset[str]) -> Counter:
    """The package's entries after a merge, read before ownership is moved to the sidecar.

    An entry kept from before (an edited one may lose its marker) still counts.
    """
    ids = before[1]
    return _hook_keys(container, lambda e: e.get("_apm_source") in markers or id(e) in ids)


def retired_since(
    before: OwnedHooks, after: Counter, json_path: Path, written: bool
) -> tuple[tuple[Path, str, str], ...]:
    """Each ``(event, matcher)`` the package owned before the merge and owns none of
    after it, once its write landed (#5541). Fewer entries under a kept pair is an update.
    """
    if not written:
        return ()
    return tuple(
        (json_path, event, matcher)
        for event, matcher in sorted(before[0])
        if not after[(event, matcher)]
    )


@write_seam.link_site_scope()  # a -g config link: read and rewritten in one held directory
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
            json_path, sidecar_path, root, user_scope=user_scope, container=container
        )

        hooks = data.get(container)
        native_modified = False
        gone: list[tuple[Path, str, str]] = []  # (config, event, matcher), never the command
        if isinstance(hooks, dict):
            if sidecar_data:
                reinject_apm_source_from_sidecar(hooks, sidecar_data)
            for event_name in list(hooks):
                entries = hooks[event_name]
                if not isinstance(entries, list):
                    continue
                verdicts = [retired(entry, event_name) for entry in entries]
                if not any(verdicts):
                    continue
                filtered = [e for e, out in zip(entries, verdicts, strict=True) if not out]
                gone += [
                    (
                        json_path,
                        str(event_name),
                        str(e.get("matcher") or "") if isinstance(e, dict) else "",
                    )
                    for e, out in zip(entries, verdicts, strict=True)
                    if out
                ]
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
            stats.setdefault("retired_entries", []).extend(gone)
        if native_modified or sidecar_had_source:
            if sidecar_out:
                write_hook_sidecar(sidecar_path, sidecar_out)
            elif sidecar_path.exists():
                remove_hook_sidecar(sidecar_path)
            stats["files_removed"] += 1
    except (ValueError, OSError) as exc:  # a TypeError is a code defect: it must surface
        user_config.note_cleanup_failure(stats, exc)


def empty_hook_write_suppressed(
    hooks_integrated: int,
    owned_before: OwnedHooks,
    disk_config: dict[str, Any] | None,
    container: str,
    sidecar_present: bool,
) -> bool:
    """Whether a merge contributed and owned nothing, so its config write must be skipped (#7190).

    A package whose hook files contribute zero entries for a target must leave that
    target's settings file alone instead of materializing an empty hooks container.
    Antigravity's reserved container that is already on disk in an empty shape, and a
    stale ownership sidecar, keep the old settle/cleanup write path (#5551).
    """
    if hooks_integrated or owned_before[0] or sidecar_present:
        return False
    if disk_config is not None:
        reserves = disk_config.get(container)
        if isinstance(reserves, dict) and (
            not reserves or any(entries == [] for entries in reserves.values())
        ):
            return False
    return True


def suppressed_hook_result(
    target_paths: list[Path], scripts_copied: int, files_adopted: int
) -> Any:
    """Result for a skipped settings write that still reports copied hook scripts."""
    from apm_cli.integration.hook_integrator import HookIntegrationResult

    return HookIntegrationResult(
        files_integrated=0,
        files_updated=0,
        files_skipped=0,
        target_paths=target_paths,
        scripts_copied=scripts_copied,
        files_adopted=files_adopted,
    )


def inject_defaults(
    json_config: dict[str, Any], config_filename: str, defaults: dict[str, Any], log: Any
) -> list[str]:
    """Inject missing native defaults (for example Cursor's ``version``) without overwriting user fields."""
    injected: list[str] = []
    for key, value in defaults.items():
        if key not in json_config:
            json_config[key] = value
            injected.append(key)
    if injected:
        log.debug("Injected top_level_defaults into %s: %s", config_filename, injected)
    return injected
