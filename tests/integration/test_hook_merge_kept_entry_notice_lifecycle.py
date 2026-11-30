"""A hook entry kept on install or update without a record is named once (#5642).

PROMISE: P-LAW-ownership.preserve_unowned + P-LAW-outcome.status_matches_state --
when ``apm-hooks.json`` is missing or unreadable, a reinstall or update cannot
prove the package's earlier merged entry is APM's. It keeps the entry and
prints exactly one ``[!]`` line naming the config file and the entry, never a
raw logger WARNING (source: #5642 apm-scope:v1 record).
CELL: OP={install,update} PRIM=hook(merged) SCOPE=project TGT={claude,codex,gemini}
PROV={sidecar-missing,sidecar-corrupt}, plus a recorded control that names nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
    ),
]

_TARGETS = ("claude", "codex", "gemini")
_PROVS = ("missing", "corrupt")
_OPS = ("install", "update")


def _hook_package(root: Path, flag: str = "") -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    command = f"bash ./scripts/p.sh{flag}"
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")
    write(root / ".apm" / "instructions" / "p.instructions.md", "---\n---\nKeep.\n")


def _world(tmp_path: Path, binary: Path, target: str) -> tuple[ReplayWorld, Path, Path]:
    world = ReplayWorld.create(tmp_path, binary)
    package = world.project / "vendor" / "p"
    _hook_package(package)
    config = (
        world.project / KNOWN_TARGETS[target].root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    )
    config.parent.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": ["./vendor/p"]},
            "executables": {"allow": {"./vendor/p": {"hooks": True}}},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"
    return world, package, config


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("op", _OPS)
@pytest.mark.parametrize("prov", _PROVS)
@pytest.mark.parametrize("target", _TARGETS)
def test_kept_entry_without_a_record_is_named_once(
    tmp_path: Path, apm_binary_path: Path, target: str, prov: str, op: str
) -> None:
    world, package, config = _world(tmp_path, apm_binary_path, target)
    sidecar = config.parent / "apm-hooks.json"
    if prov == "missing":
        sidecar.unlink()
    else:
        sidecar.write_text("{not json", encoding="utf-8")
    _hook_package(package, " --v2")

    result = world.apm(op)

    text = _text(result)
    assert result.returncode == 0, text
    shown = f"{KNOWN_TARGETS[target].root_dir}/{config.name}"
    subject = f"Kept a hook entry in {shown} in the slot of p's PreToolUse"
    assert text.count(subject) == 1, text
    state = "is missing" if prov == "missing" else "is unreadable"
    assert f"apm-hooks.json {state}, so APM cannot prove it wrote this entry" in text, text
    assert "WARNING" not in text and "Failed to read sidecar" not in text, text
    rendered = config.read_text(encoding="utf-8")
    assert rendered.count("p.sh --v2") == 1, rendered
    assert rendered.count("p.sh") == 2, rendered  # the kept entry and the new one


@pytest.mark.parametrize("target", _TARGETS)
def test_recorded_reinstall_names_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Control: with a readable record the old entry is proven, replaced, and nothing is kept."""
    world, package, config = _world(tmp_path, apm_binary_path, target)
    _hook_package(package, " --v2")

    result = world.apm("install")

    assert result.returncode == 0, _text(result)
    assert "Kept a hook entry" not in _text(result), _text(result)
    rendered = config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1 and "p.sh --v2" in rendered, rendered
