"""Real-harness evidence records (#5752): what a run proved, kept past the log expiry."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.real_harness import evidence_record as er

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

NOW = datetime(2026, 12, 16, 22, 0, tzinfo=UTC)
PINNED = {("claude", "2.1.326"), ("copilot", "1.0.122")}
ARTIFACT = {"name": "rh-probe", "sha256": "a" * 64, "format": "claude-plugin"}
RUN = {"id": 1, "attempt": 1, "sha": "b" * 40, "event": "schedule", "job": "probe"}
SIGNER = "https://github.com/microsoft/apm/.github/workflows/real-harness.yml@refs/heads/main"


def _cell(verdict: object, env: str = "normal", harness: str = "claude") -> dict:
    return {
        "cell": f"{harness}-{env}-project",
        "harness": harness,
        "env": env,
        "scope": "project",
        "harness_version": "2.1.326 (Claude Code)" if harness == "claude" else "1.0.122",
        "verdict": verdict,
        "reason": "hook_fired, mcp_initialized",
        "signals": {"hook_fired": True, "mcp_initialized": True, "note": "dropped"},
    }


def _record(verdict: object = "LOADS", *, session: bool = True, pin: str = "", **kw) -> dict:
    cell = _cell(verdict, **kw)
    pin = pin or ("2.1.326" if cell["harness"] == "claude" else "1.0.122")
    return er.build_record(cell, artifact=ARTIFACT, run=RUN, pin=pin, session=session, now=NOW)


def test_a_session_run_records_the_artifact_harness_conditions_and_run() -> None:
    record = _record("LOADS", env="strict-remote-only-apm")

    assert record["artifact"] == ARTIFACT
    assert record["harness"] == {
        "name": "claude",
        "pin": "2.1.326",
        "version": "2.1.326 (Claude Code)",
    }
    assert record["conditions"] == {"trust": "trusted", "policy": "remote-only-apm"}
    assert (record["run"], record["status"], record["scope"]) == (RUN, "loads", "project")
    assert record["signals"] == {"hook_fired": True, "mcp_initialized": True}
    assert er.is_full_load(record, now=NOW, pinned=PINNED)


@pytest.mark.parametrize(
    ("verdict", "session", "status"),
    [
        ("PARTIAL", True, "partial"),
        ("DOES NOT LOAD", True, "does-not-load"),
        ("BLOCKED", True, "blocked"),
        ("ERROR", True, "error"),
        ("LOADS", False, "listing-only"),
        ("BLOCKED", False, "listing-only"),
        ("SOMETHING NEW", True, "error"),
        (None, True, "error"),
    ],
)
def test_no_verdict_but_a_session_load_is_a_full_load(
    verdict: object, session: bool, status: str
) -> None:
    record = _record(verdict, session=session)

    assert record["status"] == status
    assert not er.is_full_load(record, now=NOW, pinned=PINNED)


def test_an_expected_cell_without_a_result_is_recorded_missing(tmp_path: Path) -> None:
    (tmp_path / "claude-normal-project").mkdir()
    (tmp_path / "claude-normal-project" / "cell.json").write_text(
        json.dumps(_cell("LOADS")), encoding="utf-8"
    )

    records = er.build_records(
        tmp_path,
        expected=["claude-normal-project", "claude-headless-user"],
        artifact=ARTIFACT,
        run=RUN,
        pin="2.1.326",
        session=True,
        now=NOW,
    )

    by_cell = {record["cell"]: record for record in records}
    assert by_cell["claude-normal-project"]["status"] == "loads"
    missing = by_cell["claude-headless-user"]
    assert (missing["status"], missing["env"], missing["scope"]) == ("missing", "headless", "user")
    assert not er.is_full_load(missing, now=NOW, pinned=PINNED)


def test_a_load_whose_harness_pin_was_dropped_is_expired_and_never_a_full_load() -> None:
    record = _record("LOADS")
    record["harness"].update(pin="2.1.300", version="2.1.300 (Claude Code)")

    assert er.evidence_status(record, now=NOW, pinned=PINNED) == "expired"
    assert not er.is_full_load(record, now=NOW, pinned=PINNED)


@pytest.mark.parametrize("pin", ["latest", "^2.1.0", "2.1", ""])
def test_a_load_under_a_floating_pin_is_never_durable_evidence(pin: str) -> None:
    """QL: only an exact matrix pin makes a cached 'loads' count; a floating one re-runs."""
    record = _record("LOADS")
    record["harness"]["pin"] = pin

    assert er.evidence_status(record, now=NOW, pinned=PINNED | {("claude", pin)}) == "expired"
    assert not er.is_full_load(record, now=NOW, pinned=PINNED | {("claude", pin)})


def test_a_pin_that_disagrees_with_the_reported_version_is_never_a_full_load() -> None:
    record = _record("LOADS")
    record["harness"]["version"] = "2.1.999 (Claude Code)"

    assert not er.is_full_load(record, now=NOW, pinned=PINNED)


def test_an_old_load_of_a_pinned_harness_shows_its_age_and_keeps_its_status() -> None:
    """INT (record 7714752697): no time-based expiry; the age is shown only."""
    record = _record("LOADS")
    record["recorded_at"] = (NOW - timedelta(days=400)).isoformat()

    assert er.age_days(record, now=NOW) == 400
    assert er.evidence_status(record, now=NOW, pinned=PINNED) == "loads"


def test_a_malformed_record_is_an_error_never_a_load() -> None:
    naive = {**_record(), "recorded_at": "2026-12-16T22:00:00"}
    for broken in ({**_record(), "schema": 2}, {**_record(), "status": "LOADS"}, {}, naive):
        assert er.evidence_status(broken, now=NOW, pinned=PINNED) == "error"
        assert not er.is_full_load(broken, now=NOW, pinned=PINNED)


def _verified(**certificate: str) -> dict:
    cert = {
        "sourceRepositoryURI": "https://github.com/microsoft/apm",
        "sourceRepositoryRef": "refs/heads/main",
        "buildSignerURI": SIGNER,
        **certificate,
    }
    statement = {"predicateType": er.PREDICATE_TYPE, "predicate": _record()}
    return {"verificationResult": {"statement": statement, "signature": {"certificate": cert}}}


def test_only_this_repositorys_workflow_on_main_attests_evidence() -> None:
    assert er.accepted_attestation(_verified()) == _record()


@pytest.mark.parametrize(
    "certificate",
    [
        {"sourceRepositoryURI": "https://github.com/someone/apm"},
        {"buildSignerURI": SIGNER.replace("real-harness.yml", "attacker.yml")},
        {"buildSignerURI": SIGNER.replace("microsoft/apm", "someone/apm")},
        {"sourceRepositoryRef": "refs/heads/feature"},
    ],
    ids=["fork-repository", "other-workflow", "fork-signer", "other-ref"],
)
def test_a_record_attested_elsewhere_is_never_evidence(certificate: dict) -> None:
    assert er.accepted_attestation(_verified(**certificate)) is None


def test_another_predicate_type_is_never_evidence() -> None:
    verified = _verified()
    verified["verificationResult"]["statement"]["predicateType"] = "https://slsa.dev/provenance/v1"

    assert er.accepted_attestation(verified) is None


_TOKEN = "ghs_" + "Z" * 36


@pytest.mark.parametrize(
    ("reason", "refused"),
    [
        (f"auth header {_TOKEN}", "token"),
        ("blob " + base64.b64encode(_TOKEN.encode()).decode(), "token"),
        ("read /home/runner/work/apm/x", "home directory"),
        ("read /Users/dev/project", "home directory"),
        ("env PATH=/usr/bin HOME=/tmp", "environment dump"),
    ],
    ids=["raw-token", "base64-token", "linux-home", "mac-home", "env-dump"],
)
def test_a_record_that_leaks_is_never_published(reason: str, refused: str) -> None:
    record = _record()
    record["reason"] = reason

    with pytest.raises(er.EvidenceError, match=refused):
        er.public_text(record, _TOKEN)


def test_a_clean_record_publishes_as_sorted_json() -> None:
    text = er.public_text(_record(), _TOKEN)

    assert json.loads(text) == _record()
    assert text.endswith("\n")


@pytest.mark.parametrize(
    "artifact",
    [
        {**ARTIFACT, "sha256": "A" * 64},
        {**ARTIFACT, "sha256": "a" * 63},
        {**ARTIFACT, "format": "apm"},
        {**ARTIFACT, "name": "../x"},
    ],
    ids=["uppercase-digest", "short-digest", "apm-format", "path-name"],
)
def test_an_artifact_without_a_digest_and_plugin_format_is_refused(artifact: dict) -> None:
    with pytest.raises(er.EvidenceError):
        er.build_record(
            _cell("LOADS"), artifact=artifact, run=RUN, pin="2.1.326", session=True, now=NOW
        )
