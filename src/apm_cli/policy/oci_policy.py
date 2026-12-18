"""The ``oci:`` block of apm-policy.yml: org trust anchors for ``oci://`` (#6989).

OpenAPM 0.1.106 item 3: trust anchors (keys or roots, by fingerprint) come
only from user or organization policy; a project policy MAY narrow them but
MUST NOT add one. This module owns the block's shape checks, its model, and
the two compositions:

* :func:`merge_oci` -- an ``extends:`` chain (and the admin layer over the
  discovered policy). Tighten-only, like every policy merge: ``trust`` and the
  status keys are allow-lists of signers (``None`` transparent, otherwise a
  child narrows its parent), ``on_unknown`` stricter wins, the two switches
  AND-merge.
* :func:`narrow_oci` -- a project-level layer (install/update ``--policy``)
  over the org result. Same rules, except the layer can never contribute an
  anchor, a status key or a status source, even where the org has none.

Inline PEM material (``key_pem``, ``root_pem``, ``status.key_pem``) must hash
to a fingerprint the same rule lists; it is never fetched from the network.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any

from .schema import OciPolicy, OciStatusPolicy, OciTrustAnchor

_TRUST_KEYS = frozenset(
    {"path", "evidence", "keys", "roots", "signer_subjects", "key_pem", "root_pem"}
)
_SOURCE_KEYS = frozenset({"match", "url"})
_PEM_RE = re.compile(
    r"-----BEGIN (?P<label>[A-Z ]+)-----(?P<body>[A-Za-z0-9+/=\s]+)-----END (?P=label)-----"
)
_PEM_LABELS = {"key_pem": "PUBLIC KEY", "root_pem": "CERTIFICATE"}
OMS_PAYLOAD = "oms-payload"


def pem_der(pem: str, label: str) -> bytes | None:
    """The DER inside one *label* PEM block, or ``None`` when *pem* is not exactly that."""
    match = _PEM_RE.fullmatch(pem.strip())
    if match is None or match.group("label") != label:
        return None
    try:
        return base64.b64decode("".join(match.group("body").split()), validate=True)
    except (binascii.Error, ValueError):
        return None


def canonical_pem(pem: str, label: str) -> str:
    """*pem* re-wrapped as RFC 7468 text (YAML folding may have joined its lines)."""
    der = pem_der(pem, label)
    if der is None:
        return pem
    body = base64.b64encode(der).decode()
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return "\n".join([f"-----BEGIN {label}-----", *lines, f"-----END {label}-----", ""])


def pem_fingerprint(pem: str, label: str) -> str | None:
    """``sha256:<hex>`` of the DER inside one *label* PEM block, or ``None``.

    The DER of a ``PUBLIC KEY`` block is the SubjectPublicKeyInfo and of a
    ``CERTIFICATE`` block the certificate, the bytes trust fingerprints name.
    """
    der = pem_der(pem, label)
    return None if der is None else "sha256:" + hashlib.sha256(der).hexdigest()


# --------------------------------------------------------------------------- validation


def _str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_pems(where: str, kind: str, pems: Any, allowed: set[str], errors: list[str]) -> None:
    if pems is None:
        return
    if not _str_list(pems):
        errors.append(f"{where}.{kind} must be a YAML list of PEM strings")
        return
    label = _PEM_LABELS.get(kind, "PUBLIC KEY")
    for i, pem in enumerate(pems):
        fingerprint = pem_fingerprint(pem, label)
        if fingerprint is None:
            errors.append(f"{where}.{kind}[{i}] is not one {label} PEM block")
        elif fingerprint not in allowed:
            errors.append(
                f"{where}.{kind}[{i}] hashes to {fingerprint}, which this rule does not list"
            )


def _check_trust_entry(i: int, entry: Any, oms_allowed: bool, out: tuple[list, list]) -> None:
    from ..deps.oci.trust import TrustRule

    errors, warnings = out
    where = f"oci.trust[{i}]"
    if not isinstance(entry, dict):
        errors.append(f"{where} must be a YAML mapping")
        return
    for key in sorted(str(k) for k in entry if k not in _TRUST_KEYS):
        warnings.append(f"Unknown policy key: '{where}.{key}' (ignored)")
    if not isinstance(entry.get("path"), str) or not entry["path"]:
        errors.append(f"{where}.path must be a non-empty registry/repository glob")
        return
    lists = {k: entry.get(k) for k in ("keys", "roots", "signer_subjects")}
    bad = [k for k, v in lists.items() if v is not None and not _str_list(v)]
    if bad or not isinstance(entry.get("evidence"), str):
        errors.extend(f"{where}.{k} must be a YAML list of strings" for k in bad)
        if not isinstance(entry.get("evidence"), str):
            errors.append(f"{where}.evidence must be a string")
        return
    try:
        TrustRule(
            entry["path"],
            entry["evidence"],
            keys=tuple(lists["keys"] or ()),
            roots=tuple(lists["roots"] or ()),
        )
    except ValueError as exc:
        errors.append(f"{where}: {exc}")
        return
    if entry["evidence"] == OMS_PAYLOAD and not oms_allowed:
        errors.append(
            f"{where} uses evidence oms-payload; set oci.allow_oms_payload: true to accept "
            "content-only signatures"
        )
    _check_pems(where, "key_pem", entry.get("key_pem"), set(lists["keys"] or ()), errors)
    _check_pems(where, "root_pem", entry.get("root_pem"), set(lists["roots"] or ()), errors)


def _check_sources(sources: Any, errors: list[str], warnings: list[str]) -> None:
    if sources is None:
        return
    if not isinstance(sources, list):
        errors.append("oci.status.sources must be a YAML list of {match, url} mappings")
        return
    for i, entry in enumerate(sources):
        if isinstance(entry, dict):  # unknown keys warn, as in every other oci object
            for key in sorted(str(k) for k in entry if k not in _SOURCE_KEYS):
                warnings.append(f"Unknown policy key: 'oci.status.sources[{i}].{key}' (ignored)")
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("match"), str)
            or not isinstance(entry.get("url"), str)
            or "{digest}" not in entry["url"]
        ):
            errors.append(
                f"oci.status.sources[{i}] needs a 'match' pattern and a 'url' containing {{digest}}"
            )


def validate_oci(data: dict, errors: list[str], warnings: list[str]) -> None:
    """Shape checks the generic tables cannot express; never raises on any input."""
    block = data.get("oci")
    if not isinstance(block, dict):
        return
    trust = block.get("trust")
    if trust is not None and not isinstance(trust, list):
        errors.append("oci.trust must be a YAML list of trust rules")
    elif trust:
        oms_allowed = block.get("allow_oms_payload") is True
        for i, entry in enumerate(trust):
            _check_trust_entry(i, entry, oms_allowed, (errors, warnings))
    status = block.get("status")
    if not isinstance(status, dict):
        return
    _check_sources(status.get("sources"), errors, warnings)
    keys: set[str] = set()
    for name in ("operator_keys", "publisher_keys"):
        if _str_list(status.get(name)):
            keys.update(status[name])
    if _str_list(status.get("key_pem")):
        _check_pems("oci.status", "key_pem", status["key_pem"], keys, errors)


# --------------------------------------------------------------------------- build


def _opt(value: Any) -> tuple[str, ...] | None:
    return None if value is None else tuple(value)


def build_oci(data: dict) -> OciPolicy:
    """The :class:`OciPolicy` of a validated policy mapping."""
    block = data.get("oci") or {}
    trust = block.get("trust")
    status = block.get("status") or {}
    sources = status.get("sources")
    return OciPolicy(
        trust=None
        if trust is None
        else tuple(
            OciTrustAnchor(
                path=e["path"],
                evidence=e["evidence"],
                keys=tuple(e.get("keys") or ()),
                roots=tuple(e.get("roots") or ()),
                signer_subjects=_opt(e.get("signer_subjects")),
                key_pem=tuple(canonical_pem(p, "PUBLIC KEY") for p in e.get("key_pem") or ()),
                root_pem=tuple(canonical_pem(p, "CERTIFICATE") for p in e.get("root_pem") or ()),
            )
            for e in trust
        ),
        status=OciStatusPolicy(
            on_unknown=status.get("on_unknown"),
            operator_keys=_opt(status.get("operator_keys")),
            publisher_keys=_opt(status.get("publisher_keys")),
            key_pem=tuple(canonical_pem(p, "PUBLIC KEY") for p in status.get("key_pem") or ()),
            sources=None if sources is None else tuple((s["match"], s["url"]) for s in sources),
        ),
        allow_overrides=block.get("allow_overrides"),
        allow_oms_payload=block.get("allow_oms_payload"),
    )


# --------------------------------------------------------------------------- composition


def _and(parent: bool | None, child: bool | None, may_add: bool = True) -> bool | None:
    if parent is False or child is False:
        return False
    if not may_add:
        return parent  # a narrowing layer's true is ignored; only its false counts
    if parent is None and child is None:
        return None
    return True


def _narrow_keys(
    parent: tuple[str, ...] | None, child: tuple[str, ...] | None, may_add: bool
) -> tuple[str, ...] | None:
    if parent is None:
        return child if may_add else None
    if child is None:
        return parent
    return tuple(fp for fp in parent if fp in set(child))


def _pems(kind: str, pems: tuple[str, ...], fingerprints: tuple[str, ...]) -> tuple[str, ...]:
    label = _PEM_LABELS.get(kind, "PUBLIC KEY")
    return tuple(dict.fromkeys(p for p in pems if pem_fingerprint(p, label) in fingerprints))


def _narrow_rule(parent: OciTrustAnchor, child: OciTrustAnchor) -> OciTrustAnchor | None:
    keys = tuple(fp for fp in parent.keys if fp in child.keys)
    roots = tuple(fp for fp in parent.roots if fp in child.roots)
    if not keys and not roots:
        return None
    subjects = _narrow_keys(parent.signer_subjects, child.signer_subjects, True)
    return OciTrustAnchor(
        parent.path,
        parent.evidence,
        keys,
        roots,
        subjects,
        _pems("key_pem", parent.key_pem, keys),
        _pems("root_pem", parent.root_pem, roots),
    )


def _narrow_trust(
    parent: tuple[OciTrustAnchor, ...] | None,
    child: tuple[OciTrustAnchor, ...] | None,
    may_add: bool,
) -> tuple[OciTrustAnchor, ...] | None:
    if parent is None:
        return child if may_add else None
    if child is None:
        return parent
    kept = []
    for rule in parent:
        for narrower in child:
            if (narrower.path, narrower.evidence) == (rule.path, rule.evidence):
                narrowed = _narrow_rule(rule, narrower)
                if narrowed is not None:
                    kept.append(narrowed)
                break
    return tuple(kept)


def _compose(parent: OciPolicy, child: OciPolicy, may_add: bool) -> OciPolicy:
    oms = _and(parent.allow_oms_payload, child.allow_oms_payload, may_add)
    trust = _narrow_trust(parent.trust, child.trust, may_add)
    if trust is not None and oms is not True:
        trust = tuple(rule for rule in trust if rule.evidence != OMS_PAYLOAD)
    ps, cs = parent.status, child.status
    operator = _narrow_keys(ps.operator_keys, cs.operator_keys, may_add)
    publisher = _narrow_keys(ps.publisher_keys, cs.publisher_keys, may_add)
    pems = ps.key_pem + (cs.key_pem if may_add else ())
    sources = ps.sources if ps.sources is not None or not may_add else cs.sources
    levels = {"warn": 0, "block": 1}
    unknown = max(
        (v for v in (ps.on_unknown, cs.on_unknown) if v is not None),
        key=lambda v: levels.get(v, 1),
        default=None,
    )
    return OciPolicy(
        trust=trust,
        status=OciStatusPolicy(
            on_unknown=unknown,
            operator_keys=operator,
            publisher_keys=publisher,
            key_pem=_pems("key_pem", pems, (*(operator or ()), *(publisher or ()))),
            sources=sources,
        ),
        allow_overrides=_and(parent.allow_overrides, child.allow_overrides, may_add),
        allow_oms_payload=oms,
    )


def merge_oci(parent: OciPolicy, child: OciPolicy) -> OciPolicy:
    """Compose an ``extends:`` child (or the discovered policy under the admin layer)."""
    return _compose(parent, child, may_add=True)


def narrow_oci(org: OciPolicy, project: OciPolicy) -> OciPolicy:
    """Compose a project-level layer: it may narrow the org block, never add to it."""
    return _compose(org, project, may_add=False)


def oci_to_dict(oci: OciPolicy) -> dict | None:
    """The YAML shape of *oci* for the policy cache; ``None`` when it says nothing."""
    if oci == OciPolicy():
        return None
    s = oci.status
    return {
        "trust": None
        if oci.trust is None
        else [
            {
                "path": r.path,
                "evidence": r.evidence,
                "keys": list(r.keys),
                "roots": list(r.roots),
                "signer_subjects": _list(r.signer_subjects),
                "key_pem": list(r.key_pem),
                "root_pem": list(r.root_pem),
            }
            for r in oci.trust
        ],
        "status": {
            "on_unknown": s.on_unknown,
            "operator_keys": _list(s.operator_keys),
            "publisher_keys": _list(s.publisher_keys),
            "key_pem": list(s.key_pem),
            "sources": None
            if s.sources is None
            else [{"match": m, "url": u} for m, u in s.sources],
        },
        "allow_overrides": oci.allow_overrides,
        "allow_oms_payload": oci.allow_oms_payload,
    }


def _list(value: tuple[str, ...] | None) -> list[str] | None:
    return None if value is None else list(value)
