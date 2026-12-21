"""A hook sidecar that is not a regular file is refused with a remedy that converges (#7338).

PROMISE: P-LAW-filesystem.regular_files_only -- a FIFO at APM's hook sidecar
(``apm-hooks.json``) is never read or copied; install refuses it by name at the
deployment snapshot, exits non-zero without hanging and leaves every path as it was.
PROMISE: every printed hint runs as printed to its stated outcome -- audit
says to run 'apm install'; install names the remedy; the remedy followed and
'apm install' run as printed leave 'apm audit --ci' clean.
CELL: OP={audit,install} PRIM=hook(merged sidecar) SCOPE=project TGT=claude FTYPE={fifo,regular}
      POLICY=APM_POLICY_SOURCE enforcement=block
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration.test_hook_config_special_file_lifecycle import (
    _full_state,
    _hook_package,
    _manifest,
    _world,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs mkfifo"),
    pytest.mark.promise("P-LAW-filesystem.regular_files_only", "P-INV-I7", "P-INV-I8"),
]

_SIDECAR = ".claude/apm-hooks.json"
_AUDIT_HINT = "Run 'apm install' to re-sync deployed files with the lockfile."
_REFUSAL = f"Refusing to install: {_SIDECAR} is a named pipe (FIFO), not a regular file, so it was not read."
_HINT = "Move it aside, then run 'apm install'"
# Enforcement on: a blocking org policy (denying an unrelated package) every run is under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


def _policy_on(world) -> None:
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    world.env["APM_POLICY_SOURCE"] = str(policy)


def _install(world, expect: int | None = 0):
    result = world.apm("install", expect=expect)
    assert "enforcement=block" in _text(result), _text(result)
    return result


def _deployed(world) -> Path:
    _policy_on(world)
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", "claude")
    (world.project / ".claude").mkdir(parents=True, exist_ok=True)
    _install(world)
    sidecar = world.project / _SIDECAR
    assert stat.S_ISREG(sidecar.lstat().st_mode), "the hook sidecar was not written"
    return sidecar


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def test_a_fifo_hook_sidecar_is_refused_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    sidecar = _deployed(world)
    sidecar.unlink()
    os.mkfifo(sidecar)

    # 1. audit sees the drift and points at install.
    audit = world.apm("audit", "--ci", cwd=world.project, expect=None)
    assert audit.returncode != 0, _text(audit)
    assert _AUDIT_HINT in _text(audit), _text(audit)

    # 2. install refuses the FIFO by name, once, with the remedy; nothing changes.
    before = _full_state(world.project)
    result = _install(world, expect=None)
    text = _text(result)
    assert result.returncode == 1, text
    assert text.count(_REFUSAL) == 1 and _HINT in text, text
    assert "Refusing to merge hooks" not in text and "Traceback" not in text, text
    assert _full_state(world.project) == before
    assert stat.S_ISFIFO(sidecar.lstat().st_mode)

    # 3. The remedy as printed: move it aside, then run 'apm install'; audit converges.
    sidecar.rename(world.isolated.work_root / "apm-hooks.json.aside")
    _install(world)
    assert stat.S_ISREG(sidecar.lstat().st_mode)
    world.apm("audit", "--ci")


def test_a_regular_hook_sidecar_reinstalls_unchanged(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: the same project with its regular sidecar re-installs and audits clean."""
    world = _world(tmp_path, apm_binary_path)
    sidecar = _deployed(world)
    before = sidecar.read_bytes()

    result = _install(world)

    assert _REFUSAL not in _text(result)
    assert sidecar.read_bytes() == before
    world.apm("audit", "--ci")
