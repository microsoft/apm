"""Schema version of the CLI's JSON object documents (#6310).

Every JSON document whose top level is an object carries ``schema_version``
so consumers can detect a breaking change. Top-level arrays (``apm targets
--json``, ``apm experimental list --json``) stay bare with an implicit version
1, and ``apm list --format json`` keeps its own version in ``lens.render``.
"""

from __future__ import annotations

from typing import Any

JSON_SCHEMA_VERSION = 1


def with_schema_version(payload: dict[str, Any]) -> dict[str, Any]:
    """Return *payload* with ``schema_version`` as a top-level key.

    It is inserted first; a caller that serializes with ``sort_keys`` reorders it.
    """
    return {"schema_version": JSON_SCHEMA_VERSION, **payload}
