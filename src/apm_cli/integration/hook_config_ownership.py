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


def _marked_entries(value: Any):
    """Every dict carrying an ``_apm_source`` marker inside a hook config or sidecar."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if "_apm_source" in item:
                yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _read_config_json(path: Path) -> Any:
    """Parse *path* (links resolved, never blocking); ``None`` when it does not exist."""
    from apm_cli.integration.user_config_reader import parse_strict_json
    from apm_cli.utils.path_security import open_regular_file

    try:
        with open_regular_file(Path(os.path.realpath(path))) as handle:
            return parse_strict_json(handle.read(), path)
    except FileNotFoundError:
        return None


def scope_owns_hook_config(target: Any, json_path: Path) -> bool:
    """Whether the command's scope has an APM entry in the merged config *json_path*.

    An entry is a sidecar row or an inline ``_apm_source`` marker that the
    other scope sharing the file does not keep. An unreadable config or
    sidecar counts as owned, so a caller fails closed.
    """
    from apm_cli.integration.hook_ownership import target_user_scope
    from apm_cli.integration.hook_shared_scope import other_scope_owner

    shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    try:
        documents = [_read_config_json(json_path)]
        sidecar = json_path.parent / "apm-hooks.json"
        if os.path.lexists(sidecar):
            documents.append(_read_config_json(sidecar))
    except (OSError, ValueError):
        return True
    return any(
        not shared.keeps(entry) for document in documents for entry in _marked_entries(document)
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
