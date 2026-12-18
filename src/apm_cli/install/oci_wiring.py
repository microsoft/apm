"""Wire the OCI source into ``apm install`` (#6989 steps 5-7).

The resolve callback hands every ``source == "oci"`` dependency to
:func:`download_oci_dependency`. It never reaches the git downloader:

1. build :class:`~apm_cli.deps.oci.install.OciSettings` from user scope, the
   ``oci:`` block of the effective org policy (:func:`org_oci_policy`) and the
   ``--override`` waiver given on this command line;
2. :func:`~apm_cli.deps.oci.install.fetch_verified` fetches and verifies in
   memory, in trust order; any refusal raises ``OciError``, which the callback's
   failure path reports as ``[x] ... <outcome-code>: <detail>``;
3. an applied override, and any mirror use, is recorded under the project's
   local deployment state BEFORE anything is written (fail if it cannot be);
4. :func:`~apm_cli.deps.oci.install.materialize` writes the verified payload into
   the staging replacement path; the install pipeline activates it.

Identity is the digest: the lockfile records ``source: oci``,
``resolved_url = oci://<origin>@<digest>`` and ``resolved_hash = <digest>``;
replay always fetches by digest, never by tag.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path
from typing import Any

import click

OUTCOMES_FILE = "oci-outcomes.json"
OCI_OPTIONS_META_KEY = "apm.oci.options"
_lock = threading.Lock()


# --------------------------------------------------------------------------- CLI options
# The click options live in commands/_helpers.py (oci_install_options) so the
# install verb does not import this module; they store their values here.


def oci_option_values(ctx: click.Context | None = None) -> dict[str, Any]:
    """The ``--override/--digest/--reason/--offline`` values of the current command."""
    ctx = ctx or click.get_current_context(silent=True)
    return (ctx.find_root().meta if ctx else {}).get(OCI_OPTIONS_META_KEY) or {}


def requested_overrides(ctx: click.Context | None = None) -> tuple[Any, ...]:
    """The validated ``--override`` of the current command, or ``()``."""
    meta = oci_option_values(ctx)
    code = meta.get("oci_override")
    digest, reason = meta.get("oci_override_digest"), meta.get("oci_override_reason")
    if not code and not digest and not reason:
        return ()
    if not (code and digest and reason and reason.strip()):
        raise click.UsageError("--override needs --digest sha256:<64 hex> and a non-empty --reason")
    from ..deps.oci.client import require_digest
    from ..deps.oci.install import Override
    from ..deps.oci.outcomes import OciError, OciOutcome

    try:
        require_digest(digest)
    except (OciError, ValueError):
        raise click.UsageError(f"--digest {digest!r} is not sha256:<64 lowercase hex>") from None
    return (Override(OciOutcome(code), digest, reason.strip()),)


# --------------------------------------------------------------------------- settings


def org_oci_policy(ctx: Any):
    """The effective org ``oci:`` block for this install, with its source, or ``None``.

    Read through the policy-outcome owner exactly as other install-entry readers
    do: ``--no-policy``, ``APM_POLICY_DISABLE=1``, an unusable policy and
    ``enforcement: off`` apply no org block (the policy gate reports the outcome).
    """
    cached = getattr(ctx, "_oci_org_policy", False)
    if cached is not False:
        return cached
    from ..core.scope import is_user_scope, manifest_root
    from ..deps.oci.org_policy import OrgOciPolicy
    from ..policy.outcome_routing import discover_trust_policy, resolve_trust_policy
    from ..policy.schema import OciPolicy

    org = None
    # --no-policy is refused at install entry under a required admin policy;
    # APM_POLICY_DISABLE=1 reaches discovery, whose "disabled" outcome routes to None.
    if not getattr(ctx, "no_policy", False):
        root = manifest_root(
            Path(getattr(ctx, "project_root", None) or Path.cwd()),
            user_scope=is_user_scope(getattr(ctx, "scope", None)),
        )
        fetch = discover_trust_policy(root)
        policy = resolve_trust_policy(
            root, announce=False, raise_blocking_errors=False, fetch_result=fetch
        )
        if policy is not None and policy.enforcement != "off" and policy.oci != OciPolicy():
            org = OrgOciPolicy(policy.oci, fetch.source or "org policy")
    with contextlib.suppress(AttributeError):  # slotted or frozen test doubles
        ctx._oci_org_policy = org
    return org


def require_valid_oci_settings(ctx: Any = None, declared: tuple = ()) -> None:
    """Refuse bad OCI configuration before any fetch; called only if an oci:// dep is declared.

    A bad ``$APM_HOME/oci.yml``, or one identity *declared* with two digests
    (req-oci-004), exits 2 (usage); an ``--override`` the org policy forbids
    (``oci.allow_overrides: false``) is a policy refusal (exit 1).
    """
    from ..deps.oci.config import load_oci_settings
    from ..deps.oci.org_policy import override_refusal
    from ..deps.oci.outcomes import OciError

    digests: dict[str, set[str]] = {}
    others: dict[str, str] = {}
    for dep in declared:
        if getattr(dep, "source", None) == "oci":
            digests.setdefault(dep.get_unique_key(), set()).add(dep.reference)
        else:
            others.setdefault(dep.get_unique_key(), dep.to_display_reference())
    for identity, pins in sorted(digests.items()):
        if len(pins) > 1:
            raise click.UsageError(
                f"apm.yml declares {identity} with {len(pins)} digests "
                f"({', '.join(sorted(pins))}); keep one"
            )
        if identity in others:  # req-oci-004: one identity never spans two sources
            raise click.UsageError(
                f"apm.yml declares {identity} as {others[identity]} and as "
                f"oci://{identity}@{min(pins)}; one identity cannot come from two "
                "sources, remove one of them"
            )
    org = org_oci_policy(ctx)
    try:
        load_oci_settings(offline=True, org=org)  # reads configuration only
    except OciError as exc:
        raise click.UsageError(f"{exc.outcome.value}: {exc.detail}") from None
    refusal = override_refusal(org, requested_overrides())
    if refusal is not None:
        from .errors import PolicyViolationError

        raise PolicyViolationError(refusal, policy_source=org.source)


def _settings(ctx: Any):
    """Settings for this install, built once per context."""
    cached = getattr(ctx, "_oci_settings", None)
    if cached is not None:
        return cached
    from ..deps.oci.config import load_oci_settings
    from ..deps.oci.org_policy import override_refusal
    from ..deps.oci.outcomes import OciError, OciOutcome

    org = org_oci_policy(ctx)
    overrides = requested_overrides()
    refusal = override_refusal(org, overrides)
    if refusal is not None:  # every entry refuses first; this guards other callers
        raise OciError(overrides[0].code if overrides else OciOutcome.UNKNOWN, refusal)
    settings = load_oci_settings(
        offline=bool(oci_option_values().get("oci_offline")), overrides=overrides, org=org
    )
    with contextlib.suppress(AttributeError):  # slotted or frozen test doubles
        ctx._oci_settings = settings
    return settings


# --------------------------------------------------------------------------- receipts and outcomes


def _local_state(ctx: Any) -> Path:
    from ..core.deployment_ledger import LOCAL_STATE_DIR

    root = Path(getattr(ctx, "project_root", None) or Path.cwd())
    return root / LOCAL_STATE_DIR


def write_receipt(ctx: Any, record: dict[str, Any], *, fail_code: Any = None) -> None:
    """Record one audit receipt through the ledger's owner; with *fail_code*, refuse if it fails."""
    from ..core.deployment_audit_receipts import record_audit_receipt
    from ..deps.oci.outcomes import OciError

    root = Path(getattr(ctx, "project_root", None) or Path.cwd())
    try:
        record_audit_receipt(root, record)
    except OSError as exc:
        if fail_code is None:
            return
        raise OciError(
            fail_code,
            f"the override was not applied: cannot write its audit receipt under {root} "
            f"({exc.__class__.__name__}); nothing was installed",
        ) from None


def outcome_record(
    dep_ref: Any, digest: str | None, outcome: str, detail: str, status=None, override=None
) -> dict:
    """The per-dependency machine-readable outcome (pilot vocabulary + APM codes)."""
    from ..deps.oci.outcomes import OciOutcome, pilot_code

    code = OciOutcome(outcome)
    return {
        "ref": str(dep_ref),
        "digest": digest,
        "outcome": code.value,
        # an allow under on_unknown: warn still reports the pilot's "unknown" (D5 A1)
        "pilot_code": getattr(status, "pilot_code", None)
        if code in (OciOutcome.OK, OciOutcome.STATUS_INVALID) and status is not None
        else pilot_code(code),
        "decision": "allow" if code in (OciOutcome.OK, OciOutcome.OVERRIDE_RECORDED) else "block",
        "status": {
            "result": getattr(getattr(status, "result", None), "value", None),
            "problem": getattr(getattr(status, "problem", None), "value", None),
        },
        "override": override,
        "detail": detail,
    }


def outcome_token(code: str, digest: str | None) -> str:
    """The stable, machine-readable refusal token of one dependency (CNCF pilot reads it)."""
    return f"outcome={code} digest={digest or '-'}"


def record_outcome(ctx: Any, record: dict) -> None:
    """Keep the outcome on ctx and in the requested ``-o`` report; print it in verbose mode.

    ``.apm-local/oci-outcomes.json`` is written only once the install commits
    (:func:`publish_oci_state`): a refused install writes nothing (Law C).
    """
    with _lock:
        outcomes = getattr(ctx, "oci_outcomes", None)
        if outcomes is None:
            outcomes = {}
            with contextlib.suppress(AttributeError):
                ctx.oci_outcomes = outcomes
        outcomes[record["ref"]] = record
        report = oci_option_values().get("oci_output")
        if report:
            _write_outcomes(Path(report), outcomes)
    logger = getattr(ctx, "logger", None)
    if logger is not None and getattr(logger, "verbose", False):
        logger.verbose_detail("oci-outcome " + json.dumps(record, sort_keys=True))


def _write_outcomes(path: Path, outcomes: dict) -> None:
    """Replace the outcomes document at *path* atomically: one document per install run."""
    from ..utils.atomic_io import atomic_write_text

    document = {"dependencies": sorted(outcomes.values(), key=lambda r: r["ref"])}
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(document, indent=2, sort_keys=True) + "\n")


def publish_oci_state(ctx: Any) -> None:
    """Queue this run's good OCI state for the install's commit (Law C, QL carve-out G).

    Called once the run's lockfile is staged. The outcomes document, the held
    status records and the crypto-result cache entries are written only when the
    install is accepted: after the frozen verdict, else once the lockfile commits.
    A run with any refused OCI dependency writes none of them.
    """
    outcomes = getattr(ctx, "oci_outcomes", None)
    settings = getattr(ctx, "_oci_settings", None)
    if not outcomes or getattr(ctx, "dry_run", False):
        return
    if any(record.get("decision") != "allow" for record in outcomes.values()):
        return

    def commit() -> None:
        _write_outcomes(_local_state(ctx) / OUTCOMES_FILE, outcomes)
        if settings is not None:
            with contextlib.suppress(OSError, ValueError):
                if settings.status_store is not None:
                    settings.status_store.commit()
                if settings.cache is not None:
                    settings.cache.commit()

    from ..deps.lockfile_write_authority import after_lockfile_commit
    from .frozen_withdrawal import after_frozen_verdict

    if not after_frozen_verdict(commit):
        after_lockfile_commit(commit)


# --------------------------------------------------------------------------- the callback branch


def oci_reference_of(dep_ref: Any):
    from ..deps.oci.reference import OciReference

    return OciReference(
        host=dep_ref.host,
        port=dep_ref.port,
        repository=dep_ref.repo_url,
        tag=getattr(dep_ref, "oci_tag", None),
        digest=dep_ref.reference,
    )


def stage_oci_dependency(
    ctx: Any, dep_ref: Any, staging_session: Any, install_path: Path, pending: tuple
) -> Path:
    """Resolve-callback branch: stage, fetch+verify+materialize, register the download.

    *pending* is ``(pending_callback_downloads, callback_lock)``. On failure the
    staged candidate is discarded and the error re-raised for the callback's
    failure path.
    """
    downloads, lock = pending
    replacement_path = staging_session.prepare_replacement(install_path)
    try:
        download_oci_dependency(ctx, dep_ref, replacement_path)
    except Exception:
        with contextlib.suppress(OSError, ValueError):  # report the original failure
            staging_session.discard_replacement(replacement_path)
        raise
    with lock:
        downloads[replacement_path] = (dep_ref.get_unique_key(), None)
    return replacement_path


def _write_receipts(ctx: Any, ref: Any, fetched: Any) -> dict[str, Any] | None:
    """Record the override (required) and any mirror fetch; return the override object."""
    from ..deps.oci.install import SERVED_FROM_CACHE

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    override = None
    if fetched.override is not None:
        from ..core.deployment_audit_receipts import self_reported_actor

        who, who_source = self_reported_actor(
            Path(getattr(ctx, "project_root", None) or Path.cwd())
        )
        override = {
            "code": fetched.override.code.value,
            "digest": ref.digest,
            "reason": fetched.override.reason,
            "who": who,
            "when": now,
        }
        write_receipt(
            ctx,
            {
                "kind": "override",
                "code": override["code"],
                "digest": ref.digest,
                "ref": ref.origin,
                "who": override["who"],
                "who_source": who_source,
                "identity": "self-reported",
                "when": now,
                "why": override["reason"],
            },
            fail_code=fetched.override.code,
        )
    if fetched.served_by not in (SERVED_FROM_CACHE, ref.registry) and (
        fetched.served_by.split("://", 1)[-1] != ref.registry
    ):
        write_receipt(
            ctx,
            {
                "kind": "mirror-fetch",
                "origin": ref.registry,
                "served_by": fetched.served_by,
                "digest": ref.digest,
                "when": now,
            },
        )
    return override


# Evidence classes, weakest first (OpenAPM 1.1-02, F11).
EVIDENCE_CLASSES = ("content-only", "manifest-signature")


def evidence_record(fetched: Any) -> dict[str, Any]:
    """The lockfile ``evidence`` object of a verified fetch (F11).

    ``content-only`` names the signed content digest (the signature's subject over
    the payload files) and the payload layer digests; a key fingerprint signer is
    recorded for audit only and is never a trust input.
    """
    from ..deps.oci.trust_oms import SCHEME as CONTENT_ONLY_SCHEME

    if fetched.evidence.scheme == CONTENT_ONLY_SCHEME:
        layers = fetched.artifact.manifest.get("layers") or []
        record: dict[str, Any] = {
            "class": "content-only",
            "signed_content_digest": fetched.evidence.subject_digest,
            "payload_digests": [layer["digest"] for layer in layers],
        }
    else:
        record = {"class": "manifest-signature"}
    signer = fetched.evidence.signer
    if isinstance(signer, str) and signer.startswith("sha256:"):
        record["signer"] = signer
    return record


def _recorded_evidence(ctx: Any, dep_ref: Any) -> dict[str, Any] | None:
    """The evidence the lockfile recorded for *dep_ref*, under a frozen replay only."""
    from .service import InstallService

    lock = InstallService.frozen_replay_lockfile(ctx)
    locked = lock.get_dependency(dep_ref.get_unique_key()) if lock is not None else None
    evidence = getattr(locked, "evidence", None)
    return evidence if isinstance(evidence, dict) else None


def _recorded_payload_withdrawal(ctx: Any, ref: Any, recorded: dict | None):
    """Frozen replay: the recorded content digests are checked before any fetch (req-oci-016)."""
    recorded = recorded or {}
    digests = [recorded.get("signed_content_digest"), *(recorded.get("payload_digests") or [])]
    digests = [d for d in digests if isinstance(d, str) and d]
    if not digests:
        return None
    from datetime import UTC, datetime

    from ..deps.oci.install import check_payload_withdrawal

    return check_payload_withdrawal(ref, digests, _settings(ctx), datetime.now(UTC))


def _refuse_downgrade(ctx: Any, evidence: dict, recorded: dict | None) -> None:
    """Frozen replay fails closed on evidence weaker than the class the lockfile recorded."""
    from ..deps.oci.outcomes import OciError, OciOutcome

    was = (recorded or {}).get("class")
    if was in EVIDENCE_CLASSES and EVIDENCE_CLASSES.index(evidence["class"]) < (
        EVIDENCE_CLASSES.index(was)
    ):
        raise OciError(
            OciOutcome.MISSING_EVIDENCE,
            f"frozen replay found {evidence['class']} evidence; the lockfile recorded {was}",
        )


def download_oci_dependency(ctx: Any, dep_ref: Any, replacement_path: Path) -> Path:
    """Fetch, verify, record and materialize one oci:// dependency.

    Raises ``OciError`` on refusal; the resolve callback's failure path turns
    it into one ``[x]`` line naming the outcome code. Nothing is written into
    *replacement_path* unless every check passed.
    """
    from ..deps.oci.install import fetch_verified, materialize
    from ..deps.oci.outcomes import OciError, OciOutcome

    ref = oci_reference_of(dep_ref)
    fetched = None
    recorded = _recorded_evidence(ctx, dep_ref)
    try:
        payload_override = _recorded_payload_withdrawal(ctx, ref, recorded)
        fetched = fetch_verified(ref, _settings(ctx))
        fetched.override = fetched.override or payload_override
        evidence = evidence_record(fetched)
        _refuse_downgrade(ctx, evidence, recorded)
        override = _write_receipts(ctx, ref, fetched)  # before anything is activated
    except OciError as exc:
        status = getattr(exc, "status", None) or getattr(fetched, "status", None)
        record_outcome(
            ctx, outcome_record(dep_ref, ref.digest, exc.outcome.value, exc.detail, status)
        )
        # Law C (QL carve-out G): a refusal writes no outcome file; its [x] line carries a
        # stable token, and -o/--output FILE the full report.
        refused = OciError(
            exc.outcome, f"{exc.detail} {outcome_token(exc.outcome.value, ref.digest)}"
        )
        refused.status = status
        raise refused from None
    with contextlib.suppress(AttributeError):  # the lockfile phase records it (F11)
        ctx.oci_evidence = {**getattr(ctx, "oci_evidence", {}), dep_ref.get_unique_key(): evidence}
    materialize(fetched.artifact, Path(replacement_path))
    outcome = OciOutcome.OVERRIDE_RECORDED if fetched.override else OciOutcome.OK
    record_outcome(
        ctx,
        outcome_record(
            dep_ref, ref.digest, outcome.value, fetched.evidence.detail, fetched.status, override
        ),
    )
    return Path(replacement_path)
