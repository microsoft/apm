import pytest


@pytest.fixture(autouse=True)
def _throttle_credential_gate():
    """Every throttled CLI run in a cell must satisfy the regent's credential rule (CRED_RULE, default reuse)."""
    import rt5552_harness as h

    start = len(h.THROTTLE_VIOLATIONS)
    yield
    new = h.THROTTLE_VIOLATIONS[start:]
    if new:
        pytest.fail("throttle credential rule: " + "; ".join(new), pytrace=False)
