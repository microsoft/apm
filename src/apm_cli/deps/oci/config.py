"""User-scope OCI settings: trust anchors, mirrors, status policy (#6989 step 5).

File: ``$APM_HOME/oci.yml`` (``core.scope.get_apm_home``)::

    trust:
      - path: nvcr.io/nvidia/skills/*      # Section 6.5 pattern over host[:port]/repository
        evidence: oms-payload              # or: manifest
        roots: [sha256:<DER fingerprint>]
        keys: [sha256:<SPKI fingerprint>]
        signer_subjects: [CN=..., ...]     # optional
    mirrors:
      nvcr.io: [https://mirror.example.com]
    fallback_to_origin: true
    status:
      on_unknown: warn                     # or: block
      operator_keys: [sha256:...]
      publisher_keys: [sha256:...]
      records_dir: status-records          # optional local status mirror (see below)
      sources:                             # live status endpoints, first match wins
        - match: nvcr.io/nvidia/**         # * stays in one segment, ** crosses /
          url: https://status.example.com/v1/{digest}   # https, or http on loopback

Key and root material lives beside it, one file per fingerprint, under
``$APM_HOME/oci-trust/{keys,roots}/<hex>``; a file whose bytes do not hash to
its name is ignored, so editing the YAML can never widen trust by itself.

``status.records_dir`` (absolute, or relative to ``$APM_HOME``) holds signed
status envelopes named ``<digest hex>.json``: a file-based status mirror for
air-gapped installs and tests. Registry-hosted status (a referrer type agreed
in cncf/toc#2377) is not wired yet; without a source the status is a genuine
``unknown`` and ``on_unknown`` decides.

Trust anchors come only from user scope (here) or org policy (the ``oci:``
block of apm-policy.yml, composed in :mod:`.org_policy`); a project's apm.yml
never adds one, and a project-level policy layer can only narrow the org block.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .outcomes import OciError, OciOutcome
from .trust import EVIDENCE_KINDS, CryptoResultCache, TrustRule, sha256_fingerprint

CONFIG_FILENAME = "oci.yml"
MATERIAL_DIRNAME = "oci-trust"
CACHE_DIRNAME = "oci-trust-cache"


def _home(home: Path | None) -> Path:
    if home is not None:
        return home
    from ...core.scope import get_apm_home

    return get_apm_home()


def config_path(home: Path | None = None) -> Path:
    return _home(home) / CONFIG_FILENAME


def _material_dir(home: Path | None, kind: str) -> Path:
    return _home(home) / MATERIAL_DIRNAME / kind


def _config_error(path: Path, detail: str) -> OciError:
    return OciError(OciOutcome.INVALID_REFERENCE, f"{path}: {detail}")


def load_user_config(home: Path | None = None) -> dict[str, Any]:
    """Return the parsed ``oci.yml`` (empty when absent); refuse a malformed one."""
    from ...utils.yaml_io import load_yaml

    path = config_path(home)
    if not path.is_file():
        return {}
    try:
        data = load_yaml(path)
    except Exception as exc:  # any parse failure is a configuration error (exit 2)
        raise _config_error(path, f"cannot be parsed ({exc.__class__.__name__})") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise _config_error(path, "must be a mapping")
    return data


def save_user_config(data: dict[str, Any], home: Path | None = None) -> Path:
    from ...utils.yaml_io import dump_yaml

    path = config_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    dump_yaml(data, path)
    return path


def _str_list(value: object, what: str, path: Path) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _config_error(path, f"{what} must be a list of strings")
    return tuple(value)


def _rule(entry: object, path: Path) -> TrustRule:
    if not isinstance(entry, dict):
        raise _config_error(path, "each trust entry must be a mapping")
    subjects = entry.get("signer_subjects")
    try:
        return TrustRule(
            path_glob=str(entry.get("path") or ""),
            evidence=str(entry.get("evidence") or ""),
            keys=_str_list(entry.get("keys"), "keys", path),
            roots=_str_list(entry.get("roots"), "roots", path),
            signer_subjects=None
            if subjects is None
            else _str_list(subjects, "signer_subjects", path),
        )
    except ValueError as exc:
        raise _config_error(path, f"trust entry {entry.get('path')!r}: {exc}") from None


def trust_rules(config: dict[str, Any], home: Path | None = None) -> list[TrustRule]:
    path = config_path(home)
    entries = config.get("trust") or []
    if not isinstance(entries, list):
        raise _config_error(path, "trust must be a list")
    rules = [_rule(e, path) for e in entries]
    for rule in rules:
        if not rule.path_glob:
            raise _config_error(path, "a trust entry needs a path glob")
    return rules


def _material(home: Path | None, kind: str, fingerprints: Iterable[str]) -> dict[str, bytes]:
    """``{fingerprint: bytes}`` for stored material whose bytes hash to its name."""
    out: dict[str, bytes] = {}
    for fp in sorted(set(fingerprints)):
        f = _material_dir(home, kind) / fp.split(":", 1)[1]
        try:
            data = f.read_bytes()
        except OSError:
            continue
        if kind == "roots" and sha256_fingerprint(data) == fp:
            out[fp] = data
        elif kind == "keys":
            out[fp] = data  # PEM; trust.load_pinned_keys re-checks the SPKI fingerprint
    return out


def _mirrors(config: dict[str, Any], path: Path) -> dict[str, tuple[str, ...]]:
    raw = config.get("mirrors") or {}
    if not isinstance(raw, dict):
        raise _config_error(path, "mirrors must map a registry to a list of endpoints")
    out = {}
    for registry, endpoints in raw.items():
        eps = _str_list(endpoints, f"mirrors.{registry}", path)
        for ep in eps:
            if not ep.startswith("https://") and not _loopback_http(ep):
                raise OciError(
                    OciOutcome.INSECURE_TRANSPORT,
                    f"mirror {ep} for {registry}: HTTPS only (plain http is allowed for loopback tests)",
                )
        out[str(registry)] = eps
    return out


def _loopback_http(endpoint: str) -> bool:
    from urllib.parse import urlsplit

    from ...utils.net import is_loopback_host

    parts = urlsplit(endpoint)
    return parts.scheme == "http" and is_loopback_host(parts.hostname or "")


def _status_endpoints(status: dict[str, Any], path: Path) -> list[tuple[str, str]]:
    raw = status.get("sources") or []
    if not isinstance(raw, list):
        raise _config_error(path, "status.sources must be a list")
    out = []
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("match"), str):
            raise _config_error(path, "each status source needs a 'match' pattern and a 'url'")
        url = entry.get("url")
        if not isinstance(url, str) or "{digest}" not in url:
            raise _config_error(
                path, f"status source {entry.get('match')!r}: url must contain {{digest}}"
            )
        out.append((entry["match"], url))
    return out


def _fetch_status_url(url: str, offline: bool) -> bytes | None:
    """GET one status envelope: no credentials, HTTPS or loopback HTTP on every hop."""
    from urllib.parse import urlsplit

    from .client import OciClient, RegistryEndpoint
    from .status import StatusEndpointRejected, StatusUnavailable

    parts = urlsplit(url)
    try:
        endpoint = RegistryEndpoint(parts.hostname or "", parts.port, parts.scheme)
        return OciClient(endpoint, "status", offline=offline).get_document(url)
    except OciError as exc:
        if exc.outcome is OciOutcome.INSECURE_TRANSPORT:
            raise StatusEndpointRejected(exc.detail) from None  # a forbidden endpoint is hard
        raise StatusUnavailable(f"{exc.outcome.value}: {exc.detail}") from None


def _status_source(
    status: dict[str, Any],
    home: Path | None,
    path: Path,
    offline: bool,
    org_endpoints: Sequence[tuple[str, str]] = (),
):
    """A ``JsonStatusSource`` over org then user ``status.sources`` (first match), then ``records_dir``."""
    from ...policy.matcher import matches_pattern  # Section 6.5 grammar

    endpoints = [*org_endpoints, *_status_endpoints(status, path)]
    raw = status.get("records_dir")
    if raw is not None and (not isinstance(raw, str) or not raw):
        raise _config_error(path, "status.records_dir must be a path")
    if not endpoints and raw is None:
        return None
    from .status import JsonStatusSource

    root = None if raw is None else (Path(raw) if Path(raw).is_absolute() else _home(home) / raw)

    def fetch(origin: str, digest: str) -> bytes | None:
        for glob, template in endpoints:
            if matches_pattern(origin, glob):
                return _fetch_status_url(template.replace("{digest}", digest), offline)
        if root is None:
            return None
        record = root / f"{digest.split(':', 1)[1]}.json"
        return record.read_bytes() if record.is_file() else None

    return JsonStatusSource(fetch)


@dataclass(frozen=True)
class StatusKeys:
    operator: tuple[str, ...] = ()
    publisher: tuple[str, ...] = ()


def _status_verifier(keys: StatusKeys, pems: dict[str, bytes]):
    """``verify(authority, payload, signature)`` over the pinned status keys."""

    def verify(authority: str, payload: bytes, signature: bytes) -> bool:
        from .trust import CryptoUnavailable, ecdsa_verify, load_crypto

        allowed = {"operator": keys.operator, "publisher": keys.publisher}.get(authority, ())
        try:
            c = load_crypto()
        except CryptoUnavailable:
            return False
        for fp in allowed:
            pem = pems.get(fp)
            if pem is None:
                continue
            try:
                key = c.serialization.load_pem_public_key(pem)
            except ValueError:
                continue
            if ecdsa_verify(c, key, signature, payload):
                return True
        return False

    return verify


def load_oci_settings(
    *,
    offline: bool = False,
    overrides: Sequence[Any] = (),
    home: Path | None = None,
    credentials: Any = None,
    org: Any = None,
):
    """Build :class:`~apm_cli.deps.oci.install.OciSettings` from user scope and *org*.

    *org* is the effective org :class:`~.org_policy.OrgOciPolicy`, or ``None``.

    Registry credentials come from the auth owner (``AuthResolver.oci_registry_credentials``:
    the Docker client config and its helpers, one lookup per registry); they go only
    to the registry origin.
    """
    from ...cache.oci_blob_store import OciBlobStore
    from ...core.auth import AuthResolver
    from .install import OciSettings
    from .org_policy import compose_trust
    from .status import StatusPolicy, StatusStore

    config = load_user_config(home)
    path = config_path(home)
    rules = trust_rules(config, home)
    status = config.get("status") or {}
    if not isinstance(status, dict):
        raise _config_error(path, "status must be a mapping")
    skeys = StatusKeys(
        operator=_str_list(status.get("operator_keys"), "status.operator_keys", path),
        publisher=_str_list(status.get("publisher_keys"), "status.publisher_keys", path),
    )
    try:
        user_unknown = StatusPolicy(on_unknown=str(status.get("on_unknown") or "warn")).on_unknown
    except ValueError as exc:
        raise _config_error(path, str(exc)) from None
    trust = compose_trust(
        org,
        user_rules=rules,
        user_operator=skeys.operator,
        user_publisher=skeys.publisher,
        user_on_unknown=user_unknown,
        user_sources=(),  # user endpoints stay in _status_source, after the org's
        stored=lambda kind, fps: _material(home, kind, fps),
        user_file=str(path),
    )
    skeys = StatusKeys(operator=trust.operator_keys, publisher=trust.publisher_keys)
    pems = trust.key_pems
    policy = StatusPolicy(on_unknown=trust.on_unknown)
    return OciSettings(
        trust_rules=trust.rules,
        refused_rules=trust.refused,
        public_keys=pems,
        anchor_certs=tuple(trust.root_ders.values()),
        status_source=_status_source(status, home, path, offline, trust.sources),
        status_store=StatusStore(),
        status_policy=policy,
        status_verify=_status_verifier(skeys, pems),
        mirrors=_mirrors(config, path),
        fallback_to_origin=bool(config.get("fallback_to_origin", True)),
        overrides=tuple(overrides),
        offline=offline,
        cache=CryptoResultCache(_home(home) / CACHE_DIRNAME),
        credentials=credentials
        if credentials is not None
        else AuthResolver.oci_registry_credentials(),
        blob_store=OciBlobStore.open_default(),
    )


# --------------------------------------------------------------------------- apm trust add


@dataclass(frozen=True)
class AddedTrust:
    rule: TrustRule
    key_subjects: tuple[str, ...]
    root_subjects: tuple[str, ...]
    config_file: Path
    replaced: bool


def _cert_der(c: Any, data: bytes) -> tuple[bytes, str]:
    try:
        cert = (
            c.x509.load_pem_x509_certificate(data)
            if b"-----BEGIN" in data
            else c.x509.load_der_x509_certificate(data)
        )
    except ValueError:
        raise OciError(
            OciOutcome.INVALID_REFERENCE, "root file is not an X.509 certificate"
        ) from None
    return cert.public_bytes(c.serialization.Encoding.DER), cert.subject.rfc4514_string()


def _key_pem(c: Any, data: bytes) -> tuple[bytes, str]:
    from .trust import public_key_fingerprint

    try:
        key = c.serialization.load_pem_public_key(data)
    except ValueError:
        raise OciError(OciOutcome.INVALID_REFERENCE, "key file is not a PEM public key") from None
    pem = key.public_bytes(
        c.serialization.Encoding.PEM, c.serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem, public_key_fingerprint(c, key)


def _store(home: Path | None, kind: str, fingerprint: str, data: bytes) -> None:
    d = _material_dir(home, kind)
    d.mkdir(parents=True, exist_ok=True)
    (d / fingerprint.split(":", 1)[1]).write_bytes(data)


def _expected_fingerprint(value: str) -> str:
    v = value.strip().lower().replace(":", "")
    v = v.removeprefix("sha256")
    fp = f"sha256:{v}"
    if len(v) != 64 or any(ch not in "0123456789abcdef" for ch in v):
        raise OciError(
            OciOutcome.INVALID_REFERENCE, f"--fingerprint {value!r} is not a SHA-256 fingerprint"
        )
    return fp


def add_trust(
    path_glob: str,
    evidence: str,
    *,
    key_files: Sequence[bytes] = (),
    roots: Sequence[tuple[bytes, str]] = (),
    signer_subjects: Sequence[str] | None = None,
    home: Path | None = None,
) -> AddedTrust:
    """Pin keys and roots for *path_glob* in user scope; replace an existing rule for it.

    Every root needs the fingerprint the user expects (``roots`` holds
    ``(file bytes, expected sha256)``): a root whose DER does not match is
    refused, so a swapped file is never trusted.
    """
    from .trust import load_crypto

    if evidence not in EVIDENCE_KINDS:
        raise OciError(OciOutcome.INVALID_REFERENCE, f"--evidence must be one of {EVIDENCE_KINDS}")
    c = load_crypto()
    key_fps, key_labels = [], []
    for data in key_files:
        pem, fp = _key_pem(c, data)
        _store(home, "keys", fp, pem)
        key_fps.append(fp)
        key_labels.append(fp)
    root_fps, root_labels = [], []
    for data, expected in roots:
        der, subject = _cert_der(c, data)
        fp = sha256_fingerprint(der)
        if fp != _expected_fingerprint(expected):
            raise OciError(
                OciOutcome.SIGNER_UNTRUSTED,
                f"root {subject!r} has fingerprint {fp}, not the expected {_expected_fingerprint(expected)}",
            )
        _store(home, "roots", fp, der)
        root_fps.append(fp)
        root_labels.append(subject)
    rule = TrustRule(
        path_glob,
        evidence,
        keys=tuple(key_fps),
        roots=tuple(root_fps),
        signer_subjects=tuple(signer_subjects) if signer_subjects else None,
    )
    config = load_user_config(home)
    entries = [
        e
        for e in (config.get("trust") or [])
        if not (isinstance(e, dict) and e.get("path") == path_glob)
    ]
    replaced = len(entries) != len(config.get("trust") or [])
    entry: dict[str, Any] = {"path": path_glob, "evidence": evidence}
    if key_fps:
        entry["keys"] = key_fps
    if root_fps:
        entry["roots"] = root_fps
    if signer_subjects:
        entry["signer_subjects"] = list(signer_subjects)
    config["trust"] = [*entries, entry]
    written = save_user_config(config, home)
    return AddedTrust(rule, tuple(key_labels), tuple(root_labels), written, replaced)
