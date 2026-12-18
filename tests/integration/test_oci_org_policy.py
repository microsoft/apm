"""`apm install` of an oci:// skill under an org policy `oci:` block (#6989 step 5d).

OpenAPM 0.1.106 item 3: trust anchors come from user or org policy. The org
policy file (APM_POLICY_SOURCE) pins NVIDIA's root with inline PEM, so no
user-scope trust is needed; its switches refuse an --override and a user
oms-payload rule, each naming the policy source.
"""

from __future__ import annotations

import base64
import json

import pytest

pytest.importorskip("cryptography")

from apm_cli.core.scope import get_apm_home
from tests.integration.test_oci_install_pipeline import (
    DIGEST,
    NVIDIA_ROOT,
    REPORT,
    SKILL_DIRS,
    FakeRegistry,
    _apm,
    _nvidia_root,
    _outcomes,
    _project,
    _report,
    _trust,
    _withdraw,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-SPEC-oci-org-trust-anchors")]


@pytest.fixture
def registry():
    reg = FakeRegistry()
    yield reg
    reg.close()


def _org_policy(tmp_path, monkeypatch, oci_block: str):
    path = tmp_path / "org-policy.yml"
    path.write_text(f"name: contoso-org\nenforcement: block\noci:\n{oci_block}", encoding="utf-8")
    monkeypatch.setenv("APM_POLICY_SOURCE", str(path))
    return path


def _root_pem(tmp_path) -> str:
    body = base64.b64encode(_nvidia_root(tmp_path).read_bytes()).decode()
    return f"-----BEGIN CERTIFICATE-----{body}-----END CERTIFICATE-----"


def _org_anchor(tmp_path, *, allow_overrides: bool = True) -> str:
    return (
        "  allow_oms_payload: true\n"
        f"  allow_overrides: {str(allow_overrides).lower()}\n"
        "  trust:\n"
        "    - path: '127.0.0.1:*/nvidia/skills/*'\n"
        "      evidence: oms-payload\n"
        f"      roots: ['{NVIDIA_ROOT}']\n"
        f"      root_pem: ['{_root_pem(tmp_path)}']\n"
    )


def test_org_policy_anchor_installs_and_its_switches_refuse_naming_the_policy(
    tmp_path, monkeypatch, registry
):
    project = _project(tmp_path, registry.ref(), monkeypatch)
    assert not (get_apm_home() / "oci.yml").exists()  # no user-scope trust at all
    policy = _org_policy(tmp_path, monkeypatch, _org_anchor(tmp_path))

    installed = _apm("install", "--target", "copilot,claude")

    assert installed.exit_code == 0, installed.output
    assert all((project / d / "SKILL.md").exists() for d in SKILL_DIRS)
    (entry,) = _outcomes(project)
    assert entry["outcome"] == "ok"

    # The same org now forbids overrides: a withdrawn digest stays blocked.
    _org_policy(tmp_path, monkeypatch, _org_anchor(tmp_path, allow_overrides=False))
    (get_apm_home() / "oci.yml").write_text("", encoding="utf-8")  # status settings only
    _withdraw()
    for d in SKILL_DIRS:
        for f in (project / d).rglob("*"):
            if f.is_file():
                f.unlink()
    registry.requests.clear()

    refused = _apm(
        "install",
        "--target",
        "copilot,claude",
        "--override",
        "withdrawn",
        "--digest",
        DIGEST,
        "--reason",
        "pilot: reproduce run 42",
    )

    assert refused.exit_code == 1, refused.output
    assert "oci.allow_overrides: false" in refused.output
    assert str(policy) in refused.output
    assert registry.requests == []
    assert not (project / ".apm-local" / "audit-receipts.jsonl").exists()


def test_org_policy_forbidding_oms_payload_refuses_a_user_rule_naming_the_policy(
    tmp_path, monkeypatch, registry
):
    assert _trust(tmp_path).exit_code == 0  # a user-scope oms-payload rule
    project = _project(tmp_path, registry.ref(), monkeypatch)
    policy = _org_policy(tmp_path, monkeypatch, "  allow_oms_payload: false\n")

    result = _apm("install", "--target", "copilot,claude", "-o", REPORT)

    assert result.exit_code == 1, result.output
    assert f"outcome=missing-evidence digest={DIGEST}" in result.output  # carve-out G token
    assert not any((project / d).exists() for d in SKILL_DIRS)
    assert not (project / ".apm-local" / "oci-outcomes.json").exists()
    (entry,) = _report(project)
    assert (entry["outcome"], entry["pilot_code"]) == ("missing-evidence", "missing-evidence")
    assert "oci.allow_oms_payload: false" in entry["detail"]
    assert str(policy) in json.dumps(entry)
