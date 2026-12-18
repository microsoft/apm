"""Fetch and verify one OCI dependency, in memory, before anything is written (#6989).

Order (each step fails closed, nothing reaches disk until :func:`materialize`):

1. trust rule for the canonical origin (no rule: ``missing-evidence``);
2. withdrawal status (a withdrawn digest costs zero blob downloads);
3. manifest by digest, from the first reachable endpoint (mirrors, then origin);
4. APS manifest profile;
5. ``manifest`` evidence rules: the signature, before config or layer are fetched;
6. config and layer by descriptor, APS config and payload checks in memory;
7. ``oms-payload`` evidence rules: the in-payload signature over the files.

Evidence is discovered at the endpoint that serves the bytes, every time.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from .cached_source import CachedSource
from .client import Descriptor, FetchLimits, OciClient, RegistryEndpoint
from .outcomes import OciError, OciOutcome
from .profile import KIND_SKILL, ApsArtifact, extract_payload, parse_manifest, validate_config
from .reference import OciReference
from .status import (
    StatusDecision,
    StatusPolicy,
    StatusResult,
    StatusSource,
    StatusStore,
    check_status,
)
from .trust import CryptoResultCache, Evidence, TrustRule

OMS_SIGNATURE_PATH = "skill.oms.sig"
SERVED_FROM_CACHE = "cache"


@dataclass(frozen=True)
class Override:
    """A local, recorded waiver of one outcome for one digest (never travels)."""

    code: OciOutcome
    digest: str
    reason: str


@dataclass(frozen=True)
class OciSettings:
    """Everything policy and user configuration decide for an OCI install."""

    trust_rules: Sequence[TrustRule] = ()
    # User rules org policy forbids (deps/oci/org_policy.py RefusedRule): an origin
    # they cover is refused, naming the policy, instead of reading as uncovered.
    refused_rules: Sequence[object] = ()
    public_keys: Mapping[str, bytes] = field(default_factory=dict)
    anchor_certs: tuple[bytes, ...] = ()
    status_source: StatusSource | None = None
    status_store: StatusStore | None = None
    status_policy: StatusPolicy = field(default_factory=StatusPolicy)
    status_verify: Callable[[str, bytes, bytes], bool] | None = None
    mirrors: Mapping[str, Sequence[str]] = field(default_factory=dict)
    fallback_to_origin: bool = True
    overrides: Sequence[Override] = ()
    offline: bool = False
    credentials: object | None = None
    allow_host: Callable[[str], bool] | None = None
    limits: FetchLimits = field(default_factory=FetchLimits)
    cache: CryptoResultCache | None = None
    blob_store: object | None = None  # cache/oci_blob_store.OciBlobStore; None when caching is off


@dataclass
class OciFetch:
    """A verified artifact, held in memory, plus what was decided about it."""

    reference: OciReference
    artifact: ApsArtifact
    evidence: Evidence
    status: StatusDecision
    served_by: str
    override: Override | None = None
    requests: int = 0


class _EvidenceAdapter:
    """Presents an :class:`OciClient` as the trust module's evidence source."""

    def __init__(self, client: OciClient | CachedSource) -> None:
        self._client = client

    def list_referrers(self, digest: str) -> list[dict]:
        return [
            {
                "mediaType": d.media_type,
                "digest": d.digest,
                "size": d.size,
                "artifactType": d.artifact_type,
                "annotations": dict(d.annotations),
            }
            for d in self._client.list_referrers(digest)
        ]

    def get_manifest(self, digest: str) -> bytes:
        return self._client.get_manifest(digest)

    def get_blob(self, descriptor: dict) -> bytes:
        return self._client.get_blob(_descriptor(descriptor))

    def get_legacy_cosign_signature_manifest(self, digest: str) -> bytes | None:
        return self._client.get_legacy_cosign_signature_manifest(digest)


def _descriptor(raw: Mapping) -> Descriptor:
    if isinstance(raw, Descriptor):
        return raw
    get = raw.get if isinstance(raw, Mapping) else lambda k, d=None: getattr(raw, k, d)
    return Descriptor(
        media_type=get("mediaType") or get("media_type"),
        digest=get("digest"),
        size=int(get("size")),
        artifact_type=get("artifactType") or get("artifact_type"),
    )


def trust_rule_for(
    origin: str, rules: Sequence[TrustRule], refused: Sequence[object] = ()
) -> TrustRule:
    """The first rule whose glob matches *origin*; refuse when none does."""
    for rule in rules:
        if rule.matches(origin):
            return rule
    for item in refused:
        if item.matches(origin):
            raise OciError(OciOutcome.MISSING_EVIDENCE, item.detail)
    raise OciError(
        OciOutcome.MISSING_EVIDENCE,
        f"no trust rule covers {origin}; pin its signer in user or org trust policy first",
    )


def _endpoint(authority: str) -> RegistryEndpoint:
    scheme, _, rest = authority.rpartition("://")
    host, _, port = rest.rpartition(":") if rest.count(":") == 1 else (rest, "", "")
    return RegistryEndpoint(
        host=host or rest, port=int(port) if port else None, scheme=scheme or "https"
    )


def endpoints_for(ref: OciReference, settings: OciSettings) -> list[str]:
    """Mirrors for the registry first, then the origin unless fallback is off."""
    from ...utils.net import is_loopback_host

    mirrors = list(settings.mirrors.get(ref.registry, ()))
    if not mirrors or settings.fallback_to_origin:
        scheme = "http" if is_loopback_host(ref.host) else "https"
        mirrors.append(f"{scheme}://{ref.registry}")
    return mirrors


def _override_for(code: OciOutcome, digest: str, settings: OciSettings) -> Override | None:
    for item in settings.overrides:
        if item.code is code and item.digest == digest:
            return item
    return None


def _status_outcome(decision: StatusDecision) -> OciOutcome:
    if decision.invalid:
        return OciOutcome.STATUS_INVALID
    return OciOutcome.WITHDRAWN if decision.result is StatusResult.WITHDRAWN else OciOutcome.UNKNOWN


def check_withdrawal(
    ref: OciReference, settings: OciSettings, now: datetime
) -> tuple[StatusDecision, Override | None]:
    """Status first: a blocked digest never downloads a blob."""
    if settings.status_store is None:
        raise OciError(OciOutcome.UNKNOWN, "no status store available")
    verify = settings.status_verify or (lambda _authority, _payload, _sig: False)
    decision = check_status(
        settings.status_source,
        ref.origin,
        ref.digest,
        store=settings.status_store,
        now=now,
        policy=settings.status_policy,
        verify=verify,
        offline=settings.offline,
    )
    if not decision.hard:
        return decision, None
    code = _status_outcome(decision)
    override = _override_for(code, ref.digest, settings) if decision.overridable else None
    if override is None:
        refused = OciError(code, decision.detail)
        refused.status = decision  # the outcome document reports it (#6989)
        raise refused
    return decision, override


# Remembered status of a payload layer digest or a signed content digest is keyed on the
# digest alone (req-oci-016/018): the same signed files re-wrapped, or re-packed into a
# new layer, under another repository, tag or kind are still withdrawn.
PAYLOAD_STATUS_ORIGIN = "payload/any-repository"


def check_payload_withdrawal(
    ref: OciReference, payload_digests: Sequence[str], settings: OciSettings, now: datetime
) -> Override | None:
    """Content-only evidence: refuse a payload layer or signed content digest reported withdrawn.

    Only a withdrawal (fresh, or remembered) or a hard status problem acts here; a
    payload digest with no record is no news (the manifest digest's status decides
    unknown). An override names the manifest digest or the payload digest.
    """
    if settings.status_store is None:
        return None
    verify = settings.status_verify or (lambda _authority, _payload, _sig: False)
    for digest in payload_digests:
        decision = check_status(
            settings.status_source,
            ref.origin,
            digest,
            store=settings.status_store,
            now=now,
            policy=settings.status_policy,
            verify=verify,
            offline=settings.offline,
            memory_origin=PAYLOAD_STATUS_ORIGIN,
        )
        withdrawn = decision.result is StatusResult.WITHDRAWN
        if not (withdrawn or (decision.hard and not decision.overridable)):
            continue
        code = _status_outcome(decision)
        override = None
        if decision.overridable:
            override = _override_for(code, ref.digest, settings) or _override_for(
                code, digest, settings
            )
        if override is None:
            refused = OciError(code, f"payload content {digest[:19]}...: {decision.detail}")
            refused.status = decision
            raise refused
        return override
    return None


def _source_for(authority: str, ref: OciReference, settings: OciSettings) -> CachedSource:
    client = OciClient(
        _endpoint(authority),
        ref.repository,
        credentials=settings.credentials,
        limits=settings.limits,
        offline=settings.offline,
        allow_host=settings.allow_host,
    )
    return CachedSource(client, settings.blob_store, ref.digest, offline=settings.offline)


# Discovery that failed only for these reasons may be retried at the next endpoint.
_TRANSPORT_FAILURES = frozenset(
    f"unavailable: {o.value}" for o in (OciOutcome.NETWORK, OciOutcome.TLS, OciOutcome.THROTTLED)
)
Discover = Callable[[CachedSource, bytes], Evidence]


def _discovery_unreachable(evidence: Evidence) -> bool:
    return evidence.outcome is not OciOutcome.OK and any(
        problem in _TRANSPORT_FAILURES for problem in evidence.problems
    )


def _open_first(
    ref: OciReference, settings: OciSettings, discover: Discover | None = None
) -> tuple[CachedSource, bytes, str, Evidence | None]:
    """The first endpoint (mirrors, then origin) that serves the manifest and, with
    *discover*, answers evidence discovery; a manifest still in the blob cache needs no
    request. Discovery that only failed in transport moves on to the next endpoint, so the
    evidence is always checked at the endpoint whose source serves the bytes."""
    endpoints = endpoints_for(ref, settings)
    failures: list[str] = []
    outcomes: set[OciOutcome] = set()
    for index, authority in enumerate(endpoints):
        source = _source_for(authority, ref, settings)
        cached = source.has_manifest(ref.digest)
        try:
            manifest_bytes = source.get_manifest(ref.digest)
        except OciError as exc:
            if exc.outcome in (OciOutcome.DIGEST_MISMATCH, OciOutcome.INSECURE_TRANSPORT):
                raise
            failures.append(f"{authority}: {exc}")
            outcomes.add(exc.outcome)
            continue
        evidence = None if discover is None else discover(source, manifest_bytes)
        if evidence is not None and index + 1 < len(endpoints) and _discovery_unreachable(evidence):
            failures.append(f"{authority}: evidence discovery unreachable")
            outcomes.add(OciOutcome.NETWORK)
            continue
        return source, manifest_bytes, SERVED_FROM_CACHE if cached else authority, evidence
    # One shared cause (auth-required, not-found, tls...) stays itself; mixed causes are network.
    code = outcomes.pop() if len(outcomes) == 1 else OciOutcome.NETWORK
    raise OciError(code, "; ".join(failures) or "no endpoint")


def resolve_tag(ref: OciReference, tag: str, settings: OciSettings) -> str:
    """The digest *tag* names now, from the first endpoint that answers (HEAD; no download).

    Read-only and never a trust decision: the digest it returns is installed only
    through :func:`fetch_verified`, which verifies it in full.
    """
    failures: list[str] = []
    outcomes: set[OciOutcome] = set()
    for authority in endpoints_for(ref, settings):
        source = _source_for(authority, ref, settings)
        try:
            return source.client.resolve_tag(tag)
        except OciError as exc:
            if exc.outcome in (OciOutcome.INVALID_REFERENCE, OciOutcome.INSECURE_TRANSPORT):
                raise
            failures.append(f"{authority}: {exc}")
            outcomes.add(exc.outcome)
    code = outcomes.pop() if len(outcomes) == 1 else OciOutcome.NETWORK
    raise OciError(code, "; ".join(failures) or "no endpoint")


def fetch_verified(
    ref: OciReference, settings: OciSettings, *, now: datetime | None = None
) -> OciFetch:
    """Fetch and verify *ref* entirely in memory; raise :class:`OciError` on refusal."""

    now = now or datetime.now(UTC)
    rule = trust_rule_for(ref.origin, settings.trust_rules, settings.refused_rules)
    status, override = check_withdrawal(ref, settings, now)
    try:
        return _fetch_after_status(ref, settings, rule, status, override, now)
    except OciError as exc:
        exc.status = status  # a later refusal still reports the status it was decided under
        raise


def _fetch_after_status(
    ref: OciReference,
    settings: OciSettings,
    rule: TrustRule,
    status: StatusDecision,
    override: Override | None,
    now: datetime,
) -> OciFetch:
    from .binding import check_config_bound, check_payload_bound
    from .trust_manifest import verify_manifest_evidence
    from .trust_oms import verify_oms_payload

    def discover(source: CachedSource, manifest_bytes: bytes) -> Evidence:
        parse_manifest(manifest_bytes)  # the APS profile is checked before any signature
        return verify_manifest_evidence(
            _EvidenceAdapter(source),
            ref.digest,
            rule,
            public_keys=dict(settings.public_keys),
            anchor_certs=settings.anchor_certs,
            cache=settings.cache,
            now=now.timestamp(),
        )

    manifest_rule = rule.evidence == "manifest"
    source, manifest_bytes, served_by, evidence = _open_first(
        ref, settings, discover if manifest_rule else None
    )
    manifest, config_desc, layer_desc = parse_manifest(manifest_bytes)
    if evidence is not None:
        evidence.raise_for_outcome()
    else:  # content-only: the signed payload's own digest may be withdrawn (F13)
        payload_override = check_payload_withdrawal(ref, [layer_desc.digest], settings, now)
        override = override or payload_override
    config_bytes = source.get_blob(_descriptor(config_desc))
    if not manifest_rule:  # content-only evidence: act only on bound fields (F12)
        check_config_bound(config_bytes, manifest)
    config = validate_config(config_bytes, manifest)
    artifact = extract_payload(source.get_blob(_descriptor(layer_desc)), config, manifest=manifest)
    if evidence is None:
        evidence = verify_oms_payload(
            artifact.files,
            artifact.files.get(OMS_SIGNATURE_PATH),
            rule,
            subject_name=artifact.payload_id,
            anchor_certs=settings.anchor_certs,
            cache=settings.cache,
            now=now.timestamp(),
        )
        evidence.raise_for_outcome()
        check_payload_bound(artifact, manifest)
        if evidence.subject_digest:  # re-packed signed files keep this digest (req-oci-016)
            signed = check_payload_withdrawal(ref, [evidence.subject_digest], settings, now)
            override = override or signed
    source.commit()  # only a fully verified artifact reaches the blob cache
    return OciFetch(
        ref, artifact, evidence, status, served_by, override, source.client.requests_made
    )


def materialize(artifact: ApsArtifact, target: Path) -> list[str]:
    """Write the verified payload under *target* (a fresh staging directory).

    A skill payload is written as a one-skill bundle, ``skills/<payload.id>/``, so
    every harness folder is named after the skill (APS 8.2: payload.id names the
    install folder) and never after the repository.
    """
    root = target.resolve()
    prefix = ("skills", artifact.payload_id) if artifact.kind == KIND_SKILL else ()
    if any(p in ("", ".", "..") or "/" in p or "\\" in p for p in prefix):
        raise OciError(OciOutcome.UNSAFE_ARCHIVE, f"refusing payload id {artifact.payload_id!r}")
    written = []
    for rel, data in sorted(artifact.files.items()):
        parts = PurePosixPath(rel).parts
        if not parts or any(p in ("", ".", "..") for p in parts):
            raise OciError(OciOutcome.UNSAFE_ARCHIVE, f"refusing payload path {rel!r}")
        path = root.joinpath(*prefix, *parts)
        if root not in path.resolve().parents:
            raise OciError(OciOutcome.UNSAFE_ARCHIVE, f"payload path escapes the target: {rel!r}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if rel in artifact.executable:
            # Owner-only execute, matching the declared executable bit (APS 8.3).
            os.chmod(path, path.stat().st_mode | 0o100)
        written.append(rel)
    return written
