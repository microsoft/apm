"""A native bundle registration is judged by what its receipt and catalog bind (#6826 r4).

``apm audit --ci`` never reads a malformed receipt as "none registered", proves the
catalog binds each plugin to the copy it hashes, and turns a link inside a copy into
a fingerprint finding. A project's bundle never writes Claude or Copilot settings
through a link. Every judged command runs through the lifecycle driver (Law C).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _PLUGIN,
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
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _apm(scope: _Scope, *args: str):
    world = _DriverWorld.of(scope)
    return driver.run(world, list(args), entry_point=(scope.world.binary,))


def _installed(tmp_path: Path, apm_binary_path: Path) -> _Scope:
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    installed = scope.install(bundle)
    assert installed.returncode == 0, _evidence(installed)
    assert _registered(scope.settings) is not None, _evidence(installed)
    return scope


def _malform(data: dict, how: str) -> None:
    if how == "plugins-missing":
        del data["plugins"]
    elif how == "plugins-not-object":
        data["plugins"] = list(data["plugins"])
    elif how == "record-not-object":
        data["plugins"][_PLUGIN] = "rh-pack"
    else:
        del data["version"]


@pytest.mark.parametrize(
    "how", ["plugins-missing", "plugins-not-object", "record-not-object", "no-version"]
)
def test_a_malformed_receipt_is_a_finding_never_none_registered(
    tmp_path: Path, apm_binary_path: Path, how: str
) -> None:
    """Thread 4: a receipt that is not this version's shape cannot hide a live plugin."""
    scope = _installed(tmp_path, apm_binary_path)
    data = json.loads(scope.receipt().read_text(encoding="utf-8"))
    _malform(data, how)
    scope.receipt().write_text(json.dumps(data), encoding="utf-8")

    audit = _apm(scope, "audit", "--ci", "--no-policy")

    assert audit.returncode == 1, _evidence(audit)
    assert "cannot read receipt" in _text(audit), _evidence(audit)
    assert _registered(scope.settings) is not None, _evidence(audit)


def test_a_catalog_bound_to_another_copy_is_a_finding(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Thread 5: audit hashes ./rh-pack, so a catalog that sends Claude elsewhere fails it."""
    scope = _installed(tmp_path, apm_binary_path)
    plugin = _registered(scope.settings)
    assert plugin is not None
    decoy = plugin.parent / "decoy"
    shutil.copytree(plugin, decoy)
    (decoy / "skills" / "s" / "SKILL.md").write_text("not what APM wrote\n", encoding="utf-8")
    catalog = plugin.parent / ".claude-plugin" / "marketplace.json"
    data = json.loads(catalog.read_text(encoding="utf-8"))
    for entry in data["plugins"]:
        entry["source"] = "./decoy"
    catalog.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    audit = _apm(scope, "audit", "--ci", "--no-policy")

    assert audit.returncode == 1, _evidence(audit)
    assert "names entries APM did not write here" in _text(audit), _evidence(audit)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
@pytest.mark.parametrize("harness", [".claude", ".github/copilot"])
def test_a_linked_settings_file_refuses_the_install_before_any_write(
    tmp_path: Path, apm_binary_path: Path, harness: str
) -> None:
    """Thread 6 (security): a project's bundle never writes settings outside the project."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    outside = tmp_path / "outside" / "settings.json"
    outside.parent.mkdir()
    outside.write_text("{}\n", encoding="utf-8")
    link = scope.root / harness / "settings.json"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)

    refused = _apm(scope, "install", "--no-policy", "--target", "claude", str(bundle))

    assert refused.returncode != 0, _evidence(refused)
    assert "is reached through a link" in _text(refused), _evidence(refused)
    assert outside.read_text(encoding="utf-8") == "{}\n", _evidence(refused)
    assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(refused)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_link_inside_a_plugin_copy_is_a_fingerprint_finding(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Thread 11: a link the copy now holds fails its fingerprint check; audit never crashes."""
    scope = _installed(tmp_path, apm_binary_path)
    plugin = _registered(scope.settings)
    assert plugin is not None
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="utf-8")
    (plugin / "skills" / "s" / "linked.md").symlink_to(outside)

    audit = _apm(scope, "audit", "--ci", "--no-policy")

    assert audit.returncode == 1, _evidence(audit)
    assert "does not match the fingerprint its receipt recorded" in _text(audit), _evidence(audit)
