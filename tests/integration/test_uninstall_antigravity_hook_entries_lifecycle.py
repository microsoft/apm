"""Uninstall retires an Antigravity hook entry together with its script (#5661).

PROMISE: P-LAW-ownership.preserve_unowned -- ``apm uninstall`` of a package
removes its merged entries from ``.agents/hooks.json`` and the scripts they
run together; it never leaves an entry that runs a missing script, nor removes
a script an entry still runs. This holds for a lock an earlier APM wrote with
the scripts recorded as ``legacy`` (source: #5661 apm-scope:v1 record).
CELL: OP=uninstall SRC=local PRIM=hook(merged)+script SCOPE=project TGT=antigravity
LOCK=current|legacy-rows
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, lock_bytes, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-OWN-neutral-hook-contract",
        "P-INV-I1",
        "P-INV-I2",
    ),
]

_CONFIG = ".agents/hooks.json"
# Antigravity may render a script project-relative or relative to .agents/ (#5563).
_SCRIPT_REF = re.compile(r"(?:\.agents/|\./)(hooks/[\w.-]+/scripts/[\w.-]+\.sh)")
_NOT_DEPLOYED = "Not deployed to antigravity"
_MATCHERS = {"p": "Bash", "k": "Read"}


def _needle(name: str) -> tuple[str, str]:
    """The command text only package *name*'s entry runs (script or inline)."""
    return f"scripts/{name}.sh", f"inline-{name}"


def _package(root: Path, name: str, shape: str) -> None:
    """A hook package: its hook runs a packaged script, or is inline."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    command = f"echo inline-{name}" if shape == "inline" else f"bash ./scripts/{name}.sh"
    # Antigravity accepts only documented tool matchers (#5563); distinct per package.
    matcher = _MATCHERS[name]
    hooks = {
        "PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    if shape != "inline":
        write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")
    if shape == "skill":
        write(
            root / ".apm" / "skills" / f"{name}-skill" / "SKILL.md",
            f"---\nname: {name}-skill\ndescription: A skill.\n---\nUse it.\n",
        )


def _entries(world: ReplayWorld, name: str) -> list:
    """Package *name*'s entries anywhere in Antigravity's container layout.

    Keyed on the ownership marker or the command only *name* runs, never the
    matcher (two packages may share one, and #5563 allows only tool names).
    """
    path = world.project / _CONFIG
    found: list = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            body = json.dumps(node)
            if node.get("_apm_source") == f"_local/{name}" or (
                "matcher" in node and any(needle in body for needle in _needle(name))
            ):
                found.append(node)
                return
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json.loads(path.read_text(encoding="utf-8")) if path.exists() else {})
    return found


def _referenced_scripts(world: ReplayWorld) -> set[str]:
    path = world.project / _CONFIG
    if not path.exists():
        return set()
    # Normalized to the deployed path under .agents/, whichever form the config uses.
    return {f".agents/{rel}" for rel in _SCRIPT_REF.findall(path.read_text(encoding="utf-8"))}


def _assert_no_dangling(world: ReplayWorld, removed: set[str]) -> None:
    """No entry runs a missing script, and no script went while an entry runs it."""
    referenced = _referenced_scripts(world)
    missing = sorted(ref for ref in referenced if not (world.project / ref).is_file())
    assert not missing, f"entries run missing scripts: {missing}"
    assert not referenced & removed, sorted(referenced & removed)


def _record_scripts_as_legacy(world: ReplayWorld) -> None:
    """The lock v0.39.2 wrote: copied hook scripts recorded as unattributed.

    An APM that still records them as ``legacy`` leaves nothing to rewrite.
    """
    lock_path = world.project / "apm.lock.yaml"
    text = re.sub(
        r"target: antigravity\n(\s+)value: (\.agents/hooks/)",
        r"target: legacy\n\1value: \2",
        lock_path.read_text(encoding="utf-8"),
    )
    lock_path.write_text(text, encoding="utf-8")


def _rows(world: ReplayWorld) -> dict[str, str]:
    lock = load_yaml(world.project / "apm.lock.yaml") or {}
    return {row["value"]: row.get("target") for row in lock.get("deployments") or []}


@pytest.mark.parametrize(
    ("shape", "recorded"),
    [
        ("script", "antigravity"),
        ("script", "legacy"),
        ("inline", "antigravity"),  # control: no script rows
        ("skill", "legacy"),  # control: a skill row names antigravity
    ],
)
def test_uninstall_retires_an_antigravity_hook_with_its_script(
    tmp_path: Path, apm_binary_path: Path, shape: str, recorded: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".agents").mkdir()
    _package(world.project / "vendor" / "p", "p", shape)
    _package(world.project / "vendor" / "k", "k", "inline")  # a survivor, no script rows
    deps = ["./vendor/p", "./vendor/k"]
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["antigravity"],
            "dependencies": {"apm": deps},
            "executables": {"allow": {key: {"hooks": True} for key in deps}},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    script = ".agents/hooks/p/scripts/p.sh"
    assert _entries(world, "p") and _entries(world, "k"), "the hooks did not deploy"
    if shape != "inline":
        assert (world.project / script).is_file()
        assert script in _referenced_scripts(world), "the oracle sees no script reference"
    if recorded == "legacy":
        _record_scripts_as_legacy(world)
        assert _rows(world).get(script) == "legacy"
    k_entries = _entries(world, "k")

    result = world.apm("uninstall", "./vendor/p", expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert _NOT_DEPLOYED not in text, text
    # The entry and its script are retired together (#5661).
    assert not _entries(world, "p"), "p's merged entry stayed"
    assert not (world.project / script).exists(), "p's script stayed"
    assert not any(path.startswith(".agents/hooks/p/") for path in _rows(world))
    _assert_no_dangling(world, removed={script})
    assert _entries(world, "k") == k_entries, "the survivor's entry changed"

    # I2: the next install converges; a second one changes nothing.
    world.apm("install")
    before = ((world.project / _CONFIG).read_bytes(), lock_bytes(world.project))
    world.apm("install")
    assert ((world.project / _CONFIG).read_bytes(), lock_bytes(world.project)) == before
    _assert_no_dangling(world, removed={script})
