"""A packed bundle never reports as skipped a hook script it then deploys (#7308).

A claude-plugin bundle whose hook runs ``${CLAUDE_PLUGIN_ROOT}/scripts/start.sh``:
install deploys that script with the hooks, so no "Skipped packed bundle path" line
may name it. A bundle file nothing deploys is still named, once. The dry run reports
the same lines.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7", "P-INV-I9"),
]

_NAME = "nb-hooked"
_SKIP = re.compile(r"Skipped packed bundle path '([^']+)'")
# Each target's existing root, by scope.
_ROOT = {
    ("claude", "project"): ".claude",
    ("copilot", "project"): ".github",
    ("codex", "project"): ".codex",
    ("claude", "user"): ".claude",
    ("copilot", "user"): ".copilot",
    ("codex", "user"): ".codex",
}


def _bundle(world: ReplayWorld, tmp_path: Path) -> Path:
    """A claude-plugin bundle with every hook-reference shape the hook integrator reads:
    nested and flat commands, plugin-root and relative paths, one script run by two
    hooks, a script that is missing, and a script no hook runs (``unused.sh``)."""
    source = world.sources / _NAME
    write(source / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: marker\n---\nHi.\n")
    nested = (
        '{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}, '
        '{"type": "command", "command": "sh ./scripts/rel.sh"}, '
        '{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/missing.sh"}'
    )
    write(
        source / ".apm/hooks/start.json",
        '{"hooks": {"SessionStart": [{"hooks": [' + nested + "]}], "
        '"Stop": [{"hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}]}]}}',
    )
    write(
        source / ".apm/hooks/flat.json",
        '{"version": 1, "hooks": {"sessionEnd": [{"type": "command", "bash": "./scripts/flat.sh"}]}}',
    )
    for name in ("start.sh", "rel.sh", "flat.sh", "unused.sh"):
        write(source / "scripts" / name, f"#!/bin/sh\necho {name}\n").chmod(0o755)
    write(
        source / "apm.yml",
        f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    world.apm("pack", "--format", "claude-plugin", "-o", str(tmp_path / "dist"), cwd=source)
    (bundle,) = sorted((tmp_path / "dist").iterdir())
    return bundle


def _consumer(
    world: ReplayWorld, tmp_path: Path, target: str, scope: str, root_dir: str, extra: str = ""
):
    """The consumer manifest, its target root and policy ON; returns (base, argv, cwd)."""
    home = Path(world.env["HOME"])
    base = home if scope == "user" else world.project
    manifest = base / (".apm/apm.yml" if scope == "user" else "apm.yml")
    write(manifest, f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n{extra}")
    (base / root_dir).mkdir(parents=True, exist_ok=True)
    policy = write(tmp_path / "org-policy.yml", "name: org\nversion: '1.0'\nenforcement: block\n")
    world.apm("config", "set", "policy-source", str(policy))
    argv = ["install", *(["-g"] if scope == "user" else ["--policy", str(policy)])]
    return base, argv, home if scope == "user" else world.project


def _deployed_scripts(root: Path) -> set[str]:
    """Bundle-relative paths of the scripts the hook integrator copied (``<base>/<pkg>/<rel>``)."""
    marker = f"/{_NAME}/"
    return {
        path.split(marker, 1)[1]
        for path in _files(root)
        if marker in path and not path.endswith(".json")
    }


def _files(root: Path) -> list[str]:
    return sorted(p.as_posix() for p in root.rglob("*") if p.is_file()) if root.is_dir() else []


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_a_hook_script_the_install_deploys_is_never_reported_skipped(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    root_dir = _ROOT[(target, scope)]
    base, argv, cwd = _consumer(world, tmp_path, target, scope, root_dir)

    preview = world.apm(*argv, "--dry-run", str(bundle), cwd=cwd)
    installed = world.apm(*argv, str(bundle), cwd=cwd)

    said = installed.stdout + installed.stderr
    assert "enforcement=block" in said, said  # policy ON, applied
    skipped = _SKIP.findall(said)
    deployed = _files(base / root_dir)
    # The hook script is deployed with the hooks, and never named as skipped.
    assert any(path.endswith("/scripts/start.sh") for path in deployed), (deployed, said)
    assert "scripts/start.sh" not in skipped, said
    # A file nothing deploys is still named, exactly once.
    assert skipped.count("scripts/unused.sh") == 1, said
    # I9: no path is both named as skipped and deployed; each is named once.
    for rel in skipped:
        assert not any(path.endswith("/" + rel) for path in deployed), (rel, deployed)
    assert len(skipped) == len(set(skipped)), said
    # The dry run reports the same lines.
    assert _SKIP.findall(preview.stdout + preview.stderr) == skipped, (preview.stdout, said)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_hook_script_of_hooks_not_permitted_is_reported_skipped(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """The other branch: with the executables gate on and the bundle not approved, the
    hooks wait, so their script is not deployed and is named, once."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    root_dir = _ROOT[("claude", scope)]
    base, argv, cwd = _consumer(world, tmp_path, "claude", scope, root_dir, "executables: {}\n")

    installed = world.apm(*argv, str(bundle), cwd=cwd)

    said = installed.stdout + installed.stderr
    assert not any(path.endswith("/scripts/start.sh") for path in _files(base / root_dir)), said
    assert _SKIP.findall(said).count("scripts/start.sh") == 1, said


def _hook_targets() -> list[str]:
    from apm_cli.integration.targets import KNOWN_TARGETS

    return sorted(name for name, profile in KNOWN_TARGETS.items() if profile.supports("hooks"))


@pytest.mark.parametrize("target", _hook_targets())
def test_the_skip_report_decision_matches_the_scripts_the_hook_step_deploys(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Pin: the report's decision (packed_hook_scripts) equals what the hook integrator
    actually copies for the same bundle, for every hook-capable target."""
    from apm_cli.install.primitive_classification import packed_hook_scripts
    from apm_cli.integration.targets import KNOWN_TARGETS

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    root_dir = KNOWN_TARGETS[target].root_dir
    base, argv, cwd = _consumer(world, tmp_path, target, "project", root_dir)

    installed = world.apm(*argv, str(bundle), cwd=cwd)

    said = installed.stdout + installed.stderr
    copied = _deployed_scripts(base / root_dir)
    assert copied == set(packed_hook_scripts(bundle)), (copied, said)
    assert not copied & set(_SKIP.findall(said)), said
