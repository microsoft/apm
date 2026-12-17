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
_SCOPES = ("user", "project")
_EXACT = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")
# What a public record may never carry (it lands in a public transparency log).
_HOME_PATH = re.compile(
    r"(/home/|/Users/|/root/|~/"  # POSIX homes (case as written)
    r"|(?i:[A-Z]:[\\/]+Users[\\/])"  # Windows drive homes, either slash
    r"|(?<!:)[\\/]{2}[^\\/\s]+[\\/]+(?i:home|users)[\\/])"  # UNC homes, not a URL
)
_REASON_LIMIT = 300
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
        "status": _session_status(cell, session=session),
        "verdict": cell.get("verdict"),
        "reason": str(cell.get("reason", "")),
        "signals": {k: v for k, v in (cell.get("signals") or {}).items() if isinstance(v, bool)},
    }


def _session_status(cell: dict, *, session: bool) -> str:
    """The cell's status; a Copilot session load needs an authenticated model reply.

    probe.check fails a Copilot LOADS without that proof when a token was provided;
    such a cell proved startup signals only, never a full load. The judgment is
    probe's own (``unauthenticated_session``: auth blockers first, then the reply),
    so a reply printed beside a rate-limit error is never credited (#5752).
    """
    status = status_of(cell.get("verdict"), session=session)
    if status != LOADS or cell.get("harness") != "copilot":
        return status
    why = _probe().unauthenticated_session(cell)
    if why is not None:
        return "blocked" if why.startswith("harness auth failed") else "partial"
    signals = cell.get("signals") or {}
    proven = (
        signals.get("model_reply_tool_ok") is True or signals.get("session_authenticated") is True
    )
    return status if proven else "partial"


def _probe():
    """The probe module: one owner for what proves a session (stdlib only, like this one)."""
    try:
        from . import probe
    except ImportError:  # run as scripts/real_harness/evidence_record.py
        import probe  # type: ignore[no-redef]
    return probe


def missing_record(cell_id: str, *, artifact: dict, run: dict, pin: str, now: datetime) -> dict:
    """The record of an expected cell that wrote no result."""
    harness, *parts = cell_id.split("-")
    # The scope is the last known scope segment; a strict cell adds a cache state
    # after it (claude-strict-remote-only-apm-project-cold).
    at = max((i for i, part in enumerate(parts) if part in _SCOPES), default=len(parts))
    env, scope = "-".join(parts[:at]), (parts[at] if at < len(parts) else "")
    record = build_record(
        {"cell": cell_id, "harness": harness, "env": env, "scope": scope, "verdict": None},
        artifact={**artifact, "sha256": None},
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
        for path in sorted(
            [*out.glob("*/cell.json"), *out.glob("*/*/cell.json")], key=lambda p: p.as_posix()
        )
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
    artifact = record.get("artifact") or {}
    if not isinstance(harness, dict) or not isinstance(artifact, dict):
        return "error"  # malformed: never raised on, never a load (#5752)
    if _recorded(record) is None:
        return "error"
    if status == "missing":
        # Missing evidence stays missing, never an old load, pinned or not (#5752).
        return status
    if status == LOADS and not _SHA256.match(str(artifact.get("sha256") or "")):
        # A load names the bytes it loaded; without a digest it proves nothing.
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


def accepted_attestation(verified: dict) -> list[dict] | None:
    """The records of one ``gh attestation verify --format json`` entry, or None.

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
    predicate = statement.get("predicate") or {}
    records = predicate.get("records") if predicate.get("schema") == SCHEMA else None
    if not isinstance(records, list):
        return None
    return [record for record in records if isinstance(record, dict)]


def records_for(records: list[dict], sha256: str) -> list[dict]:
    """The records of the artifact with digest *sha256*."""
    return [r for r in records if (r.get("artifact") or {}).get("sha256") == sha256]


def public_text(record: dict, token: str) -> str:
    """The record as the JSON a public attestation may carry; raises when it leaks.

    Every decoded string value is checked before anything is cut or encoded, so
    neither JSON escaping (a Windows path's backslashes) nor truncation hides a
    leak. Refused: the token in any form the probe scan matches, a home
    directory path, and an environment dump. Reasons are then cut to
    ``_REASON_LIMIT`` characters.
    """
    try:
        from probe import secret_needles
    except ImportError:  # imported as scripts.real_harness.evidence_record
        from .probe import secret_needles

    raw, encoded = secret_needles(token)
    for value in _strings(record):
        data = value.encode("utf-8")
        joined = data.replace(b"\r", b"").replace(b"\n", b"")  # a wrapped base64 block
        if any(n in data for n in raw) or any(n in data or n in joined for n in encoded):
            raise EvidenceError("the record carries the Copilot token")
        if _HOME_PATH.search(value):
            raise EvidenceError("the record carries a home directory path")
        if _ENV_DUMP.search(value):
            raise EvidenceError("the record carries an environment dump")
    return json.dumps(_cut_reasons(record), indent=2, sort_keys=True) + "\n"


def _strings(value: object):
    """Every string in a decoded JSON value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _cut_reasons(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: item[:_REASON_LIMIT]
            if key == "reason" and isinstance(item, str)
            else _cut_reasons(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_cut_reasons(item) for item in value]
    return value


def _check_artifact(artifact: dict) -> None:
    digest = artifact.get("sha256")
    if digest is not None and not _SHA256.match(str(digest)):
        raise EvidenceError("artifact sha256 must be 64 lowercase hex digits")
    if artifact.get("format") not in FORMATS:
        raise EvidenceError(f"artifact format must be one of {', '.join(FORMATS)}")
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,62}$", str(artifact.get("name", ""))):
        raise EvidenceError("artifact name must be a lowercase slug")


def _version(text: object) -> str:
    """The bare version of a ``<harness> --version`` first line (``2.1.326 (Claude Code)``)."""
    match = re.search(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", str(text or ""))
    return match.group(0) if match else ""


def _packed_format(cell: dict) -> str:
    """The plugin format a packed cell packs: Agent Plugins only for Copilot at user scope."""
    copilot_user = (cell.get("harness"), cell.get("scope")) == ("copilot", "user")
    return "agent-plugin" if copilot_user else "claude-plugin"


def bundle_tar(bundle: Path, out: Path) -> str:
    """Write *bundle* as a deterministic tar at *out*; return the tar's sha256.

    Sorted members, ustar format, mode 0644 or 0755, owner 0, mtime 0, no
    compression: the same bundle bytes always give the same file, so the digest
    an attestation names is the one ``gh attestation verify <tar>`` computes.
    """
    import hashlib
    import io
    import tarfile

    # Bytewise POSIX order on every OS: Path comparison is case-insensitive on Windows.
    files = sorted(
        (p for p in bundle.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(bundle).as_posix(),
    )
    with tarfile.open(out, "w", format=tarfile.USTAR_FORMAT) as tar:
        for path in files:
            data = path.read_bytes()
            info = tarfile.TarInfo(path.relative_to(bundle).as_posix())
            info.size, info.mtime, info.uid, info.gid = len(data), 0, 0, 0
            info.uname = info.gname = ""
            info.mode = 0o755 if os.access(path, os.X_OK) else 0o644
            tar.addfile(info, io.BytesIO(data))
    return hashlib.sha256(out.read_bytes()).hexdigest()


def write_bundle(
    out: Path,
    dest: Path,
    *,
    harness: str,
    pin: str,
    session: bool,
    expected: Path,
    token: str,
    now: datetime,
) -> list[dict]:
    """Write ``records.json`` (the attested predicate) and ``subjects.txt`` for a probe run.

    Records cover the packed cells only (those that carry an ``artifact``); every
    expected packed cell of *harness* that wrote no result is recorded ``missing``.
    The whole predicate passes :func:`public_text` first, or nothing is written.
    """
    run = {
        "id": int(os.environ.get("GITHUB_RUN_ID", "0") or 0),
        "attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", "0") or 0),
        "sha": os.environ.get("GITHUB_SHA", ""),
        "event": os.environ.get("GITHUB_EVENT_NAME", ""),
        "job": os.environ.get("GITHUB_JOB", ""),
    }
    cells = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(
            [*out.glob("*/cell.json"), *out.glob("*/*/cell.json")], key=lambda p: p.as_posix()
        )
    ]
    name = os.environ.get("RH_PACKED_ARTIFACT") or "rh-probe"
    # Every packed cell that wrote a result keeps its verdict: a failed pack is an
    # ERROR with no digest, never `missing` (only a cell with no cell.json is).
    records = [
        build_record(
            cell,
            artifact=(cell.get("evidence") or {}).get("artifact")
            or {"name": name, "format": _packed_format(cell), "sha256": None},
            run=run,
            pin=pin,
            session=session,
            now=now,
        )
        for cell in cells
        if str(cell.get("env") or "").startswith("packed")
        or isinstance((cell.get("evidence") or {}).get("artifact"), dict)
    ]
    seen = {record["cell"] for record in records}
    wanted = json.loads(expected.read_text(encoding="utf-8"))["cells"]
    for cell_id in sorted(wanted):
        if cell_id.startswith(f"{harness}-packed-") and cell_id not in seen:
            fmt = (
                "agent-plugin"
                if (harness, cell_id.rsplit("-", 1)[1]) == ("copilot", "user")
                else "claude-plugin"
            )
            records.append(
                missing_record(
                    cell_id, artifact={"name": name, "format": fmt}, run=run, pin=pin, now=now
                )
            )
    text = public_text({"schema": SCHEMA, "records": records}, token)
    dest.mkdir(parents=True, exist_ok=True)
    _write_lf(dest / "records.json", text)
    subjects = sorted(
        {(r["artifact"]["sha256"], r["cell"]) for r in records if r["artifact"]["sha256"]}
    )
    _write_lf(
        dest / "subjects.txt",
        "".join(f"{digest}  {cell}\n" for digest, cell in subjects),
    )
    return records


def merge_bundles(sources: list[Path], dest: Path) -> int:
    """Merge every job's ``records.json`` into one predicate and one ``subjects.txt``.

    The attesting job holds no Copilot token: the per-job scan already ran with
    it, and the merged predicate is scanned again for home paths and env dumps.
    Returns the number of subjects (packed artifact digests) to attest.
    """
    records: list[dict] = []
    for source in sorted(sources, key=lambda p: p.as_posix()):
        data = json.loads((source / "records.json").read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA or not isinstance(data.get("records"), list):
            raise EvidenceError(f"{source.name}: not a schema {SCHEMA} records file")
        records += data["records"]
    text = public_text({"schema": SCHEMA, "records": records}, "")
    dest.mkdir(parents=True, exist_ok=True)
    _write_lf(dest / "records.json", text)
    subjects = sorted(
        {(r["artifact"]["sha256"], r["cell"]) for r in records if r["artifact"].get("sha256")}
    )
    for digest, _cell in subjects:
        if not _SHA256.match(str(digest)):
            raise EvidenceError("a subject digest is not 64 lowercase hex digits")
    if not subjects:
        # A negative-only run (every packed cell missing or errored, no digest) still
        # leaves a durable record: the records file itself is the attested subject.
        subjects = [(records_file(json.loads(text), dest / RECORDS_SUBJECT), RECORDS_SUBJECT)]
    _write_lf(
        dest / "subjects.txt",
        "".join(f"{digest}  {cell}\n" for digest, cell in subjects),
    )
    return len(subjects)


RECORDS_SUBJECT = "records.json"


def record_sources(root: Path) -> list[Path]:
    """The job record directories the attest job downloaded under *root* (#5752).

    download-artifact extracts a pattern's only match straight into its path and
    several matches into one directory each, so the root is a source when it holds
    ``records.json`` itself. Every subdirectory stays a source: one without its
    records file fails the merge rather than drop a job's evidence.
    """
    if not root.is_dir():
        return []
    found = [root] if (root / "records.json").is_file() else []
    return found + sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.name)


def _write_lf(path: Path, text: str) -> None:
    """Write *text* as UTF-8 bytes with LF only: an attested digest is the same on every OS."""
    path.write_bytes(text.encode("utf-8"))


def records_file(predicate: dict, out: Path) -> str:
    """Write *predicate* as the records file it was attested from; return its sha256.

    The merged records file is ``public_text``'s canonical JSON, so the predicate an
    attestation carries rebuilds the same bytes for ``gh attestation verify <file>``.
    """
    import hashlib

    out.parent.mkdir(parents=True, exist_ok=True)
    _write_lf(out, json.dumps(predicate, indent=2, sort_keys=True) + "\n")
    return hashlib.sha256(out.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Real-harness evidence records (#5752)")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("records", help="write records.json and subjects.txt for a probe run")
    rec.add_argument("out", type=Path)
    rec.add_argument("--dest", type=Path, required=True)
    rec.add_argument("--harness", required=True)
    rec.add_argument("--pin", required=True)
    rec.add_argument("--session", choices=("true", "false"), required=True)
    rec.add_argument("--expected", type=Path, default=Path(__file__).with_name("expected.json"))
    btr = sub.add_parser("bundle-tar", help="rebuild the attested tar of a packed bundle")
    btr.add_argument("bundle", type=Path)
    btr.add_argument("--out", type=Path, required=True)
    rfl = sub.add_parser(
        "records-file", help="rebuild the attested records file from an attestation predicate"
    )
    rfl.add_argument("predicate", type=Path)
    rfl.add_argument("--out", type=Path, required=True)
    src = sub.add_parser("sources", help="list the job record directories under a download root")
    src.add_argument("root", type=Path)
    mrg = sub.add_parser("merge", help="merge job records into one predicate to attest")
    mrg.add_argument("sources", type=Path, nargs="+")
    mrg.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "bundle-tar":
        print(bundle_tar(args.bundle, args.out))
        return 0
    if args.command == "records-file":
        print(records_file(json.loads(args.predicate.read_text(encoding="utf-8")), args.out))
        return 0
    if args.command == "sources":
        for source in record_sources(args.root):
            print(source)
        return 0
    if args.command == "merge":
        try:
            count = merge_bundles(args.sources, args.dest)
        except EvidenceError as exc:
            print(f"[x] nothing to attest: {exc}")
            return 1
        print(f"[i] {count} subject(s) to attest")
        return 0
    try:
        records = write_bundle(
            args.out,
            args.dest,
            harness=args.harness,
            pin=args.pin,
            session=args.session == "true",
            expected=args.expected,
            token=os.environ.get("COPILOT_TOKEN", ""),
            now=datetime.now(UTC),
        )
    except EvidenceError as exc:
        print(f"[x] no evidence record written: {exc}")
        return 1
    for record in records:
        print(f"[i] {record['cell']}: {record['status']}")
    return 0


if __name__ == "__main__":  # the workflow's entry point
    raise SystemExit(main())
