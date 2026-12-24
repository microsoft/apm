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
        claude_native_keys=frozenset(),
    )
    route = _pipeline_native_route(result, None, None)

    keys = _update_native_keys(route, locked_keys=frozenset({"parked"}))

    assert keys == frozenset({"parked"})


def test_a_row_this_run_processed_is_decided_by_this_run_alone() -> None:
    result = InstallResult(
        package_types={"narrowed": "marketplace_plugin"},
        active_package_keys=frozenset({"narrowed"}),
        claude_native_keys=frozenset(),
    )

    keys = _update_native_keys(
        _pipeline_native_route(result, None, None), locked_keys=frozenset({"narrowed"})
    )

    assert keys == frozenset()
