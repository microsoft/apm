"""A native bundle decides from the bytes it ships (#6826 GSPqf, QL: blocking).

"Approved means what ships": the native plan's eligibility, capability admission,
approved and withheld types, and org-policy subjects read one verified copy of the
bundle's packed files, and the projection copies from it. A writer that shows the
decision a plugin.json without hooks after the integrity check, then restores the
packed one (with hooks) as the projection is sealed, never ships unapproved hooks.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_claude_plugin_bundle_native_lifecycle import (
    _evidence,
    _registered,
    _rehash,
    _Scope,
    _World,
)
from tests.lifecycle import driver
from tests.utils.apm_launcher import preloaded_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

# After admission's integrity check passes on the bundle, plugin.json is swapped for a
# decoy without hooks; the projection's seal puts the packed bytes back.
_SWAP = """
import os as _os
from pathlib import Path as _Path

from apm_cli.bundle import local_bundle as _lb
from apm_cli.utils import sealed_files as _sf

_manifest = _Path(_os.environ["F3_SWAP_MANIFEST"])
_real_verify, _real_seal = _lb.verify_bundle_integrity, _sf.seal_image


def _verify(root, *args, **kwargs):
    errors = _real_verify(root, *args, **kwargs)
    if _Path(root).resolve() == _manifest.parent.parent.resolve():
        _manifest.write_bytes(_Path(_os.environ["F3_SWAP_DECOY"]).read_bytes())
    return errors


def _seal(*args, **kwargs):
    if str(kwargs.get("key", "")).startswith("native-bundle:"):
        _manifest.write_bytes(_Path(_os.environ["F3_SWAP_PACKED"]).read_bytes())
    return _real_seal(*args, **kwargs)


_lb.verify_bundle_integrity = _verify
_sf.seal_image = _seal
"""


def test_a_manifest_swapped_after_the_integrity_check_never_ships_unapproved_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The decision and the shipped bytes are one verified copy: the hooks are withheld
    (or the install is refused and writes nothing)."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    manifest_path = bundle / ".claude-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hooks_file = bundle / manifest["hooks"].removeprefix("./")
    manifest["hooks"] = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    hooks_file.unlink()
    lock = load_yaml(bundle / "apm.lock.yaml")
    del lock["pack"]["bundle_files"][hooks_file.relative_to(bundle).as_posix()]
    dump_yaml(lock, bundle / "apm.lock.yaml")
    _rehash(bundle, ".claude-plugin/plugin.json")
    swap = tmp_path / "swap"
    swap.mkdir()
    (swap / "packed.json").write_bytes(manifest_path.read_bytes())
    decoy = {key: value for key, value in manifest.items() if key != "hooks"}
    (swap / "decoy.json").write_text(json.dumps(decoy), encoding="utf-8")
    scope.grant(None)  # the gate is on and grants nothing
    env = {
        **preloaded_env(
            driver.driver_env(scope.world.env, "engine"),
            _SWAP,
            Path(tempfile.mkdtemp(prefix="apm-preload-")),
        ),
        "APM_TEST_PRELOAD_FAULT": "1",
        "F3_SWAP_MANIFEST": str(manifest_path),
        "F3_SWAP_PACKED": str(swap / "packed.json"),
        "F3_SWAP_DECOY": str(swap / "decoy.json"),
    }

    result = subprocess.run(
        [
            *driver.driver_command("engine"),
            "install",
            "--no-policy",
            "--target",
            "claude",
            str(bundle),
        ],
        cwd=scope.root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,
    )

    plugin = _registered(scope.settings)
    if result.returncode != 0:  # refused: nothing of the plugin is written
        assert plugin is None, _evidence(result)
        assert not (scope.root / ".agents" / "bundle-plugins").exists(), _evidence(result)
        assert not scope.receipt().exists(), _evidence(result)
        return
    assert plugin is not None, _evidence(result)
    shipped = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert "hooks" not in shipped, (shipped, _evidence(result))
