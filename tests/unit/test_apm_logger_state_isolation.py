"""A test that disables an ``apm_cli`` logger never blinds a later test (#6627 flake).

On one Windows shard an earlier test left the ``hook_integrator`` logger disabled,
so the fail-closed reconcile cells passed their outcome asserts but missed their
DEBUG record. Each case runs a real pytest session in a subprocess: one test
disables the logger, the next runs the malformed-sidecar cell's scenario, with and
without the ``tests/conftest.py`` fixture that restores logger state.
"""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]
pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_REPO_ROOT = Path(__file__).resolve().parents[2]

_TESTS = """
import json
import logging

from apm_cli.integration.hook_integrator import HookIntegrator


def test_a_disables_the_hook_integrator_logger():
    logging.getLogger("apm_cli.integration.hook_integrator").disabled = True


def test_b_malformed_sidecar_is_still_recorded(tmp_path, caplog):
    sidecar = tmp_path / ".codex" / "apm-hooks.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text("{not valid json", encoding="utf-8")
    with caplog.at_level("DEBUG"):
        stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])
    assert stats == {"files_removed": 0, "errors": 1}
    assert any(
        "malformed" in r.message.lower() or "unreadable" in r.message.lower()
        for r in caplog.records
    )
"""

_FIXTURE = """
import pytest

from tests.utils.logger_state import apm_logger_state_restored


@pytest.fixture(autouse=True)
def _restore_apm_logger_state():
    with apm_logger_state_restored():
        yield
"""


@pytest.mark.parametrize("isolated", [True, False], ids=["restored", "leaked"])
def test_a_disabled_logger_does_not_leak_into_the_next_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, isolated: bool
) -> None:
    pytester.makeconftest(textwrap.dedent(_FIXTURE) if isolated else "")
    pytester.makepyfile(test_inner=textwrap.dedent(_TESTS))
    monkeypatch.setenv(
        "PYTHONPATH", str(_REPO_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")
    )

    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-p", "no:xdist", "-p", "no:randomly"
    )

    if isolated:
        result.assert_outcomes(passed=2)
    else:
        result.assert_outcomes(passed=1, failed=1)
        assert "test_b_malformed_sidecar_is_still_recorded FAILED" in result.stdout.str() or (
            "FAILED test_inner.py::test_b_malformed_sidecar_is_still_recorded"
            in result.stdout.str()
        )


def test_a_logger_created_inside_the_block_is_reset_to_notset(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#6720 review: a logger the test created and re-levelled keeps no level."""
    import logging

    from tests.utils.logger_state import apm_logger_state_restored

    name = "apm_cli.tests_logger_state_probe.created"
    assert name not in logging.root.manager.loggerDict
    with apm_logger_state_restored():
        logging.getLogger(name).setLevel(logging.ERROR)
    assert logging.getLogger(name).level == logging.NOTSET
    assert logging.getLogger(name).disabled is False
    with caplog.at_level("DEBUG"):
        logging.getLogger(name).debug("probe after restore")
    assert [r.getMessage() for r in caplog.records if r.name == name] == ["probe after restore"]


def test_a_cli_level_on_a_placeholder_parent_is_undone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#6720 review: ``apm_cli`` may exist only as a PlaceHolder (its children were
    created first); the CLI's setLevel(WARNING) on it must not outlive the test."""
    import logging

    from tests.utils.logger_state import apm_logger_state_restored

    parent = "apm_cli.tests_logger_state_probe.parent"
    logging.getLogger(f"{parent}.child")
    assert isinstance(logging.root.manager.loggerDict[parent], logging.PlaceHolder)
    with apm_logger_state_restored():
        logging.getLogger(parent).setLevel(logging.WARNING)
    assert logging.getLogger(parent).level == logging.NOTSET
    with caplog.at_level("DEBUG"):
        logging.getLogger(f"{parent}.child").debug("child probe after restore")
    assert [r.getMessage() for r in caplog.records if r.name == f"{parent}.child"] == [
        "child probe after restore"
    ]
