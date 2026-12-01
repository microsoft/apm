"""APMLifecycle: a withdrawn bundle approval disables its edited merged hook entries (#5667).

PROMISE: P-OWN-local-bundle-hook-trust, P-LAW-ownership.preserve_unowned -- once a
local bundle's hook approval is withdrawn, no active command runs the bundle's
scripts on any install, update or prune path, at project and user scope. A
merged entry the user edited (its matcher changed in ``.claude/settings.json``)
is taken out of the active config and kept, byte-identical as JSON, under APM's
own ``disabled-hooks`` state, named once with how to restore it; an unedited
entry is retired as before (source: #5667 apm-scope:v1 record v3).
CELL: OP=install <bundle>|install <hookless rebuild>|install|update|prune
SRC=local-bundle PRIM=hooks(merged) TGT=claude SCOPE=project|user CHANGE=edited|unedited
GATE=revoked
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    skill_md,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(os.name == "nt", reason="runs the hook commands with bash"),
    pytest.mark.promise(
        "P-OWN-local-bundle-hook-trust",
        "P-LAW-ownership.preserve_unowned",
    ),
]

_OPS = ("explicit", "explicit-hookless", "plain", "update", "prune")
_CELLS = [
    *((op, "project", change) for op in _OPS for change in ("edited", "unedited")),
    *((op, "user", change) for op in _OPS if op != "prune" for change in ("edited", "unedited")),
]


def _producer(root: Path, *, hooks: bool = True, version: str = "1.0.0") -> None:
    write(
        root / "apm.yml",
        f"name: zprod\nversion: {version}\ndescription: z\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(root / ".apm" / "skills" / "zs" / "SKILL.md", skill_md("zs"))
    hooks_dir = root / ".apm" / "hooks"
    if not hooks:
        shutil.rmtree(hooks_dir, ignore_errors=True)
        return
    hook = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
            ]
        }
    }
    write(hooks_dir / "hooks.json", json.dumps(hook))
    write(hooks_dir / "scripts" / "x.sh", '#!/bin/sh\ntouch "$ZPROD_SENTINEL"\n').chmod(0o755)
    (root / ".claude").mkdir(exist_ok=True)


@dataclass
class _Cell:
    world: MarketplacePackWorld
    user: bool
    project: Path
    producer: Path
    out: Path

    @property
    def manifest_path(self) -> Path:
        return (
            self.world.isolated.config_root / "apm.yml" if self.user else self.project / "apm.yml"
        )

    @property
    def cwd(self) -> Path:
        return self.world.isolated.home if self.user else self.project

    @property
    def base(self) -> Path:
        return self.world.isolated.home if self.user else self.project

    @property
    def settings(self) -> Path:
        return self.base / ".claude" / "settings.json"

    @property
    def state(self) -> Path:
        return self.world.isolated.config_root if self.user else self.project / ".apm"

    def apm(self, *args: str):
        scoped = (*args[:1], "-g", *args[1:]) if self.user else args
        return self.world.apm(self.cwd, *scoped, expect=None)

    def pack(self, version: str) -> tuple[Path, str]:
        self.world.apm(self.producer, "install", "--no-policy")
        self.world.apm(self.producer, "pack", "-o", str(self.out))
        bundle = self.out / f"zprod-{version}"
        info = detect_local_bundle(bundle)
        key = local_bundle_approval_key(
            info.package_id,
            str(info.plugin_json.get("version") or ""),
            info.source_dir,
            info.lockfile,
        )
        return bundle, key

    def allow(self, *keys: str) -> None:
        manifest = load_yaml(self.manifest_path)
        manifest["executables"] = {"allow": {key: {"hooks": True} for key in keys}}
        dump_yaml(manifest, self.manifest_path)

    def run_active_hooks(self, sentinel: Path) -> None:
        """Execute every command the active settings.json registers (the hook runtime)."""
        doc = (
            json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.is_file() else {}
        )
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.base), "ZPROD_SENTINEL": str(sentinel)}
        for entries in (doc.get("hooks") or {}).values():
            for entry in entries:
                for handler in entry.get("hooks") or ():
                    if isinstance(handler.get("command"), str):
                        subprocess.run(
                            ["bash", "-c", handler["command"]],
                            cwd=self.base,
                            env=env,
                            capture_output=True,
                            timeout=30,
                            check=False,
                        )


def _approved(tmp_path: Path, apm_binary_path: Path, scope: str) -> tuple[_Cell, Path]:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = world.isolated.work_root / "zprod"
    _producer(producer)
    user = scope == "user"
    project = world.consumer("consumer", targets=("claude",))
    cell = _Cell(world, user, project, producer, tmp_path / "out")
    if user:
        cell.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        dump_yaml({"name": "user", "version": "0.1.0", "targets": ["claude"]}, cell.manifest_path)
        (world.isolated.home / ".claude").mkdir(exist_ok=True)
    bundle, key = cell.pack("1.0.0")
    cell.allow(key)
    installed = cell.apm("install", "--no-policy", str(bundle))
    assert installed.returncode == 0, output(installed)
    return cell, bundle


def _named(text: str) -> int:
    return len(re.findall(r"\[!\] (?:\[[^\]]+\] )?Moved hook entry PreToolUse/", text))


def _asides(cell: _Cell) -> list[Path]:
    root = cell.state / "disabled-hooks"
    return sorted(root.rglob("*.entries.disabled")) if root.is_dir() else []


@pytest.mark.parametrize(("op", "scope", "change"), _CELLS, ids=["-".join(c) for c in _CELLS])
def test_withdrawn_approval_leaves_no_active_bundle_hook(
    tmp_path: Path, apm_binary_path: Path, op: str, scope: str, change: str
) -> None:
    cell, bundle = _approved(tmp_path, apm_binary_path, scope)
    sentinel = tmp_path / "sentinel"
    cell.run_active_hooks(sentinel)
    assert sentinel.exists(), "setup: the approved hook did not run"  # the oracle bites
    sentinel.unlink()
    doc = json.loads(cell.settings.read_text(encoding="utf-8"))
    if change == "edited":
        doc["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Write"
        cell.settings.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    edited_entry = json.loads(cell.settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
    cell.allow()  # the approval is withdrawn

    if op == "explicit":
        result = cell.apm("install", "--no-policy", str(bundle))
    elif op == "explicit-hookless":
        _producer(cell.producer, hooks=False, version="1.0.1")
        rebuilt, _key = cell.pack("1.0.1")
        result = cell.apm("install", "--no-policy", str(rebuilt))
    elif op == "plain":
        result = cell.apm("install", "--no-policy")
    elif op == "update":
        result = cell.apm("update", "--yes")
    else:
        result = cell.apm("prune")

    text = " ".join(output(result).split())
    assert result.returncode == 0, text
    cell.run_active_hooks(sentinel)
    assert not sentinel.exists(), "a command in the active config still runs the bundle's script"
    active = cell.settings.read_text(encoding="utf-8") if cell.settings.is_file() else ""
    assert "x.sh" not in active, active
    if change == "edited":
        (aside,) = _asides(cell)
        assert json.loads(aside.read_text(encoding="utf-8")) == {"PreToolUse": [edited_entry]}
        assert aside.stat().st_mode & 0o111 == 0, "the moved-aside entries are executable"
        assert _named(text) == 1, text
        assert "Moved hook entry PreToolUse/Bash|Write of local bundle" in text, text
        assert "approve the bundle again" in text, text
    else:
        assert _asides(cell) == [], "an unedited entry was moved aside instead of retired"
        assert _named(text) == 0, text
