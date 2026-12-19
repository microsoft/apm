"""The measured-budget helper's option fallback (#7139)."""

from __future__ import annotations

import faulthandler
import sys

import pytest

from tests.utils.measured_budget import EMERGENCY_MARGIN_S, exit_on_timeout, measured_budget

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


class _Config:
    """A pytest config with a 600 s shard faulthandler timeout and the given stash."""

    def __init__(self, stash: dict) -> None:
        self.stash = stash

    def getini(self, name: str) -> object:
        return {"faulthandler_timeout": 600, "faulthandler_exit_on_timeout": False}[name]


@pytest.mark.parametrize("pytest_shape", ["stream-key", "no-stream-key", "no-module"])
def test_the_emergency_deadline_needs_pytest_faulthandler_stream(
    monkeypatch: pytest.MonkeyPatch, pytest_shape: str
) -> None:
    """The re-arm reads pytest's private stderr stash key. Where that key or its module
    is missing (another pytest), the budgeted step still runs and the shard's own
    deadline stays; where it exists, faulthandler is re-armed to budget + margin (#7139)."""
    from _pytest.faulthandler import fault_handler_stderr_fd_key

    armed: list[tuple[float, object]] = []
    monkeypatch.setattr(
        faulthandler,
        "dump_traceback_later",
        lambda seconds, file=None, exit=False: armed.append((seconds, file)),
    )
    stash = {fault_handler_stderr_fd_key: 2} if pytest_shape == "stream-key" else {}
    if pytest_shape == "no-module":
        monkeypatch.setitem(sys.modules, "_pytest.faulthandler", None)
    ran = []

    with measured_budget(_Config(stash), 900, "The probe step", issue="#7139", work="its work"):
        ran.append(pytest_shape)

    assert ran == [pytest_shape]
    assert armed == ([(900 + EMERGENCY_MARGIN_S, 2)] if pytest_shape == "stream-key" else [])
