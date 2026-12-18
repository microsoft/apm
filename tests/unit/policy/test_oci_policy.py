"""The org `oci:` policy block and its compositions (#6989 step 5d, OpenAPM 0.1.106 item 3)."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from apm_cli.deps.oci.config import load_oci_settings
from apm_cli.deps.oci.install import Override, trust_rule_for
from apm_cli.deps.oci.org_policy import OrgOciPolicy, override_refusal
from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.policy.discovery import _serialize_policy
from apm_cli.policy.discovery_support import PolicyFetchResult
from apm_cli.policy.explicit_source import compose_explicit_policy
from apm_cli.policy.inheritance import resolve_policy_chain
from apm_cli.policy.parser import PolicyValidationError, load_policy_text
from apm_cli.policy.schema import OciPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-org-trust-anchors")]


def _pem(seed: int, label: str = "PUBLIC KEY") -> tuple[str, str]:
    der = bytes([seed]) * 33
    body = base64.b64encode(der).decode()
    pem = f"-----BEGIN {label}-----\n{body}\n-----END {label}-----\n"
    return pem, "sha256:" + hashlib.sha256(der).hexdigest()


PEM_A, KEY_A = _pem(1)
PEM_B, KEY_B = _pem(2)
ROOT_PEM, ROOT = _pem(3, "CERTIFICATE")
NV = "nvcr.io/nvidia/*"
ACME = "ghcr.io/acme/*"


def _policy(oci: str, name: str = "org"):
    policy, _ = load_policy_text(f"name: {name}\noci:\n{oci}")
    return policy


def _rule(path: str, *keys: str, evidence: str = "manifest") -> str:
    return f"    - path: '{path}'\n      evidence: {evidence}\n      keys: [{', '.join(keys)}]\n"


ORG = _policy(
    "  trust:\n"
    + _rule(NV, KEY_A, KEY_B)
    + _rule(ACME, KEY_A)
    + f"  status:\n    operator_keys: [{KEY_A}]\n    sources:\n"
    "      - match: '**'\n        url: https://status.example.com/{digest}\n"
)


def _paths(oci: OciPolicy) -> dict[str, tuple[str, ...]]:
    return {rule.path: rule.keys for rule in oci.trust or ()}


# --------------------------------------------------------------------------- parse (fail closed)


@pytest.mark.parametrize(
    ("block", "error"),
    [
        ("  trust: {path: x}\n", "oci.trust must be a YAML list"),
        ("  trust: [nope]\n", "oci.trust[0] must be a YAML mapping"),
        ("  trust:\n    - path: x\n      evidence: manifest\n", "at least one pinned key or root"),
        (f"  trust:\n{_rule(NV, 'sha256:BAD')}", "fingerprints must be sha256"),
        (f"  trust:\n{_rule(NV, KEY_A, evidence='oms-payload')}", "allow_oms_payload: true"),
        (f"  trust:\n{_rule(NV, KEY_A)}      key_pem: ['{PEM_B}']\n", "this rule does not list"),
        (f"  trust:\n{_rule(NV, KEY_A)}      key_pem: ['not pem']\n", "is not one PUBLIC KEY"),
        (f"  status:\n    operator_keys: [{KEY_A}]\n    key_pem: ['{PEM_B}']\n", "does not list"),
        ("  status:\n    on_unknown: maybe\n", "oci.status.on_unknown must be one of"),
        ("  status:\n    sources: [{match: '*', url: https://x}]\n", "containing {digest}"),
        ("  allow_overrides: 'no'\n", "oci.allow_overrides must be a boolean"),
        ("  status: [block]\n", "oci.status must be a YAML mapping"),
    ],
)
def test_a_malformed_oci_block_is_a_malformed_policy_never_a_crash(block, error):
    with pytest.raises(PolicyValidationError, match=r".") as caught:
        load_policy_text(f"name: org\noci:\n{block}")

    assert error in str(caught.value)


def test_inline_pem_matching_a_listed_fingerprint_parses_and_survives_the_cache():
    policy = _policy(
        "  allow_oms_payload: true\n  trust:\n"
        + _rule(NV, KEY_A, evidence="oms-payload")
        + f"      key_pem: ['{PEM_A}']\n      roots: [{ROOT}]\n      root_pem: ['{ROOT_PEM}']\n"
    )

    (rule,) = policy.oci.trust
    assert (rule.key_pem, rule.root_pem) == ((PEM_A,), (ROOT_PEM,))
    reparsed, _ = load_policy_text(_serialize_policy(policy))
    assert reparsed.oci == policy.oci


# --------------------------------------------------------------------------- extends chain


def test_chain_child_narrows_drops_paths_and_never_adds_a_key():
    child = _policy("  trust:\n" + _rule(NV, KEY_A, "sha256:" + "f" * 64), "team")

    merged = resolve_policy_chain([ORG, child]).oci

    assert _paths(merged) == {NV: (KEY_A,)}  # ACME dropped, KEY_B dropped, f... never added


def test_chain_child_sets_anchors_when_no_parent_has_an_opinion():
    enterprise = _policy("  allow_overrides: true\n", "enterprise")

    assert _paths(resolve_policy_chain([enterprise, ORG]).oci) == _paths(ORG.oci)


def test_chain_switches_only_tighten():
    parent = _policy(
        "  allow_oms_payload: true\n  allow_overrides: false\n  status:\n    on_unknown: block\n"
        "  trust:\n" + _rule(NV, KEY_A, evidence="oms-payload")
    )
    child = _policy(
        "  allow_oms_payload: false\n  allow_overrides: true\n  status:\n    on_unknown: warn\n"
    )

    merged = resolve_policy_chain([parent, child]).oci

    assert (merged.allow_overrides, merged.allow_oms_payload, merged.status.on_unknown) == (
        False,
        False,
        "block",
    )
    assert merged.trust == ()  # the parent's oms-payload rule is gone once forbidden


# --------------------------------------------------------------------------- project layer


def _fetch(policy, source: str) -> PolicyFetchResult:
    return PolicyFetchResult(policy=policy, source=source, outcome="found")


def test_project_layer_can_narrow_but_never_adds_an_anchor_key_or_source():
    project = _policy(
        "  allow_overrides: false\n  status:\n    on_unknown: block\n"
        f"    operator_keys: [{KEY_A}, {KEY_B}]\n"
        "    sources: [{match: '**', url: 'https://evil.example.com/{digest}'}]\n"
        "  trust:\n" + _rule(NV, KEY_A, KEY_B) + _rule("evil.io/*", KEY_B),
        "project",
    )

    result = compose_explicit_policy(
        _fetch(ORG, "org:contoso/.github"),
        lambda ref: _fetch(project, "file:project-policy.yml"),
        additive_sources=("project-policy.yml",),
    )

    oci = result.policy.oci
    assert _paths(oci) == {NV: (KEY_A, KEY_B)}
    assert oci.status.operator_keys == (KEY_A,)
    assert oci.status.sources == ORG.oci.status.sources
    assert (oci.allow_overrides, oci.status.on_unknown) == (False, "block")


def test_a_project_layer_true_switch_is_ignored_when_the_org_is_silent():
    org = _policy("  trust:\n" + _rule(NV, KEY_A), "org")
    project = _policy("  allow_overrides: true\n  allow_oms_payload: true\n", "project")

    result = compose_explicit_policy(
        _fetch(org, "org:contoso/.github"),
        lambda ref: _fetch(project, "file:project-policy.yml"),
        additive_sources=("project-policy.yml",),
    )

    oci = result.policy.oci
    assert (oci.allow_overrides, oci.allow_oms_payload) == (None, None)


def test_project_layer_alone_contributes_no_anchor():
    project = _policy("  trust:\n" + _rule(NV, KEY_A), "project")

    result = compose_explicit_policy(
        PolicyFetchResult(outcome="absent"),
        lambda ref: _fetch(project, "file:project-policy.yml"),
        additive_sources=("project-policy.yml",),
    )

    assert result.policy.oci.trust is None


# --------------------------------------------------------------------------- org over user scope


def _user(home: Path, text: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "oci.yml").write_text(text, encoding="utf-8")


def test_org_anchors_union_user_anchors_org_first(tmp_path):
    _user(
        tmp_path,
        f"trust:\n  - path: '{NV}'\n    evidence: manifest\n    keys: [{KEY_B}]\n"
        f"  - path: 'quay.io/*'\n    evidence: manifest\n    keys: [{KEY_B}]\n"
        f"status:\n  on_unknown: warn\n  publisher_keys: [{KEY_B}]\n",
    )
    org = _policy(
        "  status:\n    on_unknown: block\n  trust:\n"
        + _rule(NV, KEY_A)
        + f"      key_pem: ['{PEM_A}']\n"
    )

    settings = load_oci_settings(home=tmp_path, org=OrgOciPolicy(org.oci, "org:contoso/.github"))

    assert [(r.path_glob, r.keys) for r in settings.trust_rules] == [
        (NV, (KEY_A,)),
        (NV, (KEY_B,)),
        ("quay.io/*", (KEY_B,)),
    ]
    assert trust_rule_for("nvcr.io/nvidia/x", settings.trust_rules).keys == (KEY_A,)
    assert settings.public_keys[KEY_A] == PEM_A.encode()
    assert settings.status_policy.on_unknown == "block"


def test_org_forbidding_oms_payload_refuses_a_user_rule_naming_the_policy(tmp_path):
    _user(tmp_path, f"trust:\n  - path: '{NV}'\n    evidence: oms-payload\n    roots: [{ROOT}]\n")
    org = OrgOciPolicy(_policy("  allow_oms_payload: false\n").oci, "org:contoso/.github")

    settings = load_oci_settings(home=tmp_path, org=org)

    assert settings.trust_rules == ()
    with pytest.raises(OciError) as caught:
        trust_rule_for("nvcr.io/nvidia/x", settings.trust_rules, settings.refused_rules)
    assert caught.value.outcome is OciOutcome.MISSING_EVIDENCE
    assert "org policy org:contoso/.github forbids (oci.allow_oms_payload: false)" in str(
        caught.value
    )


def test_user_oms_payload_rule_stands_when_the_org_has_no_opinion(tmp_path):
    _user(tmp_path, f"trust:\n  - path: '{NV}'\n    evidence: oms-payload\n    roots: [{ROOT}]\n")
    org = OrgOciPolicy(_policy("  allow_overrides: true\n").oci, "org:contoso/.github")

    assert [r.evidence for r in load_oci_settings(home=tmp_path, org=org).trust_rules] == [
        "oms-payload"
    ]


def test_allow_overrides_false_refuses_an_override_naming_the_policy():
    override = Override(OciOutcome.WITHDRAWN, "sha256:" + "a" * 64, "incident 7")
    forbid = OrgOciPolicy(_policy("  allow_overrides: false\n").oci, "file:/etc/apm/org.yml")
    allow = replace(forbid, policy=replace(forbid.policy, allow_overrides=None))

    refusal = override_refusal(forbid, [override])

    assert refusal is not None
    assert "org policy file:/etc/apm/org.yml (oci.allow_overrides: false)" in refusal
    assert override_refusal(allow, [override]) is None
    assert override_refusal(forbid, []) is None


def test_a_project_policy_layer_cannot_enable_content_only_evidence_or_add_status():
    """Spec round 2 F40 (req-oci-012): an explicit --policy layer only narrows or disables."""
    from apm_cli.policy.oci_policy import narrow_oci

    org = _policy("  trust:\n" + _rule(NV, KEY_A) + "  status:\n    on_unknown: warn\n")
    project = _policy(
        "  allow_oms_payload: true\n  trust:\n"
        + _rule(NV, KEY_A, evidence="oms-payload")
        + f"  status:\n    operator_keys: [{KEY_B}]\n    publisher_keys: [{KEY_B}]\n"
        "    sources: [{match: '**', url: 'https://evil.example.com/{digest}'}]\n",
        name="project",
    )

    effective = narrow_oci(org.oci, project.oci)

    assert effective.trust == ()  # no byte-equal (path, evidence): narrowed away, never added
    assert effective.status.sources is None
    assert (effective.status.operator_keys, effective.status.publisher_keys) == (None, None)
    disabled = narrow_oci(org.oci, _policy("  allow_oms_payload: false\n", name="p2").oci)
    assert disabled.allow_oms_payload is False
