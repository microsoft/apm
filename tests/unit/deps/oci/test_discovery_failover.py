"""Evidence discovery failover across endpoints (#6989 step 7b).

Online, a manifest rule discovers the signature at the endpoint whose source
serves the bytes. Discovery that failed only in transport moves on to the next
endpoint (mirror, then origin); a decision (no key, untrusted signer, unrelated
referrers) never does.
"""

from __future__ import annotations

import hashlib

import pytest

from apm_cli.cache.oci_blob_store import OciBlobStore
from apm_cli.deps.oci.install import SERVED_FROM_CACHE, OciSettings, _open_first
from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.deps.oci.reference import parse_oci_reference
from apm_cli.deps.oci.trust import Evidence

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-manifest-evidence")]

MANIFEST = b'{"schemaVersion": 2}'
DIGEST = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()
REF = parse_oci_reference(f"oci://reg.example/acme/skill:1.0@{DIGEST}")
MIRRORS = {"reg.example": ("https://mirror-a.example", "https://mirror-b.example")}

OK = Evidence(OciOutcome.OK, "cosign signature")
UNREACHABLE = Evidence(OciOutcome.MISSING_EVIDENCE, "none", problems=("unavailable: network",))
NO_KEY = Evidence(OciOutcome.MISSING_EVIDENCE, "none", problems=("no-key: unpinned key",))


def _settings(tmp_path, *, fallback: bool = True) -> OciSettings:
    store = OciBlobStore(tmp_path)
    assert store.put_digest(DIGEST, MANIFEST)  # no manifest GET: only discovery is exercised
    return OciSettings(mirrors=MIRRORS, fallback_to_origin=fallback, blob_store=store)


def _scripted(*answers: Evidence):
    asked: list[str] = []
    queue = list(answers)

    def discover(source, manifest_bytes):
        assert manifest_bytes == MANIFEST
        asked.append(source.client.endpoint.host)
        return queue.pop(0)

    return discover, asked


def test_unreachable_discovery_moves_on_to_the_next_endpoint(tmp_path):
    discover, asked = _scripted(UNREACHABLE, OK)

    source, manifest, served_by, evidence = _open_first(REF, _settings(tmp_path), discover)

    assert asked == ["mirror-a.example", "mirror-b.example"]
    assert evidence is OK and source.client.endpoint.host == "mirror-b.example"
    assert (manifest, served_by) == (MANIFEST, SERVED_FROM_CACHE)


def test_a_discovery_decision_never_fails_over(tmp_path):
    discover, asked = _scripted(NO_KEY, OK)

    _source, _manifest, _served_by, evidence = _open_first(REF, _settings(tmp_path), discover)

    assert asked == ["mirror-a.example"]
    assert evidence is NO_KEY


def test_the_last_endpoint_reports_its_own_discovery_result(tmp_path):
    discover, asked = _scripted(UNREACHABLE, UNREACHABLE, UNREACHABLE)

    *_rest, evidence = _open_first(REF, _settings(tmp_path), discover)

    assert asked == ["mirror-a.example", "mirror-b.example", "reg.example"]
    assert evidence is UNREACHABLE


def test_without_origin_fallback_the_origin_is_never_asked(tmp_path):
    discover, asked = _scripted(UNREACHABLE, UNREACHABLE)

    *_rest, evidence = _open_first(REF, _settings(tmp_path, fallback=False), discover)

    assert asked == ["mirror-a.example", "mirror-b.example"]
    assert evidence is UNREACHABLE


def test_a_profile_error_raised_by_discovery_is_not_retried(tmp_path):
    def discover(source, manifest_bytes):
        raise OciError(OciOutcome.MEDIA_TYPE_REJECTED, "not an APS manifest")

    with pytest.raises(OciError) as err:
        _open_first(REF, _settings(tmp_path), discover)

    assert err.value.outcome is OciOutcome.MEDIA_TYPE_REJECTED
