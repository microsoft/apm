"""A plugin folder no receipt owns is never adopted by a native bundle install (#6826 r5).

The folder may hold exactly the bytes the bundle would write (a copy the user
saved and put back): APM still has no record of writing it, so the install refuses,
leaves it in place and names it. Adopting it would record it as APM's, and a later
uninstall would delete the user's folder.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _evidence,
    _registered,
    _Scope,
    _text,
    _World,
)
from tests.integration.test_claude_plugin_bundle_uninstall_order_lifecycle import _DriverWorld
from tests.lifecycle import driver

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_an_unowned_folder_with_the_bundle_bytes_is_never_adopted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    installed = scope.install(bundle)
    assert installed.returncode == 0, _evidence(installed)
    plugin = _registered(scope.settings)
    assert plugin is not None, _evidence(installed)
    saved = tmp_path / "saved"
    shutil.copytree(plugin, saved)
    removed = scope.apm("uninstall", str(bundle))
    assert removed.returncode == 0, _evidence(removed)
    assert not plugin.exists(), _evidence(removed)
    shutil.copytree(saved, plugin)  # the user's own folder now: no receipt records it
    mine = _tree(plugin)
    world = _DriverWorld.of(scope)

    again = driver.run(
        world,
        ["install", "--no-policy", "--target", "claude", str(bundle)],
        entry_point=(scope.world.binary,),
    )
    driver.run(world, ["uninstall", str(bundle)], entry_point=(scope.world.binary,))

    assert again.returncode != 0, _evidence(again)
    assert "no local-bundle receipt owns it" in _text(again), _evidence(again)
    assert plugin.is_dir(), _evidence(again)
    assert _tree(plugin) == mine, _evidence(again)
