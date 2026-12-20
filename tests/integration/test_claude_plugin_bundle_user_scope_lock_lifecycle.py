"""``apm install -g <bundle>`` records a hook-less packed plugin in the user lock (#7152).

``apm pack --format claude-plugin`` writes only a root ``plugin.json`` when the
plugin has no hooks. Installed at user scope with the command ``apm pack``
prints, the plugin must be registered whole and recorded in the user lockfile
as a ``native_plugin`` row, as the same plugin declared in the user manifest
is: the row is what ``apm uninstall -g``, ``apm audit`` and the next install
read. On 1.0.0 the hook-less bundle was parked, nothing was recorded, and the
command still exited 0.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.integration._claude_plugin_bundle_kit import _PLUGIN, _evidence, _Scope, _World
from tests.integration.test_claude_plugin_bundle_whole_native_lifecycle import _hookless

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_USER_MARKETPLACE = re.compile(r"^apm-u-[0-9a-f]{8}$")


def test_a_user_scope_bundle_install_records_its_native_plugin_in_the_user_lock(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7152: the printed ``apm install -g <bundle>`` locks the plugin it registered."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "user")
    bundle = _hookless(scope.world)
    lock_path = Path(scope.world.env["APM_HOME"]) / "apm.lock.yaml"

    result = scope.install(bundle)

    out = result.stdout + result.stderr
    assert result.returncode == 0, _evidence(result)
    assert "Parked native plugin" not in out, _evidence(result)
    assert lock_path.is_file(), _evidence(result)
    rows = yaml.safe_load(lock_path.read_text(encoding="utf-8")).get("dependencies") or []
    assert len(rows) == 1, (rows, _evidence(result))
    row = rows[0]
    native = row.get("native_plugin") or {}
    assert native.get("name") == _PLUGIN, row
    assert native.get("root") == f".agents/plugins/{_PLUGIN}", row
    assert _USER_MARKETPLACE.match((native.get("marketplace") or {}).get("name", "")), row
    assert row.get("native_declared") == ["claude"], row
    assert (scope.world.home / ".agents" / "plugins" / _PLUGIN / "plugin.json").is_file(), row
