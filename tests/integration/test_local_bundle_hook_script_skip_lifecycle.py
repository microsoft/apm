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
    source = world.sources / _NAME
    write(source / ".apm/skills/s/SKILL.md", "---\nname: s\ndescription: marker\n---\nHi.\n")
    write(
        source / ".apm/hooks/start.json",
        '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", '
        '"command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}]}]}}',
    )
    write(source / "scripts/start.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    write(
        source / "apm.yml",
        f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    world.apm("pack", "--format", "claude-plugin", "-o", str(tmp_path / "dist"), cwd=source)
    (bundle,) = sorted((tmp_path / "dist").iterdir())
    return bundle


def _files(root: Path) -> list[str]:
    return sorted(p.as_posix() for p in root.rglob("*") if p.is_file()) if root.is_dir() else []


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_a_hook_script_the_install_deploys_is_never_reported_skipped(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    home = Path(world.env["HOME"])
    base = home if scope == "user" else world.project
    manifest = base / (".apm/apm.yml" if scope == "user" else "apm.yml")
    write(manifest, f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n")
    (base / _ROOT[(target, scope)]).mkdir(parents=True, exist_ok=True)
    policy = write(tmp_path / "org-policy.yml", "name: org\nversion: '1.0'\nenforcement: block\n")
    world.apm("config", "set", "policy-source", str(policy))
    argv = ["install", *(["-g"] if scope == "user" else ["--policy", str(policy)])]
    cwd = home if scope == "user" else world.project

    preview = world.apm(*argv, "--dry-run", str(bundle), cwd=cwd)
    installed = world.apm(*argv, str(bundle), cwd=cwd)

    said = installed.stdout + installed.stderr
    skipped = _SKIP.findall(said)
    deployed = _files(base / _ROOT[(target, scope)])
    # The hook script is deployed with the hooks, and never named as skipped.
    assert any(path.endswith("/scripts/start.sh") for path in deployed), (deployed, said)
    assert "scripts/start.sh" not in skipped, said
    # A path that is named was not deployed, and is named once.
    for rel in skipped:
        assert not any(path.endswith("/" + rel) for path in deployed), (rel, deployed)
    assert len(skipped) == len(set(skipped)), said
    # The dry run reports the same lines.
    assert _SKIP.findall(preview.stdout + preview.stderr) == skipped, (preview.stdout, said)
