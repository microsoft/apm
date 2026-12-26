"""Merged hook config shape checks and the canonical order of their entries.

Moved out of ``apm_cli/integration/hook_ownership.py`` unchanged to keep it within the
module budget; it re-exports these names.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apm_cli.integration import user_config_reader as user_config
from apm_cli.integration.hook_config_io import shown_config_path


def _refuse_non_text_marker(sidecar: Any, path: Path) -> None:
    """A sidecar record with a non-text ``_apm_source`` proves nothing: refuse it by name (1b)."""
    if (event := user_config.non_string_marker(sidecar)) is not None:
        shown = user_config.display_path(path, path.parent.parent, user_scope=False)
        raise user_config.UnparseableUserConfigError(
            shown,
            "JSON",
            f"'{event}'",
            "found a non-text _apm_source",
            expected="a valid hook record",
        )


def require_hook_event_lists(
    hooks: dict, events, path: Path, project_root: Path, user_scope: bool = False
) -> None:
    """Ensure the merge target event, and every alias it clears, is a list (#5137).

    The first of *events* is created when missing; a present event (or alias
    spelling) that is not a list raises a ``ValueError`` naming the file and
    that event, with the scope's remedy.
    """
    hooks.setdefault(events[0], [])
    for event in events:
        if event in hooks and not isinstance(hooks[event], list):
            raise ValueError(malformed_hook_event(path, project_root, event, user_scope))


def malformed_hook_event(
    path: Path, project_root: Path, event: str, user_scope: bool = False
) -> str:
    """Name a hook event in a deployed config that is not a list of entries (#5137)."""
    from apm_cli.core.remediation import HOOK_EVENT_MALFORMED
    from apm_cli.utils.diagnostics import printable_ascii_text

    remedy = (
        HOOK_EVENT_MALFORMED.with_command("apm install -g") if user_scope else HOOK_EVENT_MALFORMED
    )
    # The event name comes from package and user files: never print control bytes.
    return (
        f"{_shown_path(path, project_root)}: hook event '{printable_ascii_text(event)}' is not a "
        f"list of hook entries. {remedy.sentence()}"
    )


def special_hook_config_refusal(
    path: Path,
    project_root: Path,
    reason: str = "is not a regular file",
    *,
    user_scope: bool = False,
    subject: str = "merge hooks into a config",
) -> str:
    """The one refusal of a hook config install cannot read safely (#5561).

    *reason* completes "a config that ...". The path is shown as the user
    spelled it; a link is named ``link -> target``. The next step is the
    ``hook-config-not-regular`` catalog entry. *subject* names a per-file hook
    target's write or an uninstall cleanup instead of a merge.

    Under ``apm install`` the step is the same command again (#8001): a refused
    first ``apm install <package>`` leaves no apm.yml entry, so a plain
    ``apm install`` would not install the package.
    """
    from apm_cli.core.remediation import HOOK_CONFIG_NOT_REGULAR, bound_user_scope
    from apm_cli.utils.diagnostics import printable_ascii_text

    shown = shown_config_path(path, project_root, user_scope=user_scope)
    remedy = HOOK_CONFIG_NOT_REGULAR
    if user_scope and not bound_user_scope():  # not the running command's scope: name -g
        remedy = HOOK_CONFIG_NOT_REGULAR.with_command("apm install -g")
    return (
        f"Refusing to {subject} that {printable_ascii_text(reason)}: {shown}. "
        f"{remedy.same_command_sentence()}"
    )


def _shown_path(path: Path, project_root: Path) -> str:
    """*path* as printed: relative to *project_root* when below it, ASCII only."""
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.paths import portable_relpath

    try:
        shown = portable_relpath(path, project_root)
    except ValueError:
        shown = path.as_posix()
    return printable_ascii_text(shown)


def reinject_apm_source_from_sidecar(hooks: dict, sidecar_data: dict) -> None:
    """Restore sidecar ownership markers onto matching in-memory entries.

    A record whose marker is not text names no owner, so it restores nothing (#7890).
    """
    from apm_cli.integration.hook_live_owners import live_hook_owners, proving_owners

    live: list = []  # read once, and only when two owners record identical content
    for event_name, sidecar_entries in sidecar_data.items():
        if not isinstance(sidecar_entries, list) or not isinstance(hooks.get(event_name), list):
            # A missing or malformed event on disk holds no entry to mark (#5137).
            continue
        # One slot per (content, live owner), in sidecar order (R163, R163b).
        owners: dict[str, list[str]] = {}
        for sidecar_entry in sidecar_entries:
            if _owned_entry(sidecar_entry):
                comparable = {k: v for k, v in sidecar_entry.items() if k != "_apm_source"}
                found = owners.setdefault(json.dumps(comparable, sort_keys=True), [])
                if sidecar_entry["_apm_source"] not in found:
                    found.append(sidecar_entry["_apm_source"])
        if any(len(found) > 1 for found in owners.values()) and not live:
            live.append(live_hook_owners())
        pool = {
            key: deque(proving_owners(found, live[0] if live else None))
            for key, found in owners.items()
        }

        for disk_entry in hooks[event_name]:
            if not isinstance(disk_entry, dict) or "_apm_source" in disk_entry:
                continue
            comparable = {
                key: value for key, value in sorted(disk_entry.items()) if key != "_apm_source"
            }
            content_key = json.dumps(comparable, sort_keys=True)
            sources = pool.get(content_key)
            if sources:
                disk_entry["_apm_source"] = sources.popleft()
                if not sources:
                    del pool[content_key]


def _owned_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("_apm_source"), str)


def _slot_sorted(items: list, owned: Callable[[Any], bool], key: Callable[[Any], str]) -> list:
    """*items* with the owned ones stably sorted by *key* inside the slots they hold."""
    ranked = iter(sorted((item for item in items if owned(item)), key=key))
    return [next(ranked) if owned(item) else item for item in items]


def canonical_hook_order(hooks: dict) -> None:
    """Give APM's merged hook entries one order, whatever order packages were added (#5285).

    In every event, APM-owned entries are stably sorted by ``_apm_source``
    inside the slots they already hold, and events holding only APM entries
    are sorted by name inside their key slots. User entries and events never
    move, so a single, incremental, full or update install writes the same
    bytes for the same set of packages.
    """
    for event_name, entries in hooks.items():
        if isinstance(entries, list):
            hooks[event_name] = _slot_sorted(entries, _owned_entry, lambda e: e["_apm_source"])

    def apm_only(event_name: str) -> bool:
        entries = hooks[event_name]
        return isinstance(entries, list) and bool(entries) and all(map(_owned_entry, entries))

    order = _slot_sorted(list(hooks), apm_only, str)
    if order != list(hooks):
        reordered = {name: hooks[name] for name in order}
        hooks.clear()
        hooks.update(reordered)
