"""A hook ownership record that is a FIFO: install names it with its fix, and the fix converges (#7338).

PROMISE: P-INV-I3 / P-INV-I7 -- when ``.claude/apm-hooks.json`` (the ownership record APM
keeps beside a merged hook config) is a named pipe, ``apm install`` refuses it at the
deployment snapshot without opening it and prints the hook-config remedy (the
``hook-config-not-regular`` catalog entry): "Replace it with a regular file or remove it,
then run the same 'apm install' command again ..." (#8001). Following ``apm audit --ci``'s
printed ``apm install``, then that remedy, then ``apm install`` again ends at
``apm audit --ci`` exit 0 (project); at -g the
same refusal and remedy end at a converged ``apm install -g``
(source: #7338 record 7891235122).
CELL: OP=audit,install SRC=local-path PRIM=hook SCOPE=project|user TGT=claude
FAULT=hook ownership record is a FIFO. POLICY=enforcement=block (APM_POLICY_SOURCE in the
project, 'apm config set policy-source' at -g); every apm run is bounded by a timeout.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import write
from tests.integration.test_hook_config_special_file_lifecycle import _world

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="needs os.mkfifo"),
    pytest.mark.promise("P-INV-I3", "P-INV-I7"),
]

_REMEDY = "Replace it with a regular file or remove it, then run the same 'apm install' command"
_REMEDY_G = (
    "Replace it with a regular file or remove it, then run the same 'apm install -g' command"
)
# Enforcement on: a blocking org policy (denying an unrelated package) every run is under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


def _said(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _block_policy(world) -> Path:
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    return policy


def _enforced(result):
    """*result*, after checking the run was under the blocking policy."""
    assert "enforcement=block" in _said(result), _said(result)
    return result


def _hook_package(root: Path) -> None:
    write(root / "apm.yml", "name: hk\nversion: 1.0.0\n")
    hook = {"hooks": [{"type": "command", "command": "echo hk"}]}
    write(root / ".apm" / "hooks" / "hk.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))


def _printed_apm_commands(text: str) -> list[list[str]]:
    """The commands the output tells the user to run ("Run 'apm ...'"), verbatim."""
    found = []
    for chunk in re.split(r"\b[Rr]un '", text)[1:]:
        command = chunk.split("'", 1)[0]
        if command.startswith("apm "):
            found.append(shlex.split(command)[1:])
    return found


def test_audit_chain_with_a_fifo_hook_record_converges_through_the_printed_remedy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)  # each apm run bounded: a hang fails
    project = world.project
    world.env["APM_POLICY_SOURCE"] = str(_block_policy(world))
    _hook_package(project / "hk")
    manifest = {
        "name": "p",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": ["./hk"]},
        "executables": {"allow": {"./hk": {"hooks": True}}},
    }
    dump_yaml(manifest, project / "apm.yml")
    (project / ".claude").mkdir(exist_ok=True)
    _enforced(world.apm("install"))
    record = project / ".claude" / "apm-hooks.json"
    assert record.is_file()
    record.unlink()
    os.mkfifo(record)

    audit = world.apm("audit", "--ci", expect=None)
    assert audit.returncode == 1, _said(audit)
    printed = _printed_apm_commands(audit.stdout + audit.stderr)
    assert ["install"] in printed, _said(audit)

    refused = _enforced(world.apm("install", expect=None))  # the printed command, verbatim
    said = _said(refused)
    assert refused.returncode == 1, said
    assert (
        "Refusing to merge hooks into a config that is not a regular file: "
        f".claude/apm-hooks.json. {_REMEDY}"
    ) in said, said
    assert said.count(_REMEDY) == 1, said
    assert "named pipe" not in said and "Traceback" not in said, said
    assert record.is_fifo(), said  # never opened or replaced

    record.unlink()  # the printed remedy: remove it, then run install again
    retried = _enforced(world.apm("install", expect=None))
    assert retried.returncode == 0, _said(retried)

    # Without its record, the earlier entry cannot be proven APM's, so it is kept beside
    # the one install writes, and audit names it with its own manual step: remove the
    # entry it reports untracked, then run its printed 'apm install'.
    audit = world.apm("audit", "--ci", expect=None)
    if audit.returncode != 0:
        said = _said(audit)
        assert "Remove or restore the entry edited in .claude/settings.json yourself" in said
        pointer = said.split("Discovered/untracked: .claude/settings.json at ", 1)[1].split()[0]
        settings = project / ".claude" / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        _, _hooks, event, index, _inner, _hook = pointer.split("/")
        del data["hooks"][event][int(index)]
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        assert ["install"] in _printed_apm_commands(audit.stdout + audit.stderr), said
        assert _enforced(world.apm("install", expect=None)).returncode == 0
        audit = world.apm("audit", "--ci", expect=None)
    assert audit.returncode == 0, _said(audit)


def test_install_g_with_a_fifo_hook_record_converges_through_the_printed_remedy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)  # each apm run bounded: a hang fails
    home = world.isolated.home
    package = world.isolated.package_root / "hk"
    _hook_package(package)
    manifest = {
        "name": "user",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [str(package)]},
        "executables": {"allow": {str(package): {"hooks": True}}},
    }
    dump_yaml(manifest, world.isolated.config_root / "apm.yml")
    (home / ".claude").mkdir(exist_ok=True)
    world.apm("config", "set", "policy-source", str(_block_policy(world)), cwd=home)
    _enforced(world.apm("install", "-g", cwd=home))
    record = home / ".claude" / "apm-hooks.json"
    assert record.is_file()
    record.unlink()
    os.mkfifo(record)

    refused = _enforced(world.apm("install", "-g", cwd=home, expect=None))
    said = _said(refused)
    assert refused.returncode == 1, said
    assert (
        "Refusing to merge hooks into a config that is not a regular file: "
        f"~/.claude/apm-hooks.json. {_REMEDY_G}"
    ) in said, said
    assert said.count(_REMEDY_G) == 1, said
    assert record.is_fifo(), said

    record.unlink()  # the printed remedy: remove it, then run install again
    retried = _enforced(world.apm("install", "-g", cwd=home, expect=None))
    assert retried.returncode == 0, _said(retried)
    lock = (world.isolated.config_root / "apm.lock.yaml").read_bytes()
    again = _enforced(world.apm("install", "-g", cwd=home, expect=None))
    assert again.returncode == 0, _said(again)
    assert (world.isolated.config_root / "apm.lock.yaml").read_bytes() == lock
