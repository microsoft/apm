"""apm uninstall retires the package's own executables.allow approval (#5694).

PROMISE: P-INV-I4 -- a revoked grant never outlives its package: after
``apm uninstall <pkg>`` the package's own ``executables.allow`` key is gone
(in the same apm.yml write that drops the dependency, named once), so a
later install of that package deploys no hook until it is approved again.
Every other key, and the key of a package that stays installed because
another package still needs it, is byte-identical. ``--dry-run`` names the
key and writes nothing (I5). The same holds at user scope (-g).
CELL: OP=uninstall SRC=local|git PRIM=hook SCOPE=project|user GATE=approved
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I4", "P-INV-I5", "P-INV-I9"),
]

_REMOVED = "Removed approval for {key} from executables.allow"
_WITHHELD = "hooks skipped (not approved in executables.allow)"


def _hook_package(root: Path, name: str) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [
            {
                "matcher": name,
                "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}],
            }
        ]
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


def _project(tmp_path: Path, apm_binary_path: Path) -> ReplayWorld:
    """Two approved local hook packages and a user's own key for an undeclared package."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    for name in ("p", "q"):
        _hook_package(world.project / "vendor" / name, name)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/p", "./vendor/q"]},
            "executables": {
                "allow": {
                    "./vendor/p": {"hooks": True},
                    "./vendor/q": {"hooks": True},
                    "acme/tool": {"hooks": True},  # the user's own entry, no dependency
                }
            },
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    assert "p.sh" in _settings(world), "the approved hook did not deploy"
    return world


def _settings(world: ReplayWorld) -> str:
    config = world.project / ".claude" / "settings.json"
    return config.read_text(encoding="utf-8") if config.exists() else ""


def _allow(manifest_path: Path) -> dict:
    manifest = load_yaml(manifest_path) or {}
    return dict((manifest.get("executables") or {}).get("allow") or {})


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def test_uninstall_removes_only_the_packages_own_approval(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _project(tmp_path, apm_binary_path)
    manifest_path = world.project / "apm.yml"
    before = _allow(manifest_path)

    result = world.apm("uninstall", "./vendor/p", expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    manifest = load_yaml(manifest_path)
    assert manifest["dependencies"]["apm"] == ["./vendor/q"], manifest
    after = _allow(manifest_path)
    assert after == {key: before[key] for key in ("./vendor/q", "acme/tool")}, after
    assert text.count(_REMOVED.format(key="./vendor/p")) == 1, text
    assert text.count("Removed approval for ") == 1, text  # q and acme/tool: no line (==0)


def test_a_reinstalled_package_needs_a_fresh_approval(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _project(tmp_path, apm_binary_path)
    world.apm("uninstall", "./vendor/p")
    assert "p.sh" not in _settings(world)

    reinstalled = world.apm("install", "./vendor/p", expect=None)

    text = _text(reinstalled)
    assert reinstalled.returncode == 0, text
    assert "./vendor/p" not in _allow(world.project / "apm.yml")
    assert "p.sh" not in _settings(world), "the hook deployed on a retired approval"
    assert text.count(_WITHHELD) == 1, text
    withheld_line = text.split(_WITHHELD, 1)[1].split("[", 1)[0]
    assert withheld_line.count("apm approve ") == 1, withheld_line

    # I2 before approval: a rerun deploys no hook and changes no byte.
    settled = (_settings(world), (world.project / "apm.yml").read_bytes())
    rerun = world.apm("install", expect=None)
    assert rerun.returncode == 0, _text(rerun)
    assert (_settings(world), (world.project / "apm.yml").read_bytes()) == settled

    approved = world.apm("approve", "./vendor/p", expect=None)
    assert approved.returncode == 0, _text(approved)
    deployed = world.apm("install", expect=None)

    assert deployed.returncode == 0, _text(deployed)
    assert "p.sh" in _settings(world), _text(deployed)


def test_retiring_the_only_approval_keeps_the_gate_on(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The last grant goes, the (now empty) executables block stays: the gate is still on."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    _hook_package(world.project / "vendor" / "p", "p")
    manifest_path = world.project / "apm.yml"
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/p"]},
            "executables": {"allow": {"./vendor/p": {"hooks": True}}},
        },
        manifest_path,
    )
    world.apm("install")
    assert "p.sh" in _settings(world), "the approved hook did not deploy"

    result = world.apm("uninstall", "./vendor/p", expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(_REMOVED.format(key="./vendor/p")) == 1, text
    assert (load_yaml(manifest_path) or {}).get("executables") == {"allow": {}}

    reinstalled = world.apm("install", "./vendor/p", expect=None)

    assert reinstalled.returncode == 0, _text(reinstalled)
    assert "p.sh" not in _settings(world), "the hook deployed with the gate turned off"
    assert _text(reinstalled).count(_WITHHELD) == 1, _text(reinstalled)


def test_uninstall_dry_run_names_the_approval_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _project(tmp_path, apm_binary_path)
    manifest_path = world.project / "apm.yml"
    before = manifest_path.read_bytes()

    result = world.apm("uninstall", "--dry-run", "./vendor/p", expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert manifest_path.read_bytes() == before, "the dry run wrote apm.yml"
    assert text.count("- approval for ./vendor/p from executables.allow") == 1, text
    assert "./vendor/q from executables.allow" not in text, text


def _skill_package(root: Path, name: str, deps: tuple[str, ...] = ()) -> None:
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    write(root / "apm.yml", manifest)
    write(
        root / f".apm/skills/{name}-skill/SKILL.md",
        f"---\nname: {name}-skill\ndescription: Skill of {name}\n---\n# {name}\n",
    )


def test_a_still_needed_package_keeps_its_approval(tmp_path: Path, apm_binary_path: Path) -> None:
    """test/e stays installed because test/d still depends on it: its key stays."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    world.publish("e", _skill_package)
    world.publish("d", lambda root, name: _skill_package(root, name, ("test/e",)))
    # test/d still needs test/e; acme/tool is the user's own entry for no dependency.
    allow = {"test/e": {"hooks": True}, "test/d": {"hooks": True}, "acme/tool": {"hooks": True}}
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["test/d", "test/e"]},
            "executables": {"allow": allow},
        },
        world.project / "apm.yml",
    )
    world.apm("install")

    result = world.apm("uninstall", "test/e", expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert "test/e stays installed because test/d still depends on it" in text, text
    assert _allow(world.project / "apm.yml") == allow
    assert text.count("Removed approval for ") == 0, text


def test_user_scope_uninstall_retires_the_approval(tmp_path: Path, apm_binary_path: Path) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_manifest = world.isolated.home, world.isolated.config_root / "apm.yml"
    q = world.isolated.package_root / "q"
    _hook_package(q, "q")
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(q)]},
            "executables": {"allow": {str(q): {"hooks": True}, "acme/tool": {"hooks": True}}},
        },
        user_manifest,
    )
    world.apm("install", "-g", cwd=home)

    result = world.apm("uninstall", "-g", str(q), cwd=home, expect=None)

    text = _text(result)
    assert result.returncode == 0, text
    assert _allow(user_manifest) == {"acme/tool": {"hooks": True}}
    assert text.count(_REMOVED.format(key=str(q))) == 1, text
    assert text.count("Removed approval for ") == 1, text
