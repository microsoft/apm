"""Withdrawal status for OCI digests (#6989 promises 6 and 7, pilot checks 1, 2 and 5)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from apm_cli.deps.oci.status import (
    STATUS_DIRNAME,
    FetchedRecord,
    JsonStatusSource,
    StatusEndpointRejected,
    StatusFailure,
    StatusMemory,
    StatusPolicy,
    StatusProblem,
    StatusResult,
    StatusStore,
    StatusUnavailable,
    StatusValue,
    check_status,
    evaluate,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-SPEC-oci-status-bad-record-blocks", "P-SPEC-oci-withdrawal-remembered"),
]

DIGEST = "sha256:" + "ab" * 32
OTHER_DIGEST = "sha256:" + "cd" * 32
ORIGIN = "nvcr.io/nvidia/skills/openfold3-nim"
NOW = datetime(2026, 12, 17, 22, 0, tzinfo=UTC)


def _sign(authority: str, payload: bytes) -> bytes:
    return authority.encode() + b":" + hashlib.sha256(payload).digest()


def _verify(authority: str, payload: bytes, signature: bytes) -> bool:
    return signature == _sign(authority, payload)


def _record(
    status: str,
    sequence: int,
    authority: str = "operator",
    *,
    issued: datetime = NOW - timedelta(minutes=1),
    max_age: int = 3600,
    subject: str = DIGEST,
    signer: str | None = None,
    payload: bytes | None = None,
) -> FetchedRecord:
    if payload is None:
        body = {
            "subject": subject,
            "status": status,
            "sequence": sequence,
            "issued_at": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "max_age": max_age,
            "authority": authority,
        }
        payload = json.dumps(body).encode()
    signer = signer or authority
    return FetchedRecord(payload, _sign(signer, payload), signer)


def _run(observation, store=None, policy=None, origin=ORIGIN):
    return evaluate(
        observation,
        store or StatusStore(),
        NOW,
        policy or StatusPolicy(),
        origin=origin,
        digest=DIGEST,
        verify=_verify,
    )


def _shape(decision):
    return (
        decision.result,
        decision.problem,
        decision.pilot_code,
        decision.hard,
        decision.overridable,
    )


# -- authority split ---------------------------------------------------------


def test_publisher_withdrawal_blocks_and_is_overridable():
    decision = _run([_record("withdrawn", 1, "publisher")])

    assert _shape(decision) == (StatusResult.WITHDRAWN, None, "withdrawn", True, True)


def test_cold_client_never_clears_on_a_publisher_active_record():
    store = StatusStore()

    decision = _run([_record("active", 1, "publisher")], store)

    assert _shape(decision) == (
        StatusResult.UNKNOWN,
        StatusProblem.UNAUTHORIZED_AUTHORITY,
        "unknown",
        True,
        False,
    )
    assert store.load(ORIGIN, DIGEST) == StatusMemory()


def test_publisher_key_cannot_clear_its_own_withdrawal():
    store = StatusStore()
    _run([_record("withdrawn", 1, "publisher")], store)

    decision = _run([_record("active", 2, "publisher")], store)

    assert _shape(decision) == (
        StatusResult.WITHDRAWN,
        StatusProblem.UNAUTHORIZED_AUTHORITY,
        "withdrawn",
        True,
        False,
    )


@pytest.mark.parametrize(
    "fetched",
    [
        _record("active", 1, "operator", signer="publisher"),
        _record("active", 1, "mirror"),
    ],
    ids=["payload-names-another-signer", "unknown-authority"],
)
def test_record_from_an_unauthorised_signer_is_never_clear(fetched):
    decision = _run([fetched])

    assert decision.problem is StatusProblem.UNAUTHORIZED_AUTHORITY
    assert (decision.result, decision.hard, decision.overridable) == (
        StatusResult.UNKNOWN,
        True,
        False,
    )


def test_operator_clears_a_withdrawal_with_a_higher_sequence():
    store = StatusStore()
    assert _run([_record("withdrawn", 1)], store).result is StatusResult.WITHDRAWN

    decision = _run([_record("withdrawn", 1), _record("active", 2)], store)

    assert _shape(decision) == (StatusResult.ACTIVE, None, None, False, False)
    # Law C (QL G): the clear is a good record, held until the install commits.
    assert store.load(ORIGIN, DIGEST) == StatusMemory(1, StatusValue.WITHDRAWN, True)
    assert store.commit() == 1
    assert store.load(ORIGIN, DIGEST) == StatusMemory(2, StatusValue.ACTIVE, True)
    # Once cleared, an outage is a genuine unknown again, not a withdrawal.
    assert _run(StatusUnavailable("timeout"), store).result is StatusResult.UNKNOWN


def test_operator_clears_a_publisher_withdrawal():
    store = StatusStore()
    _run([_record("withdrawn", 4, "publisher")], store)

    assert _run([_record("active", 5)], store).result is StatusResult.ACTIVE


def test_deprecated_is_a_warning_not_a_block():
    decision = _run([_record("deprecated", 1)])

    assert _shape(decision) == (StatusResult.DEPRECATED, None, None, False, False)


# -- a withdrawal, once seen, is remembered ----------------------------------


@pytest.mark.parametrize(
    ("observation", "problem"),
    [
        (StatusUnavailable("connection reset"), StatusProblem.UNAVAILABLE),
        (StatusFailure.NO_SOURCE, StatusProblem.UNAVAILABLE),
        ([], StatusProblem.UNAVAILABLE),
        (StatusFailure.OFFLINE, StatusProblem.OFFLINE),
    ],
    ids=["outage", "no-source", "no-record", "offline"],
)
def test_remembered_withdrawal_survives_missing_status(observation, problem):
    store = StatusStore()
    _run([_record("withdrawn", 3)], store)

    decision = _run(observation, store, StatusPolicy(on_unknown="warn"))

    assert _shape(decision) == (StatusResult.WITHDRAWN, problem, "withdrawn", True, True)


def test_withdrawal_is_keyed_by_origin_never_by_mirror_endpoint():
    store = StatusStore()
    mirror_a = JsonStatusSource(lambda origin, digest: _envelope(_record("withdrawn", 1)))

    def mirror_b(origin, digest):
        raise StatusUnavailable("mirror b down")

    first = check_status(
        mirror_a, ORIGIN, DIGEST, store=store, now=NOW, policy=StatusPolicy(), verify=_verify
    )
    again = check_status(
        JsonStatusSource(mirror_b),
        ORIGIN,
        DIGEST,
        store=store,
        now=NOW,
        policy=StatusPolicy(),
        verify=_verify,
    )
    elsewhere = _run(StatusFailure.NO_SOURCE, store, origin="ghcr.io/acme/skill")

    assert (first.result, again.result) == (StatusResult.WITHDRAWN, StatusResult.WITHDRAWN)
    assert elsewhere.result is StatusResult.UNKNOWN


def test_store_lives_under_apm_home_not_the_artifact_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("APM_HOME", str(tmp_path))
    store = StatusStore()

    _run([_record("withdrawn", 7)], store)

    (entry,) = (tmp_path / STATUS_DIRNAME).iterdir()
    assert json.loads(entry.read_text(encoding="utf-8")) == {
        "digest": DIGEST,
        "highest_sequence": 7,
        "origin": ORIGIN,
        "status": "withdrawn",
        "version": 1,
        "withdrawn_seen": True,
    }
    if os.name == "posix":
        assert entry.stat().st_mode & 0o777 == 0o600


def test_store_only_moves_forward():
    store = StatusStore()
    store.remember(ORIGIN, DIGEST, 5, StatusValue.ACTIVE)
    store.remember(ORIGIN, DIGEST, 2, StatusValue.WITHDRAWN)

    assert store.load(ORIGIN, DIGEST) == StatusMemory(5, StatusValue.ACTIVE, True)
    with pytest.raises(ValueError, match="canonical"):
        store.path_for("https://mirror.internal/nvidia/x", DIGEST)


def test_unreadable_memory_reads_as_absent_never_as_good():
    """Law C condition 3: a corrupt or partial entry is no memory, so never clear."""
    store = StatusStore()
    path = store.path_for(ORIGIN, DIGEST)
    path.parent.mkdir(parents=True)
    path.write_text('{"version": 1, "status": "active"', encoding="utf-8")

    decision = _run(StatusFailure.NO_SOURCE, store)

    assert decision.result is StatusResult.UNKNOWN
    assert store.load(ORIGIN, DIGEST) == StatusMemory()


def test_a_refused_run_persists_only_a_verified_withdrawal():
    """Law C (QL G1): a withdrawal is remembered at once; a clear waits for the commit."""
    store = StatusStore()

    withdrawn = _run([_record("withdrawn", 3)], store)
    path = store.path_for(ORIGIN, DIGEST)
    after_withdrawal = path.read_text(encoding="utf-8")
    cleared = _run([_record("withdrawn", 3), _record("active", 4)], store)

    assert withdrawn.result is StatusResult.WITHDRAWN
    assert cleared.result is StatusResult.ACTIVE
    assert path.read_text(encoding="utf-8") == after_withdrawal  # the clear is not on disk
    store.discard_pending()  # the install was refused after the status check
    assert store.commit() == 0
    assert store.load(ORIGIN, DIGEST) == StatusMemory(3, StatusValue.WITHDRAWN, True)


def test_a_forged_withdrawal_is_never_remembered():
    """Condition 1: an unverified withdrawal from a mirror never persists (no sticky DoS)."""
    store = StatusStore()

    decision = _run([_record("withdrawn", 9)._replace(signature=b"forged")], store)

    assert decision.problem is StatusProblem.BAD_SIGNATURE
    assert not store.path_for(ORIGIN, DIGEST).exists()


def test_authentic_withdrawal_is_remembered_even_from_a_bad_response():
    store = StatusStore()
    bad = [_record("withdrawn", 3, "publisher"), _record("active", 3)]

    assert _run(bad, store).problem is StatusProblem.CONFLICT
    assert _run(StatusUnavailable("down"), store).result is StatusResult.WITHDRAWN


# -- bad records block and are never overridable -----------------------------


def _bad_cases(base: int) -> dict:
    """Bad observations relative to a remembered highest sequence *base*."""
    fresh = base + 1
    return {
        "stale": (
            [_record("active", fresh, issued=NOW - timedelta(hours=2))],
            StatusProblem.STALE,
        ),
        "rollback": ([_record("active", base - 1)], StatusProblem.ROLLBACK),
        "conflict-with-memory": ([_record("deprecated", base)], StatusProblem.CONFLICT),
        "conflict-in-response": (
            [_record("active", fresh), _record("deprecated", fresh)],
            StatusProblem.CONFLICT,
        ),
        "skew": (
            [_record("active", fresh, issued=NOW + timedelta(minutes=10))],
            StatusProblem.SKEW,
        ),
        "bad-signature": (
            [_record("active", fresh)._replace(signature=b"forged")],
            StatusProblem.BAD_SIGNATURE,
        ),
        "malformed": ([_record("active", fresh, payload=b"{oops")], StatusProblem.MALFORMED),
        "other-subject": (
            [_record("active", fresh, subject=OTHER_DIGEST)],
            StatusProblem.MALFORMED,
        ),
        "unauthorized-authority": (
            [_record("active", fresh, "publisher")],
            StatusProblem.UNAUTHORIZED_AUTHORITY,
        ),
        "policy-rejected-endpoint": (
            StatusEndpointRejected("plain HTTP status endpoint refused"),
            StatusProblem.POLICY_REJECTED_ENDPOINT,
        ),
    }


# Spec F14: only rollback, conflict, bad signature and an unentitled authority are
# status-invalid; a refused endpoint stays hard (TAG). The rest: no current record.
NO_CURRENT_RECORD = ("malformed", "other-subject", "skew", "stale")
BAD_CASE_IDS = sorted(c for c in _bad_cases(5) if c not in NO_CURRENT_RECORD)


@pytest.mark.parametrize("case", NO_CURRENT_RECORD)
@pytest.mark.parametrize(
    ("seed", "result", "hard"),
    [
        (_record("active", 5), StatusResult.UNKNOWN, False),
        (_record("withdrawn", 5, "publisher"), StatusResult.WITHDRAWN, True),
    ],
    ids=["never-withdrawn", "withdrawn-before"],
)
def test_no_current_record_is_unknown_never_clear_and_a_remembered_withdrawal_stands(
    case, seed, result, hard
):
    store = StatusStore()
    _run([seed], store)
    store.commit()
    observation, problem = _bad_cases(5)[case]

    decision = _run(observation, store, StatusPolicy(on_unknown="warn"))

    assert _shape(decision) == (result, problem, result.value, hard, True)
    assert decision.invalid is False


@pytest.mark.parametrize("case", BAD_CASE_IDS)
@pytest.mark.parametrize(
    ("seed", "result"),
    [
        (_record("active", 5), StatusResult.UNKNOWN),
        (_record("withdrawn", 5, "publisher"), StatusResult.WITHDRAWN),
    ],
    ids=["never-withdrawn", "withdrawn-before"],
)
def test_bad_record_is_a_hard_block_that_cannot_be_overridden(case, seed, result):
    store = StatusStore()
    _run([seed], store)
    store.commit()  # the seeding install committed
    remembered = store.load(ORIGIN, DIGEST)
    observation, problem = _bad_cases(5)[case]

    decision = _run(observation, store, StatusPolicy(on_unknown="warn"))

    assert _shape(decision) == (result, problem, result.value, True, False)
    assert decision.invalid is (problem is not StatusProblem.POLICY_REJECTED_ENDPOINT)
    assert store.load(ORIGIN, DIGEST) == remembered


def test_replayed_old_clear_record_for_a_withdrawn_digest_is_withdrawn():
    # Pilot check 5: a stale clear record replayed for a withdrawn digest.
    store = StatusStore()
    _run([_record("active", 1), _record("withdrawn", 2)], store)

    decision = _run([_record("active", 1, issued=NOW - timedelta(days=3))], store)

    assert _shape(decision) == (
        StatusResult.WITHDRAWN,
        StatusProblem.ROLLBACK,
        "withdrawn",
        True,
        False,
    )


def test_verifier_that_raises_is_a_bad_signature():
    def broken(authority, payload, signature):
        raise RuntimeError("key store offline")

    decision = evaluate(
        [_record("active", 1)],
        StatusStore(),
        NOW,
        StatusPolicy(),
        origin=ORIGIN,
        digest=DIGEST,
        verify=broken,
    )

    assert (decision.problem, decision.hard) == (StatusProblem.BAD_SIGNATURE, True)


def test_older_history_in_a_good_response_is_not_stale():
    history = [_record("withdrawn", 1, issued=NOW - timedelta(days=30)), _record("active", 2)]

    assert _run(history).result is StatusResult.ACTIVE


# -- genuine unknown follows policy ------------------------------------------


@pytest.mark.parametrize(
    "observation",
    [StatusUnavailable("timeout"), StatusFailure.NO_SOURCE, []],
    ids=["outage", "no-source", "no-record"],
)
@pytest.mark.parametrize(("on_unknown", "hard"), [("warn", False), ("block", True)])
def test_genuine_unknown_follows_policy(observation, on_unknown, hard):
    decision = _run(observation, policy=StatusPolicy(on_unknown=on_unknown))

    assert _shape(decision) == (
        StatusResult.UNKNOWN,
        StatusProblem.UNAVAILABLE,
        "unknown",
        hard,
        True,
    )


def test_remembered_active_is_not_clear_during_an_outage():
    store = StatusStore()
    _run([_record("active", 1)], store)

    decision = _run(StatusUnavailable("timeout"), store)

    assert (decision.result, decision.problem) == (StatusResult.UNKNOWN, StatusProblem.UNAVAILABLE)


def test_offline_never_calls_the_source():
    class Untouchable:
        def fetch(self, origin, digest):
            raise AssertionError("offline must not fetch")

    decision = check_status(
        Untouchable(),
        ORIGIN,
        DIGEST,
        store=StatusStore(),
        now=NOW,
        policy=StatusPolicy(on_unknown="block"),
        verify=_verify,
        offline=True,
    )

    assert _shape(decision) == (StatusResult.UNKNOWN, StatusProblem.OFFLINE, "unknown", True, True)


# -- reference source ----------------------------------------------------------


def _envelope(*records: FetchedRecord) -> bytes:
    entries = [
        {
            "payload": base64.b64encode(r.payload).decode(),
            "signature": base64.b64encode(r.signature).decode(),
            "authority": r.authority,
        }
        for r in records
    ]
    return json.dumps({"records": entries}).encode()


def test_json_source_parses_the_test_envelope():
    fetched = _record("deprecated", 4)
    source = JsonStatusSource(lambda origin, digest: _envelope(fetched))

    assert source.fetch(ORIGIN, DIGEST) == [fetched]
    assert JsonStatusSource(lambda origin, digest: None).fetch(ORIGIN, DIGEST) == []


def test_json_source_garbage_is_unavailable_and_rejection_propagates():
    garbage = JsonStatusSource(lambda origin, digest: b"<html>")

    def refuse(origin, digest):
        raise StatusEndpointRejected("plain HTTP status endpoint refused")

    with pytest.raises(StatusUnavailable, match="APM test format"):
        garbage.fetch(ORIGIN, DIGEST)
    decision = check_status(
        JsonStatusSource(refuse),
        ORIGIN,
        DIGEST,
        store=StatusStore(),
        now=NOW,
        policy=StatusPolicy(),
        verify=_verify,
    )
    assert (decision.problem, decision.hard, decision.overridable) == (
        StatusProblem.POLICY_REJECTED_ENDPOINT,
        True,
        False,
    )
