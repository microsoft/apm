"""The fingerprint APM records for a written MCP entry (#5911).

One owner: ``MCPClientAdapter.managed_fingerprint`` (final) asks
:func:`managed_fingerprint_of`. The (target, scope) row in
``mcp_env_reference`` decides whether values are masked before hashing.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

_MASKED_HASH_PREFIX = "sha256r:"


def _digest(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def mcp_native_hash(native: dict) -> str:
    """Exact digest of an entry; recorded only through :func:`managed_fingerprint_of`."""
    return "sha256:" + _digest(native)


def managed_fingerprint_of(client: Any, managed: dict) -> str:
    """The recorded fingerprint of *managed*, an entry already in *client*'s managed view.

    On a row whose entries may hold values resolved at install, those values are
    masked first (``sha256r:``), so no fingerprint covers them; other rows keep
    the exact digest.
    """
    from apm_cli.mcp_env_reference import mask_resolved_values, masks_resolved_values

    if not masks_resolved_values(client):
        return mcp_native_hash(managed)
    return _MASKED_HASH_PREFIX + _digest(mask_resolved_values(client, managed))


def proves_managed_fingerprint(client: Any, managed: dict, recorded: object) -> bool:
    """Whether *recorded* is the fingerprint of *managed* (an earlier release's form included).

    A fingerprint an earlier release recorded as the exact digest still proves
    the entry once; the caller then records the current form.
    """
    if not isinstance(recorded, str):
        return False
    if managed_fingerprint_of(client, managed) == recorded:
        return True
    return _legacy_fingerprint_proof(client, managed, recorded)


def is_masked_fingerprint(recorded: object) -> bool:
    """Whether *recorded* masked resolved values, so it cannot show those were not edited."""
    return isinstance(recorded, str) and recorded.startswith(_MASKED_HASH_PREFIX)


def _legacy_fingerprint_proof(client: Any, managed: dict, recorded: object) -> bool:
    from apm_cli.mcp_env_reference import masks_resolved_values

    return (
        isinstance(recorded, str)
        and masks_resolved_values(client)
        and recorded.startswith("sha256:")
        and mcp_native_hash(managed) == recorded
    )


def _shape_delta(current: dict, legacy: dict) -> set[str]:
    """Keys whose value differs between the current and a legacy render (the shape change)."""
    return {key for key in current.keys() | legacy.keys() if current.get(key) != legacy.get(key)}


def _healed_since_receipt(
    client: Any,
    native: dict,
    info: dict | None,
    *,
    current: dict | None,
    native_hash: str,
    render_env: dict,
) -> bool:
    """Return whether *native* is a recorded APM write that a ``--frozen`` heal reshaped.

    ``--frozen`` rewrites a retired-shape entry but never writes the lockfile,
    so its fingerprint still describes the retired shape. *native* qualifies
    only when its remote shape keys equal the current render's and swapping
    them back to a legacy render's values reproduces the recorded fingerprint
    exactly; any other edit changes the fingerprint and never qualifies.
    """
    if info is None or current is None:
        return False
    for legacy in client.legacy_managed_renders(info, **render_env):
        shape_keys = _shape_delta(current, legacy)
        if not shape_keys or any(native.get(key) != current.get(key) for key in shape_keys):
            continue
        unhealed = {key: value for key, value in native.items() if key not in shape_keys}
        unhealed.update({key: legacy[key] for key in shape_keys if key in legacy})
        if client.proves_managed_fingerprint(unhealed, native_hash):
            return True
    return False


def _moved_since_receipt(
    client: Any,
    native: dict,
    info: dict | None,
    *,
    current: dict | None,
    native_hash: str,
    render_env: dict,
) -> bool:
    """Return whether *native* is the current render of a write the receipt proves.

    The recorded fingerprint equals an earlier APM render of the same
    declaration (for example the retired Copilot project entry a ``--frozen``
    heal moved to ``.mcp.json`` without rewriting the lockfile), and *native*
    is exactly what APM renders for it now. Any edit fails the second check.
    """
    if info is None or current is None or not client.matches_managed_server_config(native, current):
        return False
    return any(
        client.proves_managed_fingerprint(legacy, native_hash)
        for legacy in client.legacy_managed_renders(info, **render_env)
    )
