"""I3-X2: the designed install --frozen / audit --ci divergence of #5549.

I3-X2 (ruling D1): ``audit --ci`` refuses lockfile fields this APM does not know,
which ``install --frozen`` accepts. It is exempt and earns no I3 receipt; these
negative controls keep the exception narrow. The former I3-X3 (an ambiguous
harness after a multi-target fallback) is gone: several harnesses now select
their union (#5955 T3), so an ambiguity stop fails I3 like any other.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.lifecycle import oracles

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-INV-I3",
        "P-COMPAT-audit-ci-refuses-unknown-fields",
        "P-COMPAT-recorded-target-fallback",
    ),
]

_UNCERTIFIABLE = (
    "[x] 'apm audit --ci' cannot certify apm.lock.yaml: it records fields this APM does "
    "not know: dependencies[].future_dep_field. Nothing was changed.\n"
    "Upgrade, then retry:\n  apm self-update\n"
)
_AMBIGUOUS = (
    "Error: Multiple harnesses detected: claude, copilot\n"
    "Fix with one of:\n  apm install --target claude,copilot\n"
    "Or declare in apm.yml:\n  targets:\n    - claude\n    - copilot\n"
)
_FROZEN_OK = "[i] Deployed files verified against apm.lock.yaml.\n"
_AUDIT_OK = "[*] All 15 check(s) passed\n"


def _i3(frozen_output: str, audit_output: str, *, frozen: int, audit: int):
    op = SimpleNamespace(
        name="install-frozen", paired={"audit": audit}, paired_output={"audit": audit_output}
    )
    result = SimpleNamespace(returncode=frozen, stdout=frozen_output, stderr="")
    return oracles._CHECKS["I3"](None, None, result, None, op)


def test_d1_refusal_with_a_passing_frozen_install_is_exempt_and_earns_no_receipt() -> None:
    assert _i3(_FROZEN_OK, _UNCERTIFIABLE, frozen=0, audit=1) is None


def test_another_audit_failure_still_fails_i3() -> None:
    drift = "  [x] drift: drift detected: 1 file(s). Run 'apm install'\n"
    messages = [v.message for v in _i3(_FROZEN_OK, drift, frozen=0, audit=1)]
    assert messages == ["audit --ci exited 1 but install --frozen exited 0"]


def test_an_ambiguous_harness_stop_after_a_passing_audit_fails_i3() -> None:
    """#5955 T3: the I3-X3 exemption is retired; an ambiguity stop is never designed."""
    messages = [v.message for v in _i3(_AMBIGUOUS, _AUDIT_OK, frozen=2, audit=0)]
    assert "audit --ci exited 0 but install --frozen exited 2" in messages


def test_another_frozen_failure_after_a_passing_audit_still_fails_i3() -> None:
    messages = [v.message for v in _i3("[x] boom\n", _AUDIT_OK, frozen=1, audit=0)]
    assert "audit --ci exited 0 but install --frozen exited 1" in messages
