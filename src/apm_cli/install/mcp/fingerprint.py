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
