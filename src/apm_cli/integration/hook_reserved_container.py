"""Antigravity's APM-reserved hook container: snapshot and settle (#5551 R63, REQ5)."""

from __future__ import annotations

import copy


def reserved_container_snapshot(target: str, config: dict) -> dict | None:
    """Copy *config* for :func:`settle_reserved_container`; only Antigravity needs one.

    Other targets never compare against the snapshot, so they pay no copy (REQ5).
    """
    return copy.deepcopy(config) if target == "antigravity" else None


def settle_reserved_container(
    target: str, config: dict, container: str, original: dict | None
) -> bool:
    """Prune empty event lists and an empty APM-reserved *container* (#5551 R63).

    Antigravity only: return True when the result equals *original*, so the
    caller writes nothing. An install whose every Antigravity entry was refused
    neither creates ``.agents/hooks.json`` nor re-serializes a user's file.
    """
    if target != "antigravity":
        return False
    hooks = config.get(container)
    if isinstance(hooks, dict):
        for event in [name for name, entries in hooks.items() if entries == []]:
            del hooks[event]
        if not hooks:
            del config[container]
    return config == original
