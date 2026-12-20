"""Real-harness evidence records (#5752): what a run proved, kept past the log expiry."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.real_harness import evidence_record as er
from scripts.real_harness import packed_cells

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


def test_a_load_without_a_digest_is_never_a_full_load() -> None:
    """#6826 FZzuH: a loads record proves the bytes it names; without a valid sha256 it is
    an error, while a digestless missing record still reads as missing."""
    for artifact in ({**ARTIFACT, "sha256": None}, {**ARTIFACT, "sha256": "abc"}, {}):
        record = {**_record("LOADS"), "artifact": artifact}
        assert er.evidence_status(record, now=NOW, pinned=PINNED) == "error"
        assert not er.is_full_load(record, now=NOW, pinned=PINNED)
    missing = er.missing_record(
        "claude-packed-user", artifact={**ARTIFACT, "sha256": None}, run=RUN, pin="2.1.326", now=NOW
    )
    assert er.evidence_status(missing, now=NOW, pinned=PINNED) == "missing"


def test_an_old_load_of_a_pinned_harness_shows_its_age_and_keeps_its_status() -> None:
    """INT (record 7714752697): no time-based expiry; the age is shown only."""
    record = _record("LOADS")
    record["recorded_at"] = (NOW - timedelta(days=400)).isoformat()

    assert er.age_days(record, now=NOW) == 400
    assert er.evidence_status(record, now=NOW, pinned=PINNED) == "loads"


def test_a_malformed_record_is_an_error_never_a_load() -> None:
    naive = {**_record(), "recorded_at": "2026-12-16T22:00:00"}
    for broken in (
        {**_record(), "schema": 2},
        {**_record(), "status": "LOADS"},
        {},
        naive,
        {**_record(), "harness": "claude"},  # not an object: an error, never raised on
        {**_record(), "artifact": ["a" * 64]},
    ):
        assert er.evidence_status(broken, now=NOW, pinned=PINNED) == "error"
        assert not er.is_full_load(broken, now=NOW, pinned=PINNED)


def _verified(**certificate: str) -> dict:
    cert = {
        "sourceRepositoryURI": "https://github.com/microsoft/apm",
        "sourceRepositoryRef": "refs/heads/main",
        "buildSignerURI": SIGNER,
        **certificate,
    }
    predicate = {"schema": 1, "records": [_record()]}
    statement = {"predicateType": er.PREDICATE_TYPE, "predicate": predicate}
    return {"verificationResult": {"statement": statement, "signature": {"certificate": cert}}}


def test_only_this_repositorys_workflow_on_main_attests_evidence() -> None:
    records = er.accepted_attestation(_verified())

    assert records == [_record()]
    assert er.records_for(records, "a" * 64) == [_record()]
    assert er.records_for(records, "c" * 64) == []


@pytest.mark.parametrize(
    "certificate",
    [
        {"sourceRepositoryURI": "https://github.com/someone/apm"},
        {"buildSignerURI": SIGNER.replace("real-harness.yml", "attacker.yml")},
        {"buildSignerURI": SIGNER.replace("microsoft/apm", "someone/apm")},
        {"sourceRepositoryRef": "refs/heads/feature"},
        {"sourceRepositoryRef": "refs/pull/6822/merge"},
        {"buildSignerURI": SIGNER.replace("refs/heads/main", "refs/pull/6822/merge")},
    ],
    ids=["fork-repository", "other-workflow", "fork-signer", "other-ref", "pr-ref", "pr-signer"],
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
        ("failed at C:\\Users\\runneradmin\\x", "home directory"),
        ("failed at c:/users/runneradmin/x", "home directory"),
        ("copied from \\\\server\\home\\x", "home directory"),
        ("env PATH=/usr/bin HOME=/tmp", "environment dump"),
    ],
    ids=[
        "raw-token",
        "base64-token",
        "linux-home",
        "mac-home",
        "windows-home",
        "windows-home-forward",
        "unc-home",
        "env-dump",
    ],
)
def test_a_record_that_leaks_is_never_published(reason: str, refused: str) -> None:
    record = _record()
    record["reason"] = reason

    with pytest.raises(er.EvidenceError, match=refused):
        er.public_text(record, _TOKEN)


def test_a_clean_record_publishes_as_sorted_json() -> None:
    record = _record()
    record["reason"] = "see https://code.claude.com/docs/en/users/plugins and C:/tmp/x"
    text = er.public_text(record, _TOKEN)

    assert json.loads(text) == record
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


def _packed_cell(out: Path, cell_id: str, digest: str, token: str = "", pad: int = 0) -> None:
    harness, env, scope = cell_id.split("-")
    cell = {**_cell("LOADS", env=env, harness=harness), "cell": cell_id, "scope": scope}
    cell["reason"] = (f"hook_fired {'x' * pad}{token}").strip()
    cell["evidence"] = {
        "artifact": {"name": "rh-probe", "sha256": digest, "format": "claude-plugin"}
    }
    (out / cell_id).mkdir(parents=True)
    (out / cell_id / "cell.json").write_text(json.dumps(cell), encoding="utf-8")


def _expected(tmp_path: Path) -> Path:
    path = tmp_path / "expected.json"
    cells = {"claude-packed-user": {}, "claude-packed-project": {}, "claude-normal-user": {}}
    path.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    return path


def test_a_run_writes_one_predicate_and_the_packed_digests_it_attests(tmp_path: Path) -> None:
    out, dest = tmp_path / "rh", tmp_path / "records"
    _packed_cell(out, "claude-packed-project", "d" * 64)
    (out / "claude-normal-user").mkdir(parents=True)
    (out / "claude-normal-user" / "cell.json").write_text(json.dumps(_cell("LOADS")), "utf-8")

    records = er.write_bundle(
        out,
        dest,
        harness="claude",
        pin="2.1.326",
        session=True,
        expected=_expected(tmp_path),
        token=_TOKEN,
        now=NOW,
    )

    assert {r["cell"]: r["status"] for r in records} == {
        "claude-packed-project": "loads",
        "claude-packed-user": "missing",
    }
    predicate = json.loads((dest / "records.json").read_text(encoding="utf-8"))
    assert predicate == {"schema": 1, "records": records}
    assert (dest / "subjects.txt").read_text(
        encoding="utf-8"
    ) == f"{'d' * 64}  claude-packed-project\n"


def test_a_run_whose_records_carry_the_token_writes_nothing(tmp_path: Path) -> None:
    out, dest = tmp_path / "rh", tmp_path / "records"
    _packed_cell(out, "claude-packed-project", "d" * 64, token=_TOKEN)

    with pytest.raises(er.EvidenceError, match="token"):
        er.write_bundle(
            out,
            dest,
            harness="claude",
            pin="2.1.326",
            session=True,
            expected=_expected(tmp_path),
            token=_TOKEN,
            now=NOW,
        )
    assert not dest.exists()


def test_only_an_allowlisted_packed_artifact_is_ever_built() -> None:
    assert packed_cells.selected_artifact(None) == "rh-probe"
    assert packed_cells.selected_artifact("rh-probe") == "rh-probe"
    for name in ("../evil", "https://example.com/x.zip", "rh-probe "):
        with pytest.raises(ValueError, match=r"not in packed_artifacts\.json"):
            packed_cells.selected_artifact(name)


def test_the_bundle_digest_is_the_sha256_of_its_deterministic_tar(tmp_path: Path) -> None:
    """QL fold 3: the attested subject is a file `gh attestation verify` can digest."""
    import hashlib

    bundle = tmp_path / "rh-probe-1.0.0"
    (bundle / "skills").mkdir(parents=True)
    (bundle / "skills" / "SKILL.md").write_text("a", "utf-8")
    first = packed_cells.bundle_digest(bundle, tmp_path)
    tar = tmp_path / "rh-probe-1.0.0.tar"
    assert first == hashlib.sha256(tar.read_bytes()).hexdigest()

    rebuilt = tmp_path / "again.tar"
    assert er.bundle_tar(bundle, rebuilt) == first
    assert rebuilt.read_bytes() == tar.read_bytes()

    (bundle / "skills" / "SKILL.md").write_text("b", "utf-8")
    changed = packed_cells.bundle_digest(bundle, tmp_path)
    (bundle / "skills" / "SKILL.md").rename(bundle / "skills" / "OTHER.md")
    (bundle / "skills" / "OTHER.md").write_text("a", "utf-8")
    renamed = packed_cells.bundle_digest(bundle, tmp_path)
    assert len({first, changed, renamed}) == 3


def test_a_bundle_changed_after_packing_is_never_installed(tmp_path: Path) -> None:
    cell = packed_cells.PackedCell(tmp_path / "rh", "claude", "packed", "project")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "plugin.json").write_text("{}", "utf-8")
    cell.evidence["artifact"] = {
        "name": "rh-probe",
        "sha256": packed_cells.bundle_digest(bundle, cell.tars),
    }
    (bundle / "plugin.json").write_text('{"swapped": true}', "utf-8")

    assert cell.apm_install(bundle) is False
    assert cell.evidence["apm_error"] == "the packed bundle changed before install"
    # The refusal keeps the evidence: the saved tar still verifies against the record.
    assert sorted(p.name for p in cell.tars.iterdir()) == ["bundle.tar"]
    saved = (cell.tars / "bundle.tar").read_bytes()
    assert hashlib.sha256(saved).hexdigest() == cell.evidence["artifact"]["sha256"]


def test_a_token_past_the_reason_cut_still_writes_nothing(tmp_path: Path) -> None:
    """The scan reads the whole reason before it is cut, so a token straddling the cut is caught."""
    out, dest = tmp_path / "rh", tmp_path / "records"
    _packed_cell(out, "claude-packed-project", "d" * 64, token=_TOKEN, pad=290)

    with pytest.raises(er.EvidenceError, match="token"):
        er.write_bundle(
            out,
            dest,
            harness="claude",
            pin="2.1.326",
            session=True,
            expected=_expected(tmp_path),
            token=_TOKEN,
            now=NOW,
        )
    assert not dest.exists()


def test_the_attest_job_merges_every_jobs_records_into_one_predicate(tmp_path: Path) -> None:
    jobs = []
    for harness, digest in (("claude", "d" * 64), ("copilot", "e" * 64)):
        out, dest = tmp_path / harness / "rh", tmp_path / harness / "records"
        _packed_cell(out, f"{harness}-packed-project", digest)
        er.write_bundle(
            out,
            dest,
            harness=harness,
            pin="2.1.326" if harness == "claude" else "1.0.122",
            session=True,
            expected=_expected(tmp_path),
            token=_TOKEN,
            now=NOW,
        )
        jobs.append(dest)

    count = er.merge_bundles(jobs, tmp_path / "merged")

    merged = json.loads((tmp_path / "merged" / "records.json").read_text(encoding="utf-8"))
    assert count == 2
    assert sorted(r["cell"] for r in merged["records"]) == [
        "claude-packed-project",
        "claude-packed-user",
        "copilot-packed-project",
    ]
    assert (tmp_path / "merged" / "subjects.txt").read_text(encoding="utf-8").splitlines() == [
        f"{'d' * 64}  claude-packed-project",
        f"{'e' * 64}  copilot-packed-project",
    ]


def test_a_records_file_of_another_schema_is_never_attested(tmp_path: Path) -> None:
    (tmp_path / "job").mkdir()
    (tmp_path / "job" / "records.json").write_text('{"schema": 2, "records": []}', "utf-8")

    with pytest.raises(er.EvidenceError, match="schema 1"):
        er.merge_bundles([tmp_path / "job"], tmp_path / "merged")


WORKFLOW = Path(__file__).parents[3] / ".github" / "workflows" / "real-harness.yml"


def _workflow() -> dict:
    import yaml

    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_attest_job_holds_only_what_signing_needs() -> None:
    """QL criteria 2-3: a main-only environment, least privilege, no Copilot token."""
    job = _workflow()["jobs"]["attest"]

    assert job["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    assert job["environment"] == "real-harness"
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "github.event_name != 'pull_request'" in job["if"]
    text = json.dumps(job)
    assert "COPILOT" not in text and "github.token" not in text and "secrets." not in text
    (attest,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/attest@")]
    assert attest["with"]["predicate-type"] == er.PREDICATE_TYPE


def test_no_job_can_run_a_pull_request_target_or_an_unpinned_action() -> None:
    """QL criteria 1 and 5: no pull_request_target, every action pinned by commit SHA."""
    import re

    text = WORKFLOW.read_text(encoding="utf-8")
    triggers = _workflow()[True]  # YAML 1.1 reads the `on:` key as True

    assert "pull_request_target" not in triggers
    uses = re.findall(r"uses:\s*([^\s#]+)", text)
    assert uses
    assert [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u)] == []


def test_the_dispatch_input_selects_only_an_allowlisted_packed_artifact() -> None:
    """QL criterion 1: a choice from packed_artifacts.json, never free text."""
    spec = _workflow()[True]["workflow_dispatch"]["inputs"]["packed_artifact"]

    assert spec["type"] == "choice"
    assert set(spec["options"]) <= set(packed_cells.allowed_artifacts())
    assert spec["default"] in packed_cells.allowed_artifacts()


def test_the_documented_read_back_pins_the_signer_workflow_and_main() -> None:
    """QL: a copied read-back command must reject a branch PR's attestation too."""
    docs = WORKFLOW.parents[2] / "docs" / "src" / "content" / "docs" / "contributing"
    for text in (
        WORKFLOW.read_text(encoding="utf-8"),
        (docs / "integration-testing.md").read_text(encoding="utf-8"),
    ):
        command = " ".join(text.replace("#", " ").split())
        assert "--signer-workflow microsoft/apm/.github/workflows/real-harness.yml" in command
        assert "--source-ref refs/heads/main" in command
        assert f"--predicate-type {er.PREDICATE_TYPE}" in command
        assert "evidence_record.py bundle-tar" in command
        assert re.search(r"gh attestation verify \S+\.tar ", command), command


def test_the_records_are_scanned_with_the_token_the_probe_step_holds() -> None:
    """QL criteria 3-4: the records step scans with the same token expression as the probe."""
    steps = {s.get("name"): s for s in _workflow()["jobs"]["probe"]["steps"]}

    probe_token = steps["Probe every cell"]["env"]["COPILOT_TOKEN"]
    assert steps["Write evidence records"]["env"]["COPILOT_TOKEN"] == probe_token
    assert "evidence_record.py records" in steps["Write evidence records"]["run"]


@pytest.mark.parametrize(
    ("cell_id", "env", "scope"),
    [
        ("claude-strict-remote-only-apm-project-cold", "strict-remote-only-apm", "project"),
        ("copilot-upgrade-rollback-frozen-project", "upgrade-rollback-frozen", "project"),
        ("claude-packed-user", "packed", "user"),
    ],
    ids=["strict-cache-suffix", "upgrade-step", "packed"],
)
def test_a_missing_cell_id_is_read_against_the_known_scopes(
    cell_id: str, env: str, scope: str
) -> None:
    record = er.missing_record(cell_id, artifact=ARTIFACT, run=RUN, pin="2.1.326", now=NOW)

    assert (record["cell"], record["env"], record["scope"]) == (cell_id, env, scope)


def test_a_missing_record_reads_missing_never_expired() -> None:
    """A missing cell never shows as an old load, whether or not its pin is still in the matrix."""
    record = er.missing_record(
        "claude-packed-project", artifact=ARTIFACT, run=RUN, pin="2.1.326", now=NOW
    )

    assert record["harness"]["version"] is None
    assert er.evidence_status(record, now=NOW, pinned=PINNED) == "missing"
    assert er.evidence_status(record, now=NOW, pinned=set()) == "missing"
    assert not er.is_full_load(record, now=NOW, pinned=PINNED)


@pytest.mark.parametrize(
    ("tail", "status"),
    [("Error: No authentication information found.", "blocked"), ("", "partial")],
    ids=["auth-failed", "no-model-reply"],
)
def test_a_copilot_session_load_without_a_model_reply_is_never_a_full_load(
    tail: str, status: str
) -> None:
    """probe.check fails these when a token was provided; the record says so too."""
    cell = _cell("LOADS", harness="copilot")
    cell["signals"] = {"mcp_initialized": True, "model_reply_tool_ok": False}
    cell["evidence"] = {"screen_tail": tail}

    record = er.build_record(cell, artifact=ARTIFACT, run=RUN, pin="1.0.122", session=True, now=NOW)

    assert record["status"] == status
    assert not er.is_full_load(record, now=NOW, pinned=PINNED)


def test_a_model_reply_beside_a_rate_limit_is_never_credited() -> None:
    """Copilot thread on #6822: the auth blockers are judged before the reply signal,
    with probe's own predicate, so a durable record never credits a blocked session."""
    cell = _cell("LOADS", harness="copilot")
    cell["signals"] = {"mcp_initialized": True, "model_reply_tool_ok": True}
    cell["evidence"] = {"screen_tail": "RH_PROBE_TOOL_OK\nError: rate limit exceeded"}

    record = er.build_record(cell, artifact=ARTIFACT, run=RUN, pin="1.0.122", session=True, now=NOW)

    assert record["status"] == "blocked"
    assert not er.is_full_load(record, now=NOW, pinned=PINNED)


def test_a_copilot_session_load_with_a_model_reply_is_a_full_load() -> None:
    cell = _cell("LOADS", harness="copilot")
    cell["signals"] = {"mcp_initialized": True, "model_reply_tool_ok": True}

    record = er.build_record(cell, artifact=ARTIFACT, run=RUN, pin="1.0.122", session=True, now=NOW)

    assert record["status"] == "loads"


def test_a_base64_token_wrapped_at_76_columns_is_refused() -> None:
    record = _record()
    blob = base64.b64encode(("x" * 40 + _TOKEN + "y" * 40).encode()).decode()
    record["reason"] = "\n".join(blob[i : i + 76] for i in range(0, len(blob), 76))

    with pytest.raises(er.EvidenceError, match="token"):
        er.public_text(record, _TOKEN)


def test_a_failed_pack_is_an_error_with_no_digest_never_missing(tmp_path: Path) -> None:
    """QL fold 1: a packed cell that wrote a result keeps its verdict and reason."""
    out, dest = tmp_path / "rh", tmp_path / "records"
    cell = {**_cell("ERROR", env="packed"), "cell": "claude-packed-project", "scope": "project"}
    cell["reason"] = "apm install: apm pack exit 1: Error: apm.lock.yaml not found"
    cell["evidence"] = {"apm_error": "apm pack exit 1"}
    (out / "claude-packed-project").mkdir(parents=True)
    (out / "claude-packed-project" / "cell.json").write_text(json.dumps(cell), "utf-8")

    records = er.write_bundle(
        out,
        dest,
        harness="claude",
        pin="2.1.326",
        session=True,
        expected=_expected(tmp_path),
        token=_TOKEN,
        now=NOW,
    )

    (failed,) = [r for r in records if r["cell"] == "claude-packed-project"]
    assert (failed["status"], failed["artifact"]["sha256"]) == ("error", None)
    assert "apm pack exit 1" in failed["reason"]
    assert "claude-packed-project" not in (dest / "subjects.txt").read_text(encoding="utf-8")


def _packed_signals(**overrides: bool) -> dict:
    sig = {
        "hook_fired": True,
        "mcp_initialized": True,
        "mcp_tools_listed": True,
        "list_mcp_spawned": True,
        "tui_skill": True,
        "details_listed": True,
    }
    return {**sig, **overrides}


def test_a_packed_claude_cell_without_its_skill_never_loads(tmp_path: Path) -> None:
    """QL fold 2: a full load needs the skill, the hook and the MCP server."""
    cell = packed_cells.PackedCell(tmp_path / "rh", "claude", "packed", "project")

    assert cell.verdict(_packed_signals())[0] == "LOADS"
    verdict, reason = cell.verdict(_packed_signals(tui_skill=False))
    assert verdict == "PARTIAL"
    assert "tui_skill" in reason


@pytest.mark.parametrize("env", ["packed", "packed-declared"])
@pytest.mark.parametrize(
    ("scope", "listed", "verdict"),
    [("project", True, "LOADS"), ("project", False, "PARTIAL"), ("user", False, "LOADS")],
    ids=["project-listed", "project-unlisted", "user-unlisted"],
)
def test_a_packed_claude_project_cell_loads_only_when_plugin_details_lists_it(
    tmp_path: Path, env: str, scope: str, listed: bool, verdict: str
) -> None:
    """#7186 (QL): at project scope `claude plugin details` must list the packed plugin
    for LOADS, else PARTIAL. User scope lists no APM plugin, so it never gates there."""
    cell = packed_cells.PackedCell(tmp_path / "rh", "claude", env, scope)

    got, reason = cell.verdict(_packed_signals(details_listed=listed))

    assert got == verdict, reason
    assert ("missing: details_listed" in reason) is (verdict == "PARTIAL"), reason


def test_the_bundle_tar_is_byte_identical_across_copies_and_clocks(tmp_path: Path) -> None:
    """QL: the attested tar verifies on any machine: order, times, owners, modes and format fixed."""
    import os
    import shutil
    import tarfile

    first = tmp_path / "a" / "rh-probe-1.0.0"
    (first / "skills" / "s").mkdir(parents=True)
    (first / "skills" / "s" / "SKILL.md").write_text("skill", "utf-8")
    (first / "skills" / "s" / "probe.js").write_text("js", "utf-8")
    (first / "plugin.json").write_text("{}", "utf-8")
    second = tmp_path / "b" / "elsewhere" / "rh-probe-1.0.0"
    shutil.copytree(first, second)
    for offset, root in ((1_000_000, first), (2_000_000, second)):
        for path in root.rglob("*"):
            os.utime(path, (offset, offset + 7))

    one = er.bundle_tar(first, tmp_path / "one.tar")
    two = er.bundle_tar(second, tmp_path / "two.tar")

    assert one == two
    assert (tmp_path / "one.tar").read_bytes() == (tmp_path / "two.tar").read_bytes()
    with tarfile.open(tmp_path / "one.tar") as tar:
        members = tar.getmembers()
    # Written as USTAR: no member carries PAX headers (no extended times or names).
    assert [m.pax_headers for m in members] == [{} for _ in members]
    assert [m.name for m in members] == sorted(m.name for m in members)
    assert {(m.mtime, m.uid, m.gid, m.uname, m.gname) for m in members} == {(0, 0, 0, "", "")}
    assert {m.mode for m in members} <= {0o644, 0o755}


def test_a_negative_only_run_still_attests_its_records_file(tmp_path: Path) -> None:
    """Copilot thread on #6822: with no packed digest, the records file is the subject."""
    import hashlib

    out, dest = tmp_path / "rh", tmp_path / "job"
    out.mkdir()
    er.write_bundle(
        out,
        dest,
        harness="claude",
        pin="2.1.326",
        session=True,
        expected=_expected(tmp_path),
        token=_TOKEN,
        now=NOW,
    )

    count = er.merge_bundles([dest], tmp_path / "merged")

    records = tmp_path / "merged" / "records.json"
    digest = hashlib.sha256(records.read_bytes()).hexdigest()
    assert count == 1
    assert (tmp_path / "merged" / "subjects.txt").read_text(encoding="utf-8") == (
        f"{digest}  records.json\n"
    )
    # The documented read-back rebuilds those bytes from the attestation's predicate.
    rebuilt = tmp_path / "readback" / "records.json"
    predicate = json.loads(records.read_text(encoding="utf-8"))
    assert er.records_file(predicate, rebuilt) == digest
    assert rebuilt.read_bytes() == records.read_bytes()
    assert {r["status"] for r in predicate["records"]} == {"missing"}


def test_a_successful_cells_tar_survives_the_install_cleanup(tmp_path: Path) -> None:
    """Copilot thread on #6822: execute() deletes plugin.parent after a good install, so the
    attested tar must live elsewhere, where the workflow stages it."""
    import fnmatch
    import hashlib
    import shutil

    out = tmp_path / "rh"
    cell = packed_cells.PackedCell(out, "claude", "packed", "project")
    bundle = cell.root / "dist" / "rh-probe-1.0.0"
    (bundle / "skills").mkdir(parents=True)
    (bundle / "skills" / "SKILL.md").write_text("a", "utf-8")
    digest = packed_cells.bundle_digest(bundle, cell.tars)

    shutil.rmtree(bundle.parent)  # what probe.Cell.execute does after apm_install

    tar = cell.tars / "rh-probe-1.0.0.tar"
    assert tar.is_file()
    assert hashlib.sha256(tar.read_bytes()).hexdigest() == digest
    staged = tar.relative_to(out).as_posix()
    globs = WORKFLOW.read_text(encoding="utf-8").split("for path in ", 1)[1].split("; do", 1)[0]
    assert any(fnmatch.fnmatch(staged, g) for g in globs.replace("\\", " ").split()), staged


def test_the_records_file_digest_is_the_same_on_every_os(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copilot thread on #6822: the attested files are written as LF bytes, so a Windows
    text-mode newline translation (emulated here at the pathlib boundary) changes nothing."""
    import hashlib

    real_write_text = Path.write_text

    def windows_text_mode(self, data, encoding=None, errors=None, newline=None):
        translated = data.replace("\n", "\r\n") if newline is None else data
        return real_write_text(self, translated, encoding=encoding, errors=errors, newline="")

    monkeypatch.setattr(Path, "write_text", windows_text_mode)
    out, dest = tmp_path / "rh", tmp_path / "job"
    _packed_cell(out, "claude-packed-project", "d" * 64)
    er.write_bundle(
        out,
        dest,
        harness="claude",
        pin="2.1.326",
        session=True,
        expected=_expected(tmp_path),
        token=_TOKEN,
        now=NOW,
    )
    er.merge_bundles([dest], tmp_path / "merged")
    negative = tmp_path / "negative-out"
    negative.mkdir()
    er.write_bundle(
        negative,
        tmp_path / "negative-job",
        harness="claude",
        pin="2.1.326",
        session=True,
        expected=_expected(tmp_path),
        token=_TOKEN,
        now=NOW,
    )
    er.merge_bundles([tmp_path / "negative-job"], tmp_path / "negative-merged")

    for folder in ("job", "merged", "negative-job", "negative-merged"):
        for name in ("records.json", "subjects.txt"):
            assert b"\r\n" not in (tmp_path / folder / name).read_bytes(), (folder, name)
    records = (tmp_path / "negative-merged" / "records.json").read_bytes()
    subject = (tmp_path / "negative-merged" / "subjects.txt").read_text(encoding="utf-8")
    assert subject == f"{hashlib.sha256(records).hexdigest()}  records.json\n"


@pytest.mark.parametrize(
    ("env", "declared"), [("packed-declared", True), ("packed", False)], ids=["declared", "control"]
)
def test_the_packed_declared_cell_installs_through_the_declared_route(
    tmp_path: Path, env: str, declared: bool
) -> None:
    """#6823: the packed-declared cell installs a Claude bundle at user scope the way
    `apm pack`'s share line says (declared in ~/.apm/apm.yml); `packed` stays imperative."""
    import subprocess

    calls: list[list[str]] = []

    class Recording(packed_cells.PackedCell):
        def run(self, step, argv, cwd, **_kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")

    cell = Recording(tmp_path / "rh", "claude", env, "user")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "plugin.json").write_text("{}", "utf-8")
    cell.evidence["artifact"] = {
        "name": "rh-probe",
        "sha256": packed_cells.bundle_digest(bundle, cell.tars),
    }

    cell.apm_install(bundle)

    install = calls[0]
    manifest = cell.home / ".apm" / "apm.yml"
    assert (str(bundle) not in install) is declared, install
    assert (manifest.is_file() and f"- {bundle}" in manifest.read_text("utf-8")) is declared
