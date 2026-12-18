"""Content-only binding: what an unsigned manifest and config may decide (#6989, F12).

Under content-only evidence (an ``oms-payload`` rule) the signature covers the
payload files and nothing else: the manifest and the Package Config are
unauthenticated. A consumer may act on one of their fields only when it is
BOUND, that is equal to a value in the signed payload or derived only from
signed payload bytes. Anything else is refused with ``missing-evidence``
before a byte is written.

What APM acts on, and how each is bound:

* artifactType, config mediaType, layer mediaType and layer count: the exact
  profile triple (``profile.parse_manifest``, any evidence class), whose kind
  must equal the config ``payload.kind`` (checked here, before the config is
  validated) and the kind the verified payload bytes show (:func:`check_payload_bound`:
  a skill payload carries ``SKILL.md`` at its root);
* ``payload.id``: the signed ``SKILL.md`` name (the payload validator) and the
  OMS subject name;
* ``files[].executable``: no signed source for the bit, so ``true`` is refused;
* any config field APM does not know: unbound, refused (manifest-signature
  evidence keeps ignoring them, APS open question 7).

Manifest and config annotations and ``extensions`` are never acted on.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .outcomes import OciError, OciOutcome
from .profile import KIND_SKILL, ApsArtifact, profile_for

KNOWN_CONFIG_FIELDS = frozenset({"schemaVersion", "payload", "files", "annotations", "extensions"})
KNOWN_PAYLOAD_FIELDS = frozenset({"id", "kind", "spec", "specVersion", "root"})
SKILL_ENTRY = "SKILL.md"


def _unbound(what: str) -> OciError:
    return OciError(
        OciOutcome.MISSING_EVIDENCE,
        f"content-only evidence: {what} is not bound to the signed payload",
    )


def check_config_bound(config_bytes: bytes, manifest: Mapping[str, Any]) -> None:
    """Refuse a Package Config with a field the signed payload does not bind."""
    profile = profile_for(manifest)
    try:
        config = json.loads(config_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return  # not JSON: validate_config refuses it as profile-invalid
    if not isinstance(config, dict):
        return
    unknown = sorted(set(config) - KNOWN_CONFIG_FIELDS)
    if unknown:
        raise _unbound(f"config field(s) {unknown}")
    payload = config.get("payload")
    if isinstance(payload, dict):
        extra = sorted(set(payload) - KNOWN_PAYLOAD_FIELDS)
        if extra:
            raise _unbound(f"config payload field(s) {extra}")
        if payload.get("kind") != profile.kind:
            raise _unbound(
                f"config payload.kind {payload.get('kind')!r} vs artifactType "
                f"{profile.artifact_type} ({profile.kind})"
            )
    files = config.get("files")
    if isinstance(files, list) and any(
        isinstance(entry, dict) and entry.get("executable") is True for entry in files
    ):
        raise _unbound("an executable bit")


def check_payload_bound(artifact: ApsArtifact, manifest: Mapping[str, Any]) -> None:
    """Refuse when the verified payload bytes show another kind than the manifest claims."""
    derived = KIND_SKILL if SKILL_ENTRY in artifact.files else None
    profile = profile_for(manifest)
    if derived != profile.kind:
        raise _unbound(f"artifactType {profile.artifact_type} ({profile.kind})")
