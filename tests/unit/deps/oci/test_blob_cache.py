"""OCI blob cache: digest-verified reads, retained discovery, commit after verification (#6989)."""

from __future__ import annotations

import hashlib
import os

import pytest

from apm_cli.cache.oci_blob_store import OciBlobStore
from apm_cli.deps.oci.cached_source import CachedSource
from apm_cli.deps.oci.client import Descriptor
from apm_cli.deps.oci.outcomes import OciError, OciOutcome

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-blob-cache")]


def _d(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


SUBJECT_BYTES = b'{"manifest": "subject"}'
SUBJECT = _d(SUBJECT_BYTES)
SIG_MANIFEST = b'{"manifest": "signature"}'
UNRELATED = b'{"manifest": "unrelated"}'
LEGACY = b'{"manifest": "cosign tag"}'


class FakeClient:
    """Counts every call; raises like an offline client when *offline*."""

    def __init__(self, *, offline: bool = False) -> None:
        self.calls: list[str] = []
        self.offline = offline
        self.requests_made = 0

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if self.offline:
            raise OciError(OciOutcome.NETWORK, "offline: refusing to contact the registry")

    def get_manifest(self, digest: str) -> bytes:
        self._call(f"manifest {digest}")
        return {_d(SUBJECT_BYTES): SUBJECT_BYTES, _d(SIG_MANIFEST): SIG_MANIFEST}[digest]

    def get_blob(self, desc: Descriptor) -> bytes:
        self._call(f"blob {desc.digest}")
        return b"blob"

    def list_referrers(self, digest: str) -> list[Descriptor]:
        self._call(f"referrers {digest}")
        return [
            Descriptor("application/vnd.oci.image.manifest.v1+json", _d(SIG_MANIFEST), 25, "sig"),
            Descriptor("application/vnd.oci.image.manifest.v1+json", _d(UNRELATED), 25, "other"),
        ]

    def get_legacy_cosign_signature_manifest(self, digest: str) -> bytes | None:
        self._call(f"legacy {digest}")
        return LEGACY


def test_reads_are_verified_and_a_damaged_entry_is_evicted(tmp_path):
    store = OciBlobStore(tmp_path)
    assert store.put_digest(_d(b"layer"), b"layer")
    assert not store.put_digest(_d(b"layer"), b"other bytes")  # never stored under a wrong key

    entry = tmp_path / "oci_v1" / _d(b"layer")[7:9] / _d(b"layer")[7:]
    assert store.get_digest(_d(b"layer"), 5) == b"layer"
    assert store.get_digest(_d(b"layer"), 6) is None  # descriptor size must match too
    entry.write_bytes(b"LAYER")
    assert store.get_digest(_d(b"layer")) is None
    assert not entry.exists()


def test_discovery_records_are_validated(tmp_path):
    store = OciBlobStore(tmp_path)
    good = {"v": 1, "referrers": [], "legacy": _d(LEGACY)}

    assert store.put_discovery(SUBJECT, good)
    assert store.discovery(SUBJECT) == good
    assert not store.put_discovery(
        SUBJECT, {"v": 1, "referrers": [{"digest": "x"}], "legacy": None}
    )
    assert not store.put_discovery("sha256:short", good)


def test_nothing_is_cached_before_commit_and_commit_keeps_the_discovery(tmp_path):
    store = OciBlobStore(tmp_path)
    source = CachedSource(FakeClient(), store, SUBJECT, offline=False)
    source.get_manifest(SUBJECT)
    [sig, _other] = source.list_referrers(SUBJECT)
    source.get_manifest(sig.digest)
    source.get_legacy_cosign_signature_manifest(SUBJECT)

    assert store.get_digest(SUBJECT) is None
    assert source.commit() == 4  # subject, signature manifest, cosign tag manifest, discovery
    assert store.get_digest(_d(SIG_MANIFEST)) == SIG_MANIFEST
    assert store.discovery(SUBJECT)["legacy"] == _d(LEGACY)


def test_online_discovery_is_asked_every_time_even_when_retained(tmp_path):
    store = OciBlobStore(tmp_path)
    first = CachedSource(FakeClient(), store, SUBJECT, offline=False)
    first.get_manifest(SUBJECT)
    first.list_referrers(SUBJECT)
    first.commit()
    client = FakeClient()

    again = CachedSource(client, store, SUBJECT, offline=False)
    again.get_manifest(SUBJECT)
    again.list_referrers(SUBJECT)

    assert client.calls == [f"referrers {SUBJECT}"]  # content from the cache, discovery live


def test_offline_replays_only_retained_objects_still_in_the_cache(tmp_path):
    store = OciBlobStore(tmp_path)
    online = CachedSource(FakeClient(), store, SUBJECT, offline=False)
    online.get_manifest(SUBJECT)
    [sig, _other] = online.list_referrers(SUBJECT)
    online.get_manifest(sig.digest)
    online.get_legacy_cosign_signature_manifest(SUBJECT)
    online.commit()
    client = FakeClient(offline=True)

    offline = CachedSource(client, store, SUBJECT, offline=True)

    assert [d.digest for d in offline.list_referrers(SUBJECT)] == [_d(SIG_MANIFEST)]
    assert offline.get_manifest(sig.digest) == SIG_MANIFEST
    assert offline.get_legacy_cosign_signature_manifest(SUBJECT) == LEGACY
    assert client.calls == []
    with pytest.raises(OciError):
        offline.get_blob(Descriptor("application/octet-stream", _d(b"missing"), 7))
    assert client.calls == [f"blob {_d(b'missing')}"]


def test_offline_with_nothing_retained_discovers_nothing(tmp_path):
    offline = CachedSource(FakeClient(offline=True), OciBlobStore(tmp_path), SUBJECT, offline=True)

    assert offline.list_referrers(SUBJECT) == []
    assert offline.get_legacy_cosign_signature_manifest(SUBJECT) is None


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_linked_bucket_is_never_read(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    store = OciBlobStore(elsewhere)
    assert store.put_digest(_d(b"layer"), b"layer")
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "oci_v1").symlink_to(elsewhere / "oci_v1", target_is_directory=True)

    assert OciBlobStore(cache).get_digest(_d(b"layer")) is None
