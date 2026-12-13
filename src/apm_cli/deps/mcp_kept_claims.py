"""The lockfile's record of MCP entries a refused deselection kept (#4864 D1).

``mcp_kept_servers`` maps a runtime to the servers whose claim a refused
deselection dropped while their native entry stayed in place. It is additive
and optional: a lock without it reads as an empty mapping, and older APM
versions ignore the key. The kept-entry verdict reads it with the native
config, so the finding never depends on this machine's write receipts.
"""

from __future__ import annotations

from typing import Any

FIELD = "mcp_kept_servers"


def normalized(claims: Any) -> dict[str, list[str]]:
    """Runtime to sorted, distinct server names; anything malformed reads as no claim."""
    if not isinstance(claims, dict):
        return {}
    return {
        runtime: sorted({name for name in names if isinstance(name, str)})
        for runtime, names in sorted(claims.items())
        if isinstance(runtime, str)
        and isinstance(names, list | set | tuple)
        and any(isinstance(name, str) for name in names)
    }


def kept_claims_row(lock: Any) -> dict[str, Any]:
    """The serialized field, or nothing when no kept claim is recorded."""
    claims = normalized(getattr(lock, FIELD, None))
    return {FIELD: claims} if claims else {}


def load_kept_claims(data: dict[str, Any]) -> dict[str, list[str]]:
    return normalized(data.get(FIELD))


def carry_mcp_lock_state(lock: Any, existing: Any) -> None:
    """Carry the MCP omissions and kept claims forward until the MCP phase reconciles them."""
    import copy

    lock.mcp_omissions = copy.deepcopy(existing.mcp_omissions)
    setattr(lock, FIELD, normalized(getattr(existing, FIELD, None)))
