"""Durable evidence records for real-harness runs against a packed plugin (#5752).

Each cell a run probes becomes one record: the packed artifact (name, sha256,
format), the harness and its version, the scope, the trust and policy conditions
the cell ran under, the run that produced it and what the harness reported. The
workflow attests each record against the artifact's digest (predicate type
``PREDICATE_TYPE``), so the record outlives the 14-day log artifact.

Statuses are a closed set. Only ``loads`` is a full load, and only while the
record's harness is still pinned: :func:`evidence_status` reads ``expired``
once the harness version leaves the supported matrix (INT, record 7714752697:
no time-based expiry; :func:`age_days` is shown, never a status), and a record
of a floating pin (``latest``, a range) is never durable evidence. A
record read back from an attestation counts only when this repository's
real-harness workflow on main signed it (:func:`accepted_attestation`).

Stdlib only: the attesting job runs this file and nothing else.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = 1
PREDICATE_TYPE = "https://microsoft.github.io/apm/real-harness-evidence/v1"
REPOSITORY = "microsoft/apm"
SIGNER_WORKFLOW = ".github/workflows/real-harness.yml"
SIGNER_REF = "refs/heads/main"
FORMATS = ("agent-plugin", "claude-plugin")

LOADS = "loads"
STATUSES = (
    LOADS,
    "partial",
    "does-not-load",
    "blocked",
    "error",
    "listing-only",
    "missing",
)
EXPIRED = "expired"
_VERDICT_STATUS = {
    "LOADS": LOADS,
    "PARTIAL": "partial",
    "DOES NOT LOAD": "does-not-load",
    "BLOCKED": "blocked",
    "ERROR": "error",
}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EXACT = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")
# What a public record may never carry (it lands in a public transparency log).
_HOME_PATH = re.compile(r"(/home/|/Users/|[A-Za-z]:\\Users\\|/root/|~/)")
_ENV_DUMP = re.compile(r"\b(?:PATH|HOME|GITHUB_TOKEN|RUNNER_\w+|COPILOT_GITHUB_TOKEN)=")


class EvidenceError(ValueError):
    """A record that must not be written or attested."""


def conditions(env: str) -> dict[str, str]:
    """The trust and policy conditions a cell's env name encodes."""
    trust = "untrusted" if "untrusted" in env else "trusted"
    policy = env[len("strict-") :] if env.startswith("strict-") else "none"
    return {"trust": trust, "policy": policy}


def status_of(verdict: object, *, session: bool) -> str:
    """The record status of a probe verdict.

    A run that could not start a harness session (the token-free Copilot job)
    proves at most a listing: every verdict but ERROR reads ``listing-only``.
    An unknown verdict is an ``error``, never a load.
    """
    status = _VERDICT_STATUS.get(verdict) if isinstance(verdict, str) else None
    if status is None:
        return "error"
    if not session and status != "error":
        return "listing-only"
    return status


def build_record(
    cell: dict, *, artifact: dict, run: dict, pin: str, session: bool, now: datetime
) -> dict:
    """One evidence record for a probed *cell* of *run* against *artifact*.

    *pin* is the workflow matrix's harness version for the job.
    """
    _check_artifact(artifact)
    env = str(cell.get("env", ""))
    return {
        "schema": SCHEMA,
        "artifact": dict(artifact),
        "harness": {
            "name": cell.get("harness"),
            "pin": pin,
            "version": cell.get("harness_version"),
        },
        "cell": cell.get("cell"),
        "scope": cell.get("scope"),
        "env": env,
        "conditions": conditions(env),
        "run": dict(run),
        "recorded_at": now.astimezone(UTC).isoformat(timespec="seconds"),
        "status": status_of(cell.get("verdict"), session=session),
        "verdict": cell.get("verdict"),
        "reason": str(cell.get("reason", ""))[:300],
        "signals": {k: v for k, v in (cell.get("signals") or {}).items() if isinstance(v, bool)},
    }


def missing_record(cell_id: str, *, artifact: dict, run: dict, pin: str, now: datetime) -> dict:
    """The record of an expected cell that wrote no result."""
    harness, _, rest = cell_id.partition("-")
    env, _, scope = rest.rpartition("-")
    record = build_record(
        {"cell": cell_id, "harness": harness, "env": env, "scope": scope, "verdict": None},
        artifact=artifact,
        run=run,
        pin=pin,
        session=True,
        now=now,
    )
    record["status"], record["reason"] = "missing", "the cell wrote no cell.json"
    return record


def build_records(
    out: Path,
    *,
    expected: list[str],
    artifact: dict,
    run: dict,
    pin: str,
    session: bool,
    now: datetime,
) -> list[dict]:
    """Every record of a probe output directory, a ``missing`` one per absent expected cell."""
    cells = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted([*out.glob("*/cell.json"), *out.glob("*/*/cell.json")])
    ]
    records = [
        build_record(cell, artifact=artifact, run=run, pin=pin, session=session, now=now)
        for cell in cells
    ]
    seen = {record["cell"] for record in records}
    records += [
        missing_record(cell_id, artifact=artifact, run=run, pin=pin, now=now)
        for cell_id in expected
        if cell_id not in seen
    ]
    return records


def evidence_status(record: dict, *, now: datetime, pinned: set[tuple[str, str]]) -> str:
    """The status a reader may use: ``expired`` once unpinned, ``error`` when malformed."""
    status = record.get("status")
    if record.get("schema") != SCHEMA or status not in STATUSES:
        return "error"
    harness = record.get("harness") or {}
    if _recorded(record) is None:
        return "error"
    pin = str(harness.get("pin", ""))
    if not _EXACT.match(pin) or _version(harness.get("version")) != pin:
        # A floating pin ('latest', a range) proves only the run that saw it (QL).
        return EXPIRED
    if (harness.get("name"), pin) not in pinned:
        return EXPIRED
    return status


def age_days(record: dict, *, now: datetime) -> int | None:
    """Whole days since the record was written: shown to a reader, never a status."""
    recorded = _recorded(record)
    return None if recorded is None else (now - recorded).days


def _recorded(record: dict) -> datetime | None:
    try:
        recorded = datetime.fromisoformat(str(record.get("recorded_at")))
    except ValueError:
        return None
    return recorded if recorded.tzinfo is not None else None


def is_full_load(record: dict, *, now: datetime, pinned: set[tuple[str, str]]) -> bool:
    """True only for a ``loads`` record of a pinned harness; nothing else is a full load."""
    return evidence_status(record, now=now, pinned=pinned) == LOADS


def accepted_attestation(verified: dict) -> dict | None:
    """The record of one ``gh attestation verify --format json`` entry, or None.

    Only a statement of ``PREDICATE_TYPE`` signed by this repository's
    real-harness workflow on main is accepted: a record another repository or
    workflow attested (a fork can attest) is never evidence.
    """
    result = verified.get("verificationResult") or {}
    statement = result.get("statement") or {}
    certificate = (result.get("signature") or {}).get("certificate") or {}
    signer = f"https://github.com/{REPOSITORY}/{SIGNER_WORKFLOW}@{SIGNER_REF}"
    if statement.get("predicateType") != PREDICATE_TYPE:
        return None
    if certificate.get("sourceRepositoryURI") != f"https://github.com/{REPOSITORY}":
        return None
    if certificate.get("buildSignerURI") != signer:
        return None
    if certificate.get("sourceRepositoryRef") != SIGNER_REF:
        return None
    record = statement.get("predicate")
    return record if isinstance(record, dict) else None


def public_text(record: dict, token: str) -> str:
    """The record as the JSON a public attestation may carry; raises when it leaks.

    Refused: the token in any form the probe scan matches, a home directory
    path, and an environment dump.
    """
    try:
        from probe import secret_needles
    except ImportError:  # imported as scripts.real_harness.evidence_record
        from .probe import secret_needles

    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    data = text.encode("utf-8")
    raw, encoded = secret_needles(token)
    if any(n in data for n in raw) or any(n in data for n in encoded):
        raise EvidenceError("the record carries the Copilot token")
    if _HOME_PATH.search(text):
        raise EvidenceError("the record carries a home directory path")
    if _ENV_DUMP.search(text):
        raise EvidenceError("the record carries an environment dump")
    return text


def _check_artifact(artifact: dict) -> None:
    if not _SHA256.match(str(artifact.get("sha256", ""))):
        raise EvidenceError("artifact sha256 must be 64 lowercase hex digits")
    if artifact.get("format") not in FORMATS:
        raise EvidenceError(f"artifact format must be one of {', '.join(FORMATS)}")
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,62}$", str(artifact.get("name", ""))):
        raise EvidenceError("artifact name must be a lowercase slug")


def _version(text: object) -> str:
    """The bare version of a ``<harness> --version`` first line (``2.1.326 (Claude Code)``)."""
    match = re.search(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", str(text or ""))
    return match.group(0) if match else ""


if __name__ == "__main__":  # pragma: no cover - the workflow's entry point (step 2)
    raise SystemExit(os.EX_USAGE)
