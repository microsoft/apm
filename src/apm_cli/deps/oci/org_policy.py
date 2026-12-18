"""Org policy over user-scope OCI settings (#6989, OpenAPM 0.1.106 item 3).

The ``oci:`` block of the effective apm-policy (already merged and narrowed by
:mod:`apm_cli.policy.oci_policy`) composes with ``$APM_HOME/oci.yml`` here:

* trust anchors are the UNION of org and user rules; org rules come first, so
  for an origin both cover, the org rule decides (first match wins);
* ``allow_oms_payload: false`` refuses user ``oms-payload`` rules: an origin
  they cover is refused with ``missing-evidence`` naming the policy source;
* ``on_unknown`` is the stricter of org and user; status keys are the union;
  org status sources are asked before user ones;
* ``allow_overrides: false`` refuses ``--override`` (:func:`override_refusal`).

Every refusal names the policy source. Nothing here fetches key material.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .trust import TrustRule


@dataclass(frozen=True)
class OrgOciPolicy:
    """The effective org ``oci:`` block and the policy source it came from."""

    policy: Any  # apm_cli.policy.schema.OciPolicy
    source: str


@dataclass(frozen=True)
class RefusedRule:
    """A user trust rule org policy forbids; an origin it covers is refused."""

    path_glob: str
    detail: str

    def matches(self, origin: str) -> bool:
        from ...policy.matcher import matches_pattern  # Section 6.5 grammar

        return matches_pattern(origin, self.path_glob)


@dataclass(frozen=True)
class ComposedTrust:
    rules: tuple[TrustRule, ...]
    refused: tuple[RefusedRule, ...]
    key_pems: dict[str, bytes]
    root_ders: dict[str, bytes]
    operator_keys: tuple[str, ...]
    publisher_keys: tuple[str, ...]
    on_unknown: str
    sources: tuple[tuple[str, str], ...]


def _org_rules(org: OrgOciPolicy) -> tuple[TrustRule, ...]:
    return tuple(
        TrustRule(
            a.path,
            a.evidence,
            keys=a.keys,
            roots=a.roots,
            signer_subjects=a.signer_subjects,
        )
        for a in org.policy.trust or ()
    )


def org_fingerprints(org: OrgOciPolicy | None) -> tuple[list[str], list[str]]:
    """``(key fingerprints, root fingerprints)`` the org block names."""
    if org is None:
        return [], []
    keys = [fp for a in org.policy.trust or () for fp in a.keys]
    keys += list(org.policy.status.operator_keys or ()) + list(
        org.policy.status.publisher_keys or ()
    )
    return keys, [fp for a in org.policy.trust or () for fp in a.roots]


def compose_trust(
    org: OrgOciPolicy | None,
    *,
    user_rules: Sequence[TrustRule],
    user_operator: Sequence[str],
    user_publisher: Sequence[str],
    user_on_unknown: str,
    user_sources: Sequence[tuple[str, str]],
    stored: Callable[[str, list[str]], Mapping[str, bytes]],
    user_file: str,
) -> ComposedTrust:
    """Compose org and user trust; *stored(kind, fps)* reads user-scope material."""
    from ...policy.oci_policy import OMS_PAYLOAD, pem_der, pem_fingerprint

    if org is None:
        org_rules: tuple[TrustRule, ...] = ()
        oms_forbidden, status = False, None
    else:
        org_rules = _org_rules(org)
        oms_forbidden, status = org.policy.allow_oms_payload is False, org.policy.status
    refused = tuple(
        RefusedRule(
            r.path_glob,
            f"trust rule {r.path_glob!r} in {user_file} uses evidence oms-payload, which org "
            f"policy {org.source} forbids (oci.allow_oms_payload: false)",
        )
        for r in user_rules
        if oms_forbidden and r.evidence == OMS_PAYLOAD
    )
    kept_user = tuple(r for r in user_rules if not (oms_forbidden and r.evidence == OMS_PAYLOAD))
    rules = org_rules + kept_user
    operator = tuple(dict.fromkeys([*((status and status.operator_keys) or ()), *user_operator]))
    publisher = tuple(dict.fromkeys([*((status and status.publisher_keys) or ()), *user_publisher]))
    key_fps = [k for r in rules for k in r.keys] + list(operator) + list(publisher)
    root_fps = [fp for r in rules for fp in r.roots]
    key_pems = dict(stored("keys", key_fps))
    root_ders = dict(stored("roots", root_fps))
    for anchor in (org.policy.trust or ()) if org is not None else ():
        for pem in anchor.key_pem:
            key_pems.setdefault(pem_fingerprint(pem, "PUBLIC KEY"), pem.encode())
        for pem in anchor.root_pem:
            root_ders.setdefault(pem_fingerprint(pem, "CERTIFICATE"), pem_der(pem, "CERTIFICATE"))
    for pem in status.key_pem if status is not None else ():
        key_pems.setdefault(pem_fingerprint(pem, "PUBLIC KEY"), pem.encode())
    on_unknown = (
        "block" if "block" in (user_on_unknown, getattr(status, "on_unknown", None)) else "warn"
    )
    return ComposedTrust(
        rules=rules,
        refused=refused,
        key_pems=key_pems,
        root_ders=root_ders,
        operator_keys=operator,
        publisher_keys=publisher,
        on_unknown=on_unknown,
        sources=tuple((status and status.sources) or ()) + tuple(user_sources),
    )


def override_refusal(org: OrgOciPolicy | None, overrides: Sequence[Any]) -> str | None:
    """Why org policy refuses *overrides*, or ``None`` when it allows them."""
    if not overrides or org is None or org.policy.allow_overrides is not False:
        return None
    digests = ", ".join(sorted({o.digest for o in overrides}))
    return (
        f"--override for {digests} refused by org policy {org.source} "
        "(oci.allow_overrides: false); nothing was installed"
    )
