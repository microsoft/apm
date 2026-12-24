"""``apm uninstall -g`` when a merged user hook config is a link that resolves nowhere (#7321).

PROMISE: P-INV-I7 / P-INV-I1 -- after ``apm install -g`` merged a package's hooks into a
user hook config (``~/.gemini/settings.json``, ``~/.claude/settings.json``, ...), that
config turning into a link that resolves nowhere (a loop, or a missing target) makes
``apm uninstall -g <package>`` refuse before any change: exit 1, one line naming the
link and its fix, never ``Uninstall complete``, HOME and the user lock byte-identical.
Once the link points at its file again, the same uninstall removes the package and its
hook entry. A regular config and a link to a regular file behave as on main (source:
#7321 record 7889581936; uninstall.md "User scope (-g)").

CELL: OP=uninstall SRC=local-path PRIM=hook SCOPE=user TGT={claude, cursor, codex, gemini}
LINK=loop|dangling
CELL: OP=uninstall SRC=local-path PRIM=hook SCOPE=user TGT=gemini LINK=none|file (controls)
"""

from __future__ import annotations

import json
import os
import sys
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
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    pytest.mark.promise("P-INV-I1", "P-INV-I7"),
]

_COMPLETE = "Uninstall complete"
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_POLICY_APPLIED = "enforcement=block"


def _user_hook_targets() -> list[str]:
    """Merged-hook targets whose hooks deploy at user scope."""
    return sorted(
        name
        for name in _MERGE_HOOK_TARGETS
        if (target := KNOWN_TARGETS.get(name)) is not None
        and target.user_supported
        and "hooks" not in target.unsupported_user_primitives
    )


def _state(home: Path) -> dict[str, bytes | str]:
    """Every file under HOME (links by their pointer), the transient caches aside."""
    transient = (home / ".apm" / "apm_modules", home / ".cache")
    found: dict[str, bytes | str] = {}
    for path in sorted(home.rglob("*")):
        if any(path.is_relative_to(root) for root in transient):
            continue
        rel = path.relative_to(home).as_posix()
        if path.is_symlink():
            found[rel] = "-> " + os.readlink(path)
        elif path.is_file():
            found[rel] = path.read_bytes()
    return found


def _installed(tmp_path: Path, apm_binary_path: Path, target: str):
    """A user scope targeting *target* with a local package whose hook was merged into
    the target's user hook config; returns (world, home, package, config)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "hk"
    write(package / "apm.yml", "name: hk\nversion: 1.0.0\n")
    hook = {"hooks": [{"type": "command", "command": "echo hk"}]}
    write(package / ".apm" / "hooks" / "hk.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))
    profile = KNOWN_TARGETS[target]
    root = home / (profile.user_root_dir or profile.root_dir)
    root.mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": [target],
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        world.isolated.config_root / "apm.yml",
    )
    # Policy ON: a block-mode org policy is the user scope's selected policy source.
    policy = world.isolated.work_root / "org-policy.yml"
    write(policy, _POLICY)
    world.apm("config", "set", "policy-source", str(policy), cwd=home)
    installed = world.apm("install", "-g", str(package), cwd=home)
    assert _POLICY_APPLIED in installed.stdout + installed.stderr, installed.stdout
    config = root / _MERGE_HOOK_TARGETS[target].config_filename
    assert "echo hk" in config.read_text(encoding="utf-8"), "the hook was not merged"
    return world, home, package, config


def _relink(config: Path, kind: str) -> Path:
    """Move the config aside as the user's real file and leave *kind* of link in its place."""
    real = config.with_name("real-" + config.name)
    config.rename(real)
    pointer = {"loop": config.name, "dangling": "gone-" + config.name, "file": real.name}[kind]
    os.symlink(pointer, config)
    return real


@pytest.mark.parametrize("kind", ["loop", "dangling"])
@pytest.mark.parametrize("target", _user_hook_targets())
def test_uninstall_g_refuses_a_hook_config_link_that_resolves_nowhere(
    tmp_path: Path, apm_binary_path: Path, target: str, kind: str
) -> None:
    """The refusal names the link once, changes nothing, and its fix then uninstalls."""
    world, home, package, config = _installed(tmp_path, apm_binary_path, target)
    real = _relink(config, kind)
    lock = world.isolated.config_root / "apm.lock.yaml"
    before = _state(home)

    refused = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    said = " ".join((refused.stdout + refused.stderr).split())
    why = "it is a symlink loop" if kind == "loop" else "its target does not exist"
    expected = (
        f"Uninstall stopped: Refusing to remove through the link {config} -> "
        f"{os.readlink(config)}: it resolves nowhere ({why}). Point it at the file it named "
        "when APM installed through it, then retry. No APM writes were made."
    )
    assert refused.returncode == 1, said
    assert expected in said, said
    assert said.count("Refusing to remove through the link") == 1, said
    assert _COMPLETE not in said and "Traceback" not in said, said
    assert said.isascii(), said
    assert _state(home) == before
    assert "_local/hk" in lock.read_text(encoding="utf-8")

    # The printed fix: point the link at its file, then retry.
    config.unlink()
    os.symlink(real.name, config)
    retried = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)
    again = " ".join((retried.stdout + retried.stderr).split())
    assert retried.returncode == 0, again
    assert _COMPLETE in again, again
    assert config.is_symlink() and "echo hk" not in real.read_text(encoding="utf-8")
    assert "_local/hk" not in lock.read_text(encoding="utf-8")


@pytest.mark.parametrize("kind", ["regular", "file"])
def test_uninstall_g_with_a_readable_hook_config_is_unchanged(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """Controls: a regular config, and a link to a regular file, uninstall as before."""
    world, home, package, config = _installed(tmp_path, apm_binary_path, "gemini")
    real = _relink(config, kind) if kind == "file" else config

    removed = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert _COMPLETE in said and "Refusing" not in said, said
    assert not real.exists() or "echo hk" not in real.read_text(encoding="utf-8")
    lock = world.isolated.config_root / "apm.lock.yaml"
    assert "_local/hk" not in lock.read_text(encoding="utf-8")
