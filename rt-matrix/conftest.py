import pytest


@pytest.fixture(autouse=True)
def _throttle_credential_gate():
    """Every throttled CLI run in a cell must satisfy the regent's credential rule (CRED_RULE, default reuse).
    Resolutions also made by the same test's no-throttle control are not counted (in_no_throttle_control)."""
    import rt5552_harness as h

    h.PENDING_EVIDENCE.clear()
    yield
    new = h.flush_evidence()
    if new:
        pytest.fail("throttle credential rule: " + "; ".join(new), pytrace=False)
