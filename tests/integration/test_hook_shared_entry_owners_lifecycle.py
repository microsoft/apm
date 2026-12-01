"""An identical hook entry two packages ship retires only when its last owner leaves.

PROMISE: P-LAW-ownership.preserve_unowned -- two declared packages that ship the
byte-identical merged entry each own one copy, with one record each in
``apm-hooks.json``. Uninstalling one removes exactly its copy and names nothing;
uninstalling the other removes the last, and the emptied config goes with it.
CELL: OP={install, uninstall(a then b), uninstall(b then a)} PRIM=hook(merged)
SCOPE={project,user} TGT=_MERGE_HOOK_TARGETS OWNERS=2 (identical content).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_hook_unproven_entry_notice_lifecycle import _USER_TARGETS

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

_CELLS = [
    *(
        (target, scope, order)
        for target in sorted(_MERGE_HOOK_TARGETS)
        for scope in ("project", "user")
        if scope == "project" or target in _USER_TARGETS
        for order in ("ab", "ba")
    ),
]


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _package(root: Path, name: str, tool: Path) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": f"python3 {tool}"}]}
        ]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    # A non-hook primitive, so every target records a lock row (#5570).
    write(root / ".apm" / "instructions" / f"{name}.instructions.md", "---\n---\nKeep.\n")


@pytest.mark.parametrize(("target", "scope", "order"), _CELLS)
def test_a_shared_hook_entry_retires_when_its_last_owner_leaves(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str, order: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    user = scope == "user"
    tool = tmp_path / "shared" / "tool.py"
    write(tool, "print('ok')\n")
    base = world.isolated.package_root if user else world.project / "vendor"
    specs = {}
    for name in ("a", "b"):
        _package(base / name, name, tool)
        specs[name] = str(base / name) if user else f"./vendor/{name}"
    profile = KNOWN_TARGETS[target]
    root_dir = (profile.user_root_dir or profile.root_dir) if user else profile.root_dir
    deploy = world.isolated.home if user else world.project
    config = deploy / root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    config.parent.mkdir(parents=True, exist_ok=True)
    manifest = (world.isolated.config_root if user else world.project) / "apm.yml"
    deps = [specs["a"], specs["b"]]
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": deps},
            "executables": {"allow": {dep: {"hooks": True} for dep in deps}},
        },
        manifest,
    )

    def apm(*args: str):
        if user:
            return world.apm(args[0], "-g", *args[1:], cwd=world.isolated.home, expect=None)
        return world.apm(*args, expect=None)

    def copies() -> int:
        if not config.is_file():
            return 0
        return config.read_text(encoding="utf-8").count(str(tool))

    installed = apm("install")
    assert installed.returncode == 0, _text(installed)
    assert copies() == 2, config.read_text(encoding="utf-8")

    first, last = order
    for name, left in ((first, 1), (last, 0)):
        result = apm("uninstall", specs[name])
        text = _text(result)
        assert result.returncode == 0, text
        assert "Kept " not in text and "[x]" not in text, text  # nothing named or refused
        assert "has no record of it" not in text, text
        assert copies() == left, (name, config.read_text(encoding="utf-8"))
    assert not config.exists(), config.read_text(encoding="utf-8")
