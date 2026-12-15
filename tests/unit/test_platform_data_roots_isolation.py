"""Platform data roots outside HOME are isolated per test, like HOME itself.

On Windows the JetBrains Copilot config and the APM cache live under
%LOCALAPPDATA%. A worker-wide LOCALAPPDATA let a JetBrains directory an earlier
test wrote select the intellij runtime in a later test's MCP discovery (the
test_all_excluded_warns_and_returns_zero flake). Kept apart from module-scoped
HOME fixtures, which own HOME for their whole module.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-apm-home-resolution")]


def test_platform_data_roots_live_under_the_per_test_home() -> None:
    """Roots outside HOME are per test too, or one test's writes reach the next."""
    from apm_cli.adapters.client.intellij import _intellij_config_dir
    from apm_cli.cache.paths import get_cache_root

    home = Path.home()
    assert _intellij_config_dir().is_relative_to(home)
    assert get_cache_root(ensure=False).is_relative_to(home)
