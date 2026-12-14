"""Byte-bound JSON projection of the lock fields a no-op replay reads (#6338).

Parsing ``apm.lock.yaml`` dominates a replay hit. The record writer (which already
parsed the lock) stores, beside the verified-state record, the few lock fields
``verdict_record._verified_stdout`` reads, bound to the sha256 of the exact lock
bytes and authenticated with the record's key. A hit reads the projection only
when it is bound to the lock bytes it just read; anything else (absent, foreign,
truncated, another lock, another version) returns None and the caller parses the
YAML lock as before. The projection is never a verdict input and never skips a
file hash: every deployed file and package copy is still re-hashed on every hit.

An internal cache artifact under ``APM_HOME``; no user-visible format changes.
Imports stay light: this runs on the replay hit path.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from apm_cli.install.verdict_core import read_nofollow

VERSION = 1
SUFFIX = ".lock.json"
# The lock fields the replay reads (verdict_record._provable, _deployed_rels,
# _deployed_intact); tests/unit/install/test_lock_projection.py fails when the
# replay reads a lock field outside these.
TOP_FIELDS = ("lockfile_version", "local_deployed_files", "local_staged_files")
ROW_FIELDS = (
    "repo_url",
    "content_hash",
    "virtual_path",
    "source",
    "deployed_file_hashes",
    "carried_licenses",
    "resolved_commit",
)
_DOMAIN = b"apm-lock-projection\x00"


def path_for(record_path: Path) -> Path:
    """The projection file beside the verified-state record at *record_path*."""
    return record_path.with_name(record_path.stem + SUFFIX)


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


def write(record_path: Path, key: bytes, lock_text: bytes, lock: Any) -> bool:
    """Write the projection of *lock* (parsed from *lock_text*); False if none was written."""
    fields = project(lock)
    target = path_for(record_path)
    if fields is None:
        target.unlink(missing_ok=True)  # a stale projection is never read: drop it anyway
        return False
    body = {"v": VERSION, "lock_sha256": hashlib.sha256(lock_text).hexdigest(), "lock": fields}
    payload = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    import tempfile

    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".projection-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(_mac(key, payload).encode("ascii") + b"\n" + payload)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def read(record_path: Path, key: bytes, lock_text: bytes) -> dict | None:
    """The projected lock fields bound to exactly *lock_text*, else None (parse the YAML)."""
    raw = read_nofollow(path_for(record_path))
    if raw is None:
        return None
    tag, sep, payload = raw.partition(b"\n")
    if not sep or not hmac.compare_digest(tag, _mac(key, payload).encode("ascii")):
        return None
    try:
        body = json.loads(payload.decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("v") != VERSION:
        return None
    if body.get("lock_sha256") != hashlib.sha256(lock_text).hexdigest():
        return None  # another lock's projection: the caller reads the YAML lock
    fields = body.get("lock")
    return fields if isinstance(fields, dict) else None
