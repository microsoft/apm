"""Whether a scope owns an APM entry in a merged hook config, and naming its sidecar.

Ownership is an ``apm-hooks.json`` sidecar row or an inline ``_apm_source``
marker (every merged target, legacy configs included), less the entries the
other install scope sharing the file records (#5595, #5587). The readers here
never block on a FIFO and resolve links before reading.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any


def _marked_entries(events: Any):
    """Each ``(event, entry)`` carrying an ``_apm_source`` marker in an event mapping."""
    for event, entries in events.items() if isinstance(events, dict) else ():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict) and "_apm_source" in entry:
                yield event, entry


def _read_config_json(path: Path) -> Any:
    """Parse *path* (links resolved, never blocking); ``None`` when it does not exist."""
    from apm_cli.integration.user_config_reader import parse_strict_json
    from apm_cli.utils.path_security import open_regular_file

    try:
        with open_regular_file(Path(os.path.realpath(path))) as handle:
            document = parse_strict_json(handle.read(), path)
    except FileNotFoundError:
        if os.path.islink(path):
            raise  # a dangling link may hold APM's entries: unreadable, so owned (fail closed)
        return None
    if not isinstance(document, dict):  # '[]' or 'null': unreadable, so owned (fail closed)
        raise ValueError(f"{path} is not a JSON object")
    return document


def scope_owns_hook_config(target: Any, json_path: Path) -> bool:
    """Whether the command's scope has an APM entry in the merged config *json_path*.

    An entry is a sidecar row or an inline ``_apm_source`` marker that the
    other scope sharing the file does not keep. An unreadable config or
    sidecar counts as owned, so a caller fails closed.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import target_user_scope
    from apm_cli.integration.hook_shared_scope import other_scope_owner

    shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    container = config.event_container_key if config is not None else "hooks"
    try:
        native = _read_config_json(json_path) or {}
        sidecar = json_path.parent / "apm-hooks.json"
        # Event by event, so one scope's binding never protects another event's entry.
        events = [native.get(container)]
        if os.path.lexists(sidecar):
            events.append(_read_config_json(sidecar))
    except (OSError, ValueError):
        return True
    return any(
        not shared.keeps(entry, event)
        for found in events
        for event, entry in _marked_entries(found)
    )


def read_hook_sidecar(sidecar_path: Path) -> dict[str, Any]:
    """Read an ownership sidecar; a failure names the sidecar, not its config (R133)."""
    from apm_cli.integration.hook_ownership import read_hook_object
    from apm_cli.integration.user_config_reader import apm_record

    try:
        return apm_record(read_hook_object, sidecar_path)  # a corrupt record is kept (#5596)
    except (OSError, ValueError, TypeError) as exc:
        error = OSError(errno.EINVAL, f"unreadable hook sidecar: {exc}", str(sidecar_path))
        error.sidecar = sidecar_path  # cleanup names the failing file, not its config (I7)
        raise error from exc


def read_merge_record(path: Path, project_root: Path, *, user_scope: bool) -> dict[str, Any]:
    """The ownership record a merge relies on, or a refusal naming it and a next step (#7843).

    Merging past an unreadable record would treat every entry APM wrote as the
    user's, and rewriting it would drop every other package's claims.
    """
    from apm_cli.integration.user_config_reader import (
        UnparseableUserConfigError,
        display_path,
        parse_hook_document,
    )
    from apm_cli.utils.path_security import NotRegularFileError, open_regular_file

    # Name the record itself: a linked one's target is not the file to remove.
    folder = display_path(path.parent, None if user_scope else project_root, user_scope=user_scope)
    shown = f"{folder}/{path.name}"
    try:
        with open_regular_file(path, follow_links=True) as handle:
            raw = handle.read()
    except OSError as exc:
        if isinstance(exc, NotRegularFileError):
            # The one hook-config owner's refusal and its step, as write_hook_sidecar raises.
            from apm_cli.integration.hook_event_validation import special_hook_config_refusal
            from apm_cli.utils.path_security import PathTraversalError

            refusal = special_hook_config_refusal(path, project_root, user_scope=user_scope)
            raise PathTraversalError(refusal) from None
        raise UnparseableUserConfigError(
            shown, "JSON", "open", exc.strerror or str(exc), expected="a readable file"
        ) from None
    data = parse_hook_document(raw, path, shown)
    from apm_cli.integration.hook_event_validation import _refuse_non_text_marker

    _refuse_non_text_marker(data, path, shown=shown)  # else a second copy (#7890)
    return data


def read_config_past_its_sidecar(
    json_path: Path, sidecar: Path, root: Path, *, user_scope: bool, container: str
):
    """Read *json_path* as cleanup does; a corrupt APM sidecar alone is no refusal (R-kept).

    Cleanup keeps the entries it cannot prove and names that sidecar once, so a
    preflight never asks the user to repair APM's own record first (QL ruling).
    """
    from apm_cli.integration.hook_ownership import read_cleanup_hook_configs

    try:
        read_cleanup_hook_configs(
            json_path, sidecar, root, user_scope=user_scope, container=container
        )
    except OSError as exc:
        if getattr(exc, "sidecar", None) is None:
            raise
        read_cleanup_hook_configs(json_path, None, root, user_scope=user_scope, container=container)
