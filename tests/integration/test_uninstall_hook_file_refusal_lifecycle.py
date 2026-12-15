"""Uninstall refuses, before any change, to remove a hook script the user edited (R94b, #5593).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- an uninstall whose
hook cleanup would have to keep an edited script stops first: exit 1, the file
named once with the remedy, and apm.yml, apm.lock.yaml and every deployed file
byte-identical; once the user restores or deletes it, the same uninstall
completes. A script the user deleted (S3) is no reason to stop: exit 0.
PROMISE: P-LAW-ownership.preserve_unowned -- an edited file is never removed.
CELL: OP=uninstall PRIM=hook(script) SCOPE=project SRC=local
TGT={claude, antigravity, copilot} STATE={edited (S2), deleted (S3)}
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-ownership.preserve_unowned",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

_SPEC = "./vendor/p"


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _installed(tmp_path: Path, apm_binary_path: Path, target: str) -> tuple[ReplayWorld, Path]:
    """A hooked package installed for *target*; return the world and the deployed script."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    write(package / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash ./scripts/p.sh"}]}
        ]
    }
    write(package / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    write(package / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")
    write(package / ".apm" / "instructions" / "p.instructions.md", "---\n---\nKeep.\n")
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [_SPEC]},
            "executables": {"allow": {_SPEC: {"hooks": True}}},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    scripts = [
        path
        for path in world.project.rglob("p.sh")
        if not {"vendor", "apm_modules"} & set(path.relative_to(world.project).parts)
    ]
    assert len(scripts) == 1, scripts
    return world, scripts[0]


def _declared(world: ReplayWorld) -> bool:
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    return _SPEC in ((manifest.get("dependencies") or {}).get("apm") or [])


@pytest.mark.parametrize("target", ["claude", "antigravity", "copilot"])
def test_uninstall_refuses_an_edited_hook_script(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """S2: refused before any change, named once; after the user deletes it, uninstall completes."""
    world, script = _installed(tmp_path, apm_binary_path, target)
    script.write_text(script.read_text(encoding="utf-8") + "echo mine\n", encoding="utf-8")
    shown = script.relative_to(world.project).as_posix()
    before = _tree(world.project)

    for argv in (("uninstall", _SPEC, "--dry-run"), ("uninstall", _SPEC)):
        result = world.apm(*argv, expect=None)
        text = _text(result)
        assert result.returncode == 1, text
        assert (
            text.count(f"Cannot remove hook file {shown}: it changed since APM deployed it") == 1
        ), text
        assert "restore or delete each hook entry or file named above" in text.lower(), text
        assert _tree(world.project) == before, text
        assert text.isascii(), text

    script.unlink()
    retried = world.apm("uninstall", _SPEC, expect=None)
    assert retried.returncode == 0, _text(retried)
    assert not _declared(world), _text(retried)


@pytest.mark.parametrize("target", ["claude", "antigravity", "copilot"])
def test_uninstall_of_a_deleted_hook_script_completes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """S3: a script the user deleted is no reason to stop; nothing is named."""
    world, script = _installed(tmp_path, apm_binary_path, target)
    script.unlink()

    result = world.apm("uninstall", _SPEC, expect=None)

    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    assert not _declared(world), _text(result)
