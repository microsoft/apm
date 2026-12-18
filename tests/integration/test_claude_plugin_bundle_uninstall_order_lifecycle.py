"""Uninstalling a native local bundle refuses before it retires anything (#6826).

A bundle installed for Claude and Copilot is registered natively for Claude and
deploys loose hooks for Copilot. When a loose hook fails its ownership check,
uninstall refuses with nothing removed: the native registration stays too
(Law C, GSPuv). A native uninstall whose record update fails after the plugin is
retired is finished by the same uninstall run again (GSPt_).
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _evidence,
    _registered,
    _Scope,
    _text,
    _World,
)
from tests.lifecycle import driver, law_c
from tests.utils.apm_launcher import preloaded_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


@dataclass
class _DriverWorld:
    """The roots Law C watches for one project scope: project, HOME and APM_HOME."""

    project: Path
    home: Path
    apm_home: Path
    env: dict[str, str]

    @classmethod
    def of(cls, scope: _Scope) -> _DriverWorld:
        env = scope.world.env
        return cls(scope.root, scope.world.home, Path(env["APM_HOME"]), env)


# Removing the last bundle's pending record fails (EACCES): the update after native retirement.
_RECORD_DROP_FAULT = """
import os as _os

_real_unlink = _os.unlink


def _unlink(path, *args, **kwargs):
    if _os.path.basename(_os.fspath(path)) == ".local-bundle-pending.json":
        raise PermissionError(13, "Permission denied", _os.fspath(path))
    return _real_unlink(path, *args, **kwargs)


_os.unlink = _unlink
"""


def _uninstall(scope: _Scope, bundle: Path):
    """``apm uninstall <bundle>`` through the lifecycle driver, so Law C judges a refusal."""
    world = _DriverWorld.of(scope)
    return driver.run(world, ["uninstall", str(bundle)], entry_point=(scope.world.binary,))


def _faulted_uninstall(scope: _Scope, bundle: Path) -> subprocess.CompletedProcess[str]:
    """The engine with the injected fault, outside the driver's laws: an injected product
    failure is no refusal, and Law A reads no local bundle's native receipt, so it takes
    the plugin copy the uninstall retires for the user's."""
    directory = Path(tempfile.mkdtemp(prefix="apm-preload-"))
    engine_env = driver.driver_env(scope.world.env, "engine")
    env = {
        **preloaded_env(engine_env, _RECORD_DROP_FAULT, directory),
        "APM_TEST_PRELOAD_FAULT": "1",
    }
    return subprocess.run(
        [*driver.driver_command("engine"), "uninstall", str(bundle)],
        cwd=scope.root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,
    )


def test_a_refused_loose_hook_check_keeps_the_native_registration(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GSPuv: the loose hook checks run before native retirement, so a refusal removes nothing."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key)
    installed = scope.apm("install", "--no-policy", "--target", "claude,copilot", str(bundle))
    assert installed.returncode == 0, _evidence(installed)
    assert _registered(scope.settings) is not None, _evidence(installed)
    script = scope.root / ".github" / "hooks" / "scripts" / "rh-pack" / "scripts" / "start.sh"
    assert script.is_file(), _evidence(installed)
    script.write_text("#!/bin/sh\necho edited\n", encoding="utf-8")
    roots = law_c.world_roots(_DriverWorld.of(scope))
    before = law_c.capture(roots)

    refused = _uninstall(scope, bundle)

    assert refused.returncode != 0, _evidence(refused)
    assert "changed since APM deployed it" in _text(refused), _evidence(refused)
    assert _registered(scope.settings) is not None, _evidence(refused)
    assert law_c.capture(roots) == before, _evidence(refused)


def test_a_failed_record_update_after_native_retirement_converges_on_rerun(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GSPt_: the rerun the error names drops the parked record; a further run changes nothing."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, key = scope.world.pack()
    scope.grant(key, types=("hooks",))
    installed = scope.install(bundle)
    assert installed.returncode == 0, _evidence(installed)
    record = scope.root / "apm_modules" / ".local-bundle-pending.json"
    assert key in record.read_text(encoding="utf-8"), _evidence(installed)

    failed = _faulted_uninstall(scope, bundle)

    assert failed.returncode != 0, _evidence(failed)
    assert "could not be updated" in _text(failed), _evidence(failed)
    assert _registered(scope.settings) is None, _evidence(failed)
    assert key in record.read_text(encoding="utf-8"), _evidence(failed)

    rerun = _uninstall(scope, bundle)

    assert rerun.returncode == 0, _evidence(rerun)
    assert not record.exists() or key not in record.read_text(encoding="utf-8")
    pending = scope.apm("approve", "--pending")
    assert pending.returncode == 0, _evidence(pending)
    assert key not in _text(pending), _evidence(pending)
    roots = law_c.world_roots(_DriverWorld.of(scope))
    before = law_c.capture(roots)
    again = _uninstall(scope, bundle)
    assert law_c.capture(roots) == before, _evidence(again)
