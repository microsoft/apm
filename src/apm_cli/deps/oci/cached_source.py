"""Digest-addressed reads for one OCI fetch, through the local blob cache (#6989, step 6b).

:class:`CachedSource` stands where the orchestrator used an :class:`OciClient`:

* a manifest or blob is served from the blob store when its bytes still hash
  to the digest (and match the descriptor size); otherwise the client fetches
  it, and the client verifies it as always;
* evidence discovery (the referrers list, cosign's signature tag) is never
  served from the cache while online: it is asked of the endpoint every time.
  Offline, it replays the discovery answers retained the last time this
  digest verified, limited to signature objects still in the cache, and the
  signature is verified again;
* nothing is written to the cache until :meth:`commit`, which the
  orchestrator calls only after every check passed.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .client import Descriptor, OciClient


def _as_record(desc: Descriptor) -> dict[str, Any]:
    return {
        "mediaType": desc.media_type,
        "digest": desc.digest,
        "size": desc.size,
        "artifactType": desc.artifact_type,
        "annotations": dict(desc.annotations),
    }


def _as_descriptor(item: dict[str, Any]) -> Descriptor:
    return Descriptor(
        item["mediaType"],
        item["digest"],
        item["size"],
        item.get("artifactType"),
        dict(item.get("annotations") or {}),
    )


class CachedSource:
    """One artifact's reads: cache first for content, live discovery unless offline."""

    def __init__(self, client: OciClient, store: Any, subject: str, *, offline: bool) -> None:
        self.client = client
        self._store = store
        self._subject = subject
        self._offline = offline
        self._staged: dict[str, bytes] = {}
        self._discovered: dict[str, Any] = {"v": 1, "referrers": [], "legacy": None}
        self._discovery_ran = False
        self.cache_hits = 0

    def _cached(self, digest: str, size: int | None = None) -> bytes | None:
        data = self._staged.get(digest)
        if data is None and self._store is not None:
            data = self._store.get_digest(digest, size)
            if data is not None:
                self.cache_hits += 1
        return data

    def has_manifest(self, digest: str) -> bool:
        return self._cached(digest) is not None

    def get_manifest(self, digest: str) -> bytes:
        data = self._cached(digest)
        if data is None:
            data = self.client.get_manifest(digest)
        self._staged[digest] = data
        return data

    def get_blob(self, desc: Descriptor) -> bytes:
        data = self._cached(desc.digest, desc.size)
        if data is None:
            data = self.client.get_blob(desc)
        self._staged[desc.digest] = data
        return data

    def _retained(self) -> dict[str, Any]:
        record = None if self._store is None else self._store.discovery(self._subject)
        return record or {"v": 1, "referrers": [], "legacy": None}

    def list_referrers(self, digest: str) -> list[Descriptor]:
        if self._offline:
            kept = self._retained()["referrers"]
            return [_as_descriptor(i) for i in kept if self._cached(i["digest"]) is not None]
        found = self.client.list_referrers(digest)
        self._discovery_ran = True
        self._discovered["referrers"] = [_as_record(d) for d in found][:64]
        return found

    def get_legacy_cosign_signature_manifest(self, digest: str) -> bytes | None:
        if self._offline:
            legacy = self._retained()["legacy"]
            data = None if legacy is None else self._cached(legacy)
            if data is not None:
                self._staged[legacy] = data
            return data
        data = self.client.get_legacy_cosign_signature_manifest(digest)
        self._discovery_ran = True
        if data is not None:
            legacy = "sha256:" + hashlib.sha256(data).hexdigest()
            self._discovered["legacy"] = legacy
            self._staged[legacy] = data
        return data

    def commit(self) -> int:
        """Store every staged object and the discovery answers; return the entries written."""
        if self._store is None:
            return 0
        written = sum(bool(self._store.put_digest(d, b)) for d, b in self._staged.items())
        if self._discovery_ran:
            written += bool(self._store.put_discovery(self._subject, self._discovered))
        with_cap = getattr(self._store, "enforce_size_cap", None)
        if written and with_cap is not None:
            with_cap()
        return written
