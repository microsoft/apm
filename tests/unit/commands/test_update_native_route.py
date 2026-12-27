"""Owner-level cells for update's native-route decision (#7419): pure logic."""

from __future__ import annotations

import pytest

from apm_cli.commands.update import _pipeline_native_route, _update_native_keys
from apm_cli.models.results import InstallResult

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def test_a_named_update_keeps_an_untouched_parked_plugin_native() -> None:
    # An --only run: the pipeline processed the named package alone, while the
    # graph it recorded before the filter holds every locked row.
    result = InstallResult(
        package_types={"named": "apm_package"},
        active_package_keys=frozenset({"named", "parked"}),
        claude_native_keys={},
    )
    route = _pipeline_native_route(result, None, None)

    keys = _update_native_keys(route, locked_keys={"parked": frozenset({"claude"})})

    assert keys == {"parked": frozenset({"claude"})}


def test_a_row_this_run_processed_is_decided_by_this_run_alone() -> None:
    result = InstallResult(
        package_types={"narrowed": "marketplace_plugin"},
        active_package_keys=frozenset({"narrowed"}),
        claude_native_keys={},
    )

    keys = _update_native_keys(
        _pipeline_native_route(result, None, None),
        locked_keys={"narrowed": frozenset({"claude"})},
    )

    assert keys == {}


def test_a_routed_row_keeps_the_harnesses_this_run_routed_it_to() -> None:
    """#7465: the run's harness set wins over the lock's for a row it processed."""
    result = InstallResult(
        package_types={"parked": "marketplace_plugin"},
        claude_native_keys={"parked": frozenset({"claude"})},
    )

    keys = _update_native_keys(
        _pipeline_native_route(result, None, None),
        locked_keys={"parked": frozenset({"claude", "copilot"})},
    )

    assert keys == {"parked": frozenset({"claude"})}
