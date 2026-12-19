"""The measured-budget helper's option fallback (#7139)."""

from __future__ import annotations

import pytest

from tests.utils.measured_budget import exit_on_timeout

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-architecture-linter-performance")]


def test_an_unregistered_exit_on_timeout_option_reads_as_false() -> None:
    """Pytest versions before ``faulthandler_exit_on_timeout`` raise ValueError from
    getini; the budget treats the option as off there (#7139, as #7122)."""

    class _OlderPytest:
        def getini(self, name: str) -> object:
            raise ValueError(f"unknown configuration value: {name!r}")

    class _NewerPytest:
        def getini(self, name: str) -> object:
            return True

    assert exit_on_timeout(_OlderPytest()) is False  # type: ignore[arg-type]
    assert exit_on_timeout(_NewerPytest()) is True  # type: ignore[arg-type]
