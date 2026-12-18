"""Digest-addressed store of OCI artifact bytes (#6989, step 6b).

A cache, never a trust root. It inherits every :class:`DeployStore`
invariant (hex keys, every read re-hashed and a mismatch evicted, no link
followed, atomic owner-only writes, least-recently-used size cap, ``apm cache
clean``) with one change: the key is the plain sha256 of the exact bytes, the
OCI digest. Manifests, configs, layers and signature objects of a verified
artifact live here, so a warm ``apm install --frozen`` reads them without a
registry GET and ``--offline`` can replay them.

Per subject digest, the store also keeps the evidence discovery answers seen
when the artifact last verified (the referrers list and the cosign tag
manifest digest). An offline replay re-runs signature verification on those
retained objects; nothing here is trusted without that re-check.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from typing import Any

from .deploy_store import DeployStore, _read_bounded
from .paths import cache_writes_allowed

OCI_BUCKET = "oci_v1"
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_RETAINED_REFERRERS = 64
_MAX_ANNOTATION_CHARS = 1024


def _text(value: object, *, empty: bool = False) -> bool:
    return isinstance(value, str) and (empty or bool(value)) and len(value) <= _MAX_ANNOTATION_CHARS


def _valid_referrer(item: object) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    digest, size, annotations = item.get("digest"), item.get("size"), item.get("annotations")
    if not (
        isinstance(digest, str) and _DIGEST_RE.fullmatch(digest) and _text(item.get("mediaType"))
    ):
        return None
    if not (isinstance(size, int) and not isinstance(size, bool) and size >= 0):
        return None
    artifact_type = item.get("artifactType")
    if artifact_type is not None and not _text(artifact_type):
        return None
    if not isinstance(annotations, dict) or not all(
        _text(k) and _text(v, empty=True) for k, v in annotations.items()
    ):
        return None
    return {
        "mediaType": item["mediaType"],
        "digest": digest,
        "size": size,
        "artifactType": artifact_type,
        "annotations": dict(annotations),
    }


def _valid_discovery(obj: object) -> dict[str, Any] | None:
    """A retained discovery record, normalized, or ``None`` for any other shape."""
    if not isinstance(obj, dict) or obj.get("v") != 1:
        return None
    referrers, legacy = obj.get("referrers"), obj.get("legacy")
    if not isinstance(referrers, list) or len(referrers) > _MAX_RETAINED_REFERRERS:
        return None
    if legacy is not None and not (isinstance(legacy, str) and _DIGEST_RE.fullmatch(legacy)):
        return None
    valid = [_valid_referrer(item) for item in referrers]
    if any(item is None for item in valid):
        return None
    return {"v": 1, "referrers": valid, "legacy": legacy}


class OciBlobStore(DeployStore):
    """OCI bytes under ``<cache>/oci_v1``, keyed by their sha256 digest."""

    BUCKET = OCI_BUCKET
    MAX_ENTRY_BYTES = 64 * 1024 * 1024  # the client's per-blob read limit
    MAX_STORE_BYTES = 1024 * 1024 * 1024

    @staticmethod
    def _digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    def _hex(digest: object) -> str | None:
        return digest[7:] if isinstance(digest, str) and _DIGEST_RE.fullmatch(digest) else None

    def get_digest(self, digest: str, size: int | None = None) -> bytes | None:
        """The verified bytes of *digest* (and *size*, when given), or ``None``."""
        key = self._hex(digest)
        data = None if key is None else self.get(key)
        if data is None or (size is not None and len(data) != size):
            return None
        return data

    def put_digest(self, digest: str, data: bytes) -> bool:
        key = self._hex(digest)
        return key is not None and self.put(key, data)

    def discovery(self, subject: str) -> dict[str, Any] | None:
        """The discovery answers retained for *subject*, or ``None``."""
        key = self._hex(subject)
        path = None if key is None else self._record_path(key)
        if path is None or not all(
            self._real_dir(d) for d in (self._root, path.parent.parent, path.parent)
        ):
            return None
        raw = _read_bounded(path)
        if raw is None:
            return None
        try:
            record = _valid_discovery(json.loads(raw.decode("ascii")))
        except (UnicodeDecodeError, ValueError):
            return None
        if record is not None and cache_writes_allowed():
            with contextlib.suppress(OSError):
                os.utime(path, None)
        return record

    def put_discovery(self, subject: str, record: dict[str, Any]) -> bool:
        """Retain *record* for *subject* (atomic, owner-only); return success."""
        key = self._hex(subject)
        path = None if key is None else self._record_path(key)
        valid = _valid_discovery(record)
        if path is None or valid is None:
            return False
        data = json.dumps(valid, sort_keys=True, separators=(",", ":")).encode("ascii")
        return self._write_record(path, data)
