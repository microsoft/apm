"""The frozen refusal over changed local content keeps --root DIR in its remedy (#7752).

PROMISE: every printed hint runs as printed to its stated outcome -- from the directory the
refused 'apm install --root DIR --frozen' ran in, the printed command accepts the change in
DIR, writes nothing in that directory, and the frozen install then exits 0.
CELL: OP=install --frozen PRIM=skill SOURCE=local ROOT={plain,space,none} TGT=claude
      POLICY=APM_POLICY_SOURCE enforcement=block
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.utils.durable_tree import durable_tree

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3", "P-INV-I7"),
]

_SKILL = ".claude/skills/s/SKILL.md"
_TIP = (
    "Restore the locked local content, or run 'apm install --no-frozen' "
    "to accept and record the local content change."
)
# Enforcement on: a blocking org policy (denying an unrelated package) every run is under.
_POLICY = {
    "name": "block-policy",
    "version": "1.0.0",
    "enforcement": "block",
    "dependencies": {"deny": ["contoso/unrelated"]},
}


def _said(result) -> str:
    return result.stdout + result.stderr


def _changed_after_install(tmp_path: Path, apm_binary_path: Path, *options: str) -> ReplayWorld:
    """A locked install (under *options*) whose local package then changes."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    policy = world.isolated.work_root / "org-policy.yml"
    dump_yaml(_POLICY, policy)
    world.env["APM_POLICY_SOURCE"] = str(policy)
    write(world.project / "pkg/apm.yml", "name: pkg\nversion: 1.0.0\n")
    _skill(world, "first")
    dump_yaml(
        {
            "name": "p",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./pkg"]},
        },
        world.project / "apm.yml",
    )
    world.apm("install", *options)
    _skill(world, "second")
    return world


def _skill(world: ReplayWorld, body: str) -> None:
    write(
        world.project / "pkg/.apm/skills/s/SKILL.md",
        f"---\nname: s\ndescription: d\n---\n{body}\n",
    )


def _printed_command(said: str) -> str:
    """The accept command between the delimiters the tip prints it in."""
    found = re.search(r"or run (['\"])(apm install .*)\1 to accept and record", said)
    assert found is not None, said
    return found.group(2)


def _argv(command: str) -> list[str]:
    """*command* as a shell splits it; a bare Windows path keeps its backslashes."""
    return shlex.split(command if "'" in command else command.replace("\\", "\\\\"))


@pytest.mark.parametrize("folder", ["out", "out dir"], ids=["plain", "space"])
def test_the_printed_accept_command_keeps_root_and_converges(
    tmp_path: Path, apm_binary_path: Path, folder: str
) -> None:
    root = tmp_path.resolve() / "w" / folder
    world = _changed_after_install(tmp_path, apm_binary_path, "--root", str(root))
    here, there = durable_tree(world.project), durable_tree(root)
    assert "first" in (root / _SKILL).read_text(encoding="utf-8")

    refused = world.apm("install", "--root", str(root), "--frozen", expect=None)

    said = _said(refused)
    assert refused.returncode == 1, said
    assert "--frozen: local dependency content does not match apm.lock.yaml." in said
    assert said.isascii(), said
    assert durable_tree(root) == there
    argv = _argv(_printed_command(said))
    assert argv == ["apm", "install", "--root", str(root), "--no-frozen"], said

    world.apm(*argv[1:])  # as printed, from the same directory

    assert "second" in (root / _SKILL).read_text(encoding="utf-8")
    assert durable_tree(world.project) == here
    world.apm("install", "--root", str(root), "--frozen")


def test_without_root_the_tip_is_unchanged(tmp_path: Path, apm_binary_path: Path) -> None:
    """Negative control: passes on main and with the change, byte for byte."""
    world = _changed_after_install(tmp_path, apm_binary_path)

    refused = world.apm("install", "--frozen", expect=None)

    assert refused.returncode == 1, _said(refused)
    assert f"[i] {_TIP}\n" in _said(refused), _said(refused)
