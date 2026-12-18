"""Byte-bound JSON projection of the lock fields a no-op replay reads (#6338).

Parsing ``apm.lock.yaml`` dominates a replay hit. The record writer stores, as one
field of the verified-state record, the few lock fields
``verdict_record._verified_stdout`` reads, bound to the lock's keyed tag (the
record's HMAC of the exact lock bytes, which both the writer and the hit already
compute, so the lock is not hashed again) and authenticated with the record's key.
A hit uses the projection only when it is bound to the tag of the lock bytes it
just read; anything else (absent, edited, another
lock, another version) returns None and the caller parses the YAML lock as before.
The projection is never a verdict input and never skips a file hash: every
deployed file and package copy is still re-hashed on every hit.

An internal record field under ``APM_HOME``; no user-visible format changes.
Imports stay light: this runs on the replay hit path.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

# 2: rows carry alias and materialization_repo_url (#6360); a version-1 projection
# lacks them, so it is never decoded or re-recorded. 3: rows carry the native
# plugin fields the hit keys (#6824); an older projection lacks them.
VERSION = 3
# The record field that carries the projection (install/verdict_write.py).
FIELD = "lock_projection"
# The lock fields the replay reads (verdict_record._provable, _deployed_rels,
# _deployed_intact); tests/integration/test_verdict_lock_projection.py fails
# when the replay reads a lock field outside these.
TOP_FIELDS = ("lockfile_version", "local_deployed_files", "local_staged_files")
ROW_FIELDS = (
    "repo_url",
    "content_hash",
    "virtual_path",
    "source",
    "deployed_file_hashes",
    "carried_licenses",
    "resolved_commit",
    # The copy a subdirectory row places (verdict_record._package_parts, #6360):
    # without them an aliased row would read as unaliased and hash another copy.
    "alias",
    "materialization_repo_url",
    # The native rows the hit keys (verdict_native): never decided by a byte search.
    "native_plugin",
    "native_declared",
)
_DOMAIN = b"apm-lock-projection\x00"
# The projection this process last verified (key, lock tag, value): a run that
# hit records the same lock again, and reuses it instead of hashing it twice.
_VERIFIED: list[tuple[bytes, str, str]] = []


def project(lock: Any) -> dict | None:
    """The replay's lock fields of a parsed lock mapping, or None when a field
    cannot round-trip through JSON unchanged (the caller then keeps the YAML)."""
    if not isinstance(lock, dict):
        return None
    rows = lock.get("dependencies")
    if rows is not None and not isinstance(rows, list):
        return None
    fields = {name: lock[name] for name in TOP_FIELDS if name in lock}
    if rows is not None:
        if not all(isinstance(row, dict) for row in rows):
            return None
        fields["dependencies"] = [
            {name: row[name] for name in ROW_FIELDS if name in row} for row in rows
        ]
    try:
        if json.loads(json.dumps(fields)) != fields:
            return None  # e.g. a non-string mapping key JSON would coerce
    except (TypeError, ValueError):
        return None  # e.g. a YAML timestamp
    return fields


def _mac(key: bytes, payload: bytes) -> str:
    return hmac.new(key, _DOMAIN + payload, hashlib.sha256).hexdigest()


def encode(key: bytes, lock_tag: str, lock: Any) -> str | None:
    """The keyed projection of *lock*, bound to its bytes' keyed *lock_tag*, or None."""
    fields = project(lock)
    if fields is None:
        return None
    body = {"v": VERSION, "lock_tag": lock_tag, "lock": fields}
    payload = json.dumps(body, separators=(",", ":"), sort_keys=True)
    return _mac(key, payload.encode("utf-8")) + "\n" + payload


class Stale(Exception):
    """A keyed projection of another VERSION: the record is a miss, never a decode (#6824)."""


def decode(value: Any, key: bytes, lock_tag: str) -> dict | None:
    """The projected lock fields bound to *lock_tag*, else None (parse the YAML lock).

    Raises Stale for a keyed projection of another VERSION: the full run re-records.
    """
    if not isinstance(value, str):
        return None
    tag, sep, payload = value.partition("\n")
    data = payload.encode("utf-8", "surrogatepass")
    if not sep or not hmac.compare_digest(tag.encode("ascii", "replace"), _mac(key, data).encode()):
        return None
    try:
        body = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    if body.get("v") != VERSION:
        raise Stale(body.get("v"))
    if not isinstance(lock_tag, str) or body.get("lock_tag") != lock_tag:
        return None  # another lock's projection: the caller reads the YAML lock
    fields = body.get("lock")
    if not isinstance(fields, dict):
        return None
    _VERIFIED[:] = [(key, lock_tag, value)]
    return fields


def verified(key: bytes, lock_tag: str) -> str | None:
    """The encoded projection this process verified for *key* and *lock_tag*, if any."""
    if _VERIFIED and _VERIFIED[0][:2] == (key, lock_tag):
        return _VERIFIED[0][2]
    return None


def load_lock(lock_text: bytes) -> Any:
    """The YAML lock as the replay reads it (the projection's writer parses the same way)."""
    import yaml

    return yaml.load(lock_text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))  # noqa: S506
