"""Wire the OCI source into ``apm install`` (#6989 steps 5-7).

The resolve callback hands every ``source == "oci"`` dependency to
:func:`download_oci_dependency`. It never reaches the git downloader:

1. build :class:`~apm_cli.deps.oci.install.OciSettings` from user scope plus the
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
import os
import threading
import time
from pathlib import Path
from typing import Any

import click

RECEIPTS_FILE = "oci-receipts.jsonl"
OUTCOMES_FILE = "oci-outcomes.json"
_META_KEY = "apm.oci.override"
_lock = threading.Lock()


# --------------------------------------------------------------------------- CLI options


def _remember(ctx: click.Context, param: click.Parameter, value: Any) -> Any:
    ctx.meta.setdefault(_META_KEY, {})[param.name] = value
    return value


def oci_override_options(func):
    """``--override CODE --digest D --reason TEXT`` for ``apm install`` (stored in ctx.meta)."""
    for opt in reversed(
        (
            click.option(
                "--override",
                "oci_override",
                type=click.Choice(["withdrawn", "unknown"]),
                expose_value=False,
                callback=_remember,
                help="Waive one OCI status outcome (withdrawn or unknown) for one digest; recorded locally.",
            ),
            click.option(
                "--digest",
                "oci_override_digest",
                metavar="SHA256",
                expose_value=False,
                callback=_remember,
                help="The sha256 digest the --override applies to.",
            ),
            click.option(
                "--reason",
                "oci_override_reason",
                metavar="TEXT",
                expose_value=False,
                callback=_remember,
                help="Why the --override is needed (written to the audit receipt).",
            ),
            # Never given on the command line, so click processes it after the
            # three above and it can validate them together (exit 2 on misuse).
            click.option(
                "--oci-override-check",
                hidden=True,
                expose_value=False,
                callback=lambda ctx, _p, _v: requested_overrides(ctx),
            ),
        )
    ):
        func = opt(func)
    return func


def requested_overrides(ctx: click.Context | None = None) -> tuple[Any, ...]:
    """The validated ``--override`` of the current command, or ``()``."""
    ctx = ctx or click.get_current_context(silent=True)
    meta = (ctx.find_root().meta if ctx else {}).get(_META_KEY) or {}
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


def _settings(ctx: Any):
    """Settings for this install, built once per context."""
    cached = getattr(ctx, "_oci_settings", None)
    if cached is not None:
        return cached
    from ..deps.oci.config import load_oci_settings

    settings = load_oci_settings(
        offline=bool(getattr(ctx, "offline", False)), overrides=requested_overrides()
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
    """Append one audit receipt; when *fail_code* is set, refuse (raise) if it cannot be written."""
    from ..deps.oci.outcomes import OciError

    path = _local_state(ctx) / RECEIPTS_FILE
    line = json.dumps(record, sort_keys=True) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(path, "a", encoding="utf-8") as fh:  # sealed-source-exempt: receipt append
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        if fail_code is None:
            return
        raise OciError(
            fail_code,
            f"the override was not applied: cannot write its audit receipt to {path} "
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
        if code is OciOutcome.OK and status is not None
        else pilot_code(code),
        "decision": "allow" if code in (OciOutcome.OK, OciOutcome.OVERRIDE_RECORDED) else "block",
        "status": {
            "result": getattr(getattr(status, "result", None), "value", None),
            "problem": getattr(getattr(status, "problem", None), "value", None),
        },
        "override": override,
        "detail": detail,
    }


def record_outcome(ctx: Any, record: dict) -> None:
    """Keep the outcome on ctx and in ``.apm-local/oci-outcomes.json``; print it in verbose mode."""
    with _lock:
        outcomes = getattr(ctx, "oci_outcomes", None)
        if outcomes is None:
            outcomes = {}
            with contextlib.suppress(AttributeError):
                ctx.oci_outcomes = outcomes
        outcomes[record["ref"]] = record
        _write_outcomes(ctx, outcomes)
    logger = getattr(ctx, "logger", None)
    if logger is not None and getattr(logger, "verbose", False):
        logger.verbose_detail("oci-outcome " + json.dumps(record, sort_keys=True))


def _write_outcomes(ctx: Any, outcomes: dict) -> None:
    """Replace ``.apm-local/oci-outcomes.json`` atomically: one document per install run."""
    from ..utils.atomic_io import atomic_write_text

    path = _local_state(ctx) / OUTCOMES_FILE
    document = {"dependencies": sorted(outcomes.values(), key=lambda r: r["ref"])}
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(document, indent=2, sort_keys=True) + "\n")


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


def download_oci_dependency(ctx: Any, dep_ref: Any, replacement_path: Path) -> Path:
    """Fetch, verify, record and materialize one oci:// dependency.

    Raises ``OciError`` on refusal; the resolve callback's failure path turns
    it into one ``[x]`` line naming the outcome code. Nothing is written into
    *replacement_path* unless every check passed.
    """
    from ..deps.oci.install import fetch_verified, materialize
    from ..deps.oci.outcomes import OciError, OciOutcome

    ref = oci_reference_of(dep_ref)
    try:
        fetched = fetch_verified(ref, _settings(ctx))
    except OciError as exc:
        status = getattr(exc, "status", None)
        record_outcome(
            ctx, outcome_record(dep_ref, ref.digest, exc.outcome.value, exc.detail, status)
        )
        raise
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    override = None
    if fetched.override is not None:
        override = {
            "code": fetched.override.code.value,
            "digest": ref.digest,
            "reason": fetched.override.reason,
            "who": os.environ.get("USER") or os.environ.get("USERNAME") or "unknown",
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
                "when": now,
                "why": override["reason"],
            },
            fail_code=fetched.override.code,
        )
    if fetched.served_by.split("://", 1)[-1] != ref.registry:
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
    materialize(fetched.artifact, Path(replacement_path))
    outcome = OciOutcome.OVERRIDE_RECORDED if fetched.override else OciOutcome.OK
    record_outcome(
        ctx,
        outcome_record(
            dep_ref, ref.digest, outcome.value, fetched.evidence.detail, fetched.status, override
        ),
    )
    return Path(replacement_path)
