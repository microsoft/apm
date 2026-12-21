"""A hook sidecar that is not a regular file is refused with a remedy that converges (#7338).

PROMISE: P-LAW-filesystem.regular_files_only -- a FIFO at APM's hook sidecar
(``apm-hooks.json``) is never read or copied; install refuses it by name at the
deployment snapshot, exits non-zero without hanging and leaves every path as it was.
PROMISE: every printed hint runs as printed to its stated outcome -- audit
says to run 'apm install'; install names the remedy; the remedy followed and
'apm install' run as printed leave 'apm audit --ci' clean.
CELL: OP={audit,install} PRIM=hook(merged sidecar) SCOPE=project TGT=claude FTYPE={fifo,regular}
      POLICY={none,explicit --policy enforcement=block}
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration.test_hook_config_special_file_lifecycle import (
    _HINT,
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
_REFUSAL = f"Refusing to merge hooks into a config that is not a regular file: {_SIDECAR}."
# Enforcement on: a blocking policy (denying an unrelated package) the chain runs under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


def _policy_args(world, policy: str) -> tuple[str, ...]:
    if policy == "none":
        return ()
    dump_yaml(_POLICY, world.project / "org-policy.yml")
    return ("--policy", "./org-policy.yml")


def _deployed(world, *policy: str) -> Path:
    _hook_package(world.project / "vendor" / "p")
    _manifest(world.project / "apm.yml", "./vendor/p", "claude")
    (world.project / ".claude").mkdir(parents=True, exist_ok=True)
    world.apm("install", *policy)
    sidecar = world.project / _SIDECAR
    assert stat.S_ISREG(sidecar.lstat().st_mode), "the hook sidecar was not written"
    return sidecar


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("policy", ["none", "block"])
def test_a_fifo_hook_sidecar_is_refused_with_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path, policy: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    args = _policy_args(world, policy)
    sidecar = _deployed(world, *args)
    sidecar.unlink()
    os.mkfifo(sidecar)

    # 1. audit sees the drift and points at install.
    audit = world.apm("audit", "--ci", *args, cwd=world.project, expect=None)
    assert audit.returncode != 0, _text(audit)
    assert _AUDIT_HINT in _text(audit), _text(audit)

    # 2. install refuses the FIFO by name, once, with the remedy; nothing changes.
    before = _full_state(world.project)
    result = world.apm("install", *args, expect=None)
    text = _text(result)
    assert result.returncode == 1, text
    assert text.count(_REFUSAL) == 1 and _HINT in text, text
    assert "is a named pipe" not in text and "Traceback" not in text, text
    assert _full_state(world.project) == before
    assert stat.S_ISFIFO(sidecar.lstat().st_mode)

    # 3. The remedy as printed: remove it, then run 'apm install'; audit converges.
    sidecar.unlink()
    world.apm("install", *args)
    assert stat.S_ISREG(sidecar.lstat().st_mode)
    world.apm("audit", "--ci", *args)


def test_a_regular_hook_sidecar_reinstalls_unchanged(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: the same project with its regular sidecar re-installs and audits clean."""
    world = _world(tmp_path, apm_binary_path)
    sidecar = _deployed(world)
    before = sidecar.read_bytes()

    result = world.apm("install")

    assert _REFUSAL not in _text(result)
    assert sidecar.read_bytes() == before
    world.apm("audit", "--ci")
