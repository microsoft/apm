"""The generated Eclipse AI Registry policies remain valid APM policy inputs."""

from pathlib import Path

import pytest

from apm_cli.policy.parser import load_policy

pytestmark = pytest.mark.unit

_FIXTURE_ROOT = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "eclipse_ai_registry"
    / "2026-12-28"
)


def test_eclipse_ai_registry_generated_policies_parse_without_pin_warnings():
    policies = sorted(_FIXTURE_ROOT.glob("*.apm-policy.yml"))
    assert len(policies) == 23

    for path in policies:
        policy, warnings = load_policy(path.read_text(encoding="utf-8"))
        assert policy is not None, path.name
        assert not any("dependencies.allow commit pin" in warning for warning in warnings), (
            path.name,
            warnings,
        )
