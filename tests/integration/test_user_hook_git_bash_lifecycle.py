"""On Windows, a user-scope Claude hook runs its script in Git Bash (#7689).

Claude Code runs a hook command in Git Bash on Windows, where an unquoted backslash is an
escape: ``C:\\Users\\me\\...\\start.sh`` reads ``C:Usersme...start.sh`` and exits 127.
``apm install -g`` writes the path as one Git Bash word, ``C:/Users/John\\ Doe/...``.
Owner: ``UserHookHomeReference.anchor`` in src/apm_cli/integration/targets.py.

Each cell installs a bundle on the installed CLI, reads the command back from
``~/.claude/settings.json`` and runs it: in Git Bash on Windows, in ``bash`` elsewhere,
where the #7711 spelling is the control.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.workflow_contracts import run_bash

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-OWN-user-root-scoped-instruction-eligibility", "P-INV-I2"),
]

_NAME = "gitbash"
_REFERENCE = "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"
# The author's spelling of the script: bare, an argument of a shell, or already quoted.
_AUTHORED = {
    "Setup": _REFERENCE,
    "SessionStart": f"bash {_REFERENCE}",
    "Stop": f'"{_REFERENCE}"',
}


def _bundle(world: ReplayWorld, tmp_path: Path) -> Path:
    source = world.sources / _NAME
    hooks = {
        event: [{"hooks": [{"type": "command", "command": command}]}]
        for event, command in _AUTHORED.items()
    }
    write(source / ".apm/hooks/start.json", json.dumps({"hooks": hooks}))
    write(source / "scripts/start.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    write(
        source / "apm.yml",
        f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    dist = tmp_path / "dist"
    world.apm("pack", "--format", "claude-plugin", "-o", str(dist), cwd=source)
    (bundle,) = sorted(dist.iterdir())
    return bundle


def _commands(settings: Path) -> dict[str, str]:
    """The one deployed command of each event."""
    events = json.loads(settings.read_text(encoding="utf-8")).get("hooks", {})
    return {
        event: handler["command"]
        for event, entries in events.items()
        for entry in entries
        for handler in entry["hooks"]
    }


@pytest.mark.parametrize("folder", ["me", "John Doe"], ids=["plain", "space"])
def test_a_user_hook_runs_its_script_in_git_bash(
    tmp_path: Path, apm_binary_path: Path, folder: str
) -> None:
    world = ReplayWorld.create(tmp_path / folder, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
    bundle = _bundle(world, tmp_path)
    settings = home / ".claude/settings.json"

    world.apm("install", "-g", str(bundle))

    commands = _commands(settings)
    assert commands.keys() == _AUTHORED.keys(), commands
    ran = {}
    for event, command in commands.items():
        # The space makes Python quote the whole argument, as Claude Code's launcher always
        # does; Git Bash misreads a quoted path passed without it.
        done = run_bash(f" {command}", env=world.env)
        ran[event] = (done.returncode, done.stdout, done.stderr)
    assert ran == dict.fromkeys(_AUTHORED, (0, "hi\n", "")), commands

    installed = settings.read_bytes()
    world.apm("install", "-g", str(bundle))
    assert settings.read_bytes() == installed

    world.apm("uninstall", "-g", _NAME)
    assert not settings.exists() or _commands(settings) == {}
    assert not list((home / ".claude").rglob("start.sh"))


def test_a_users_copy_of_a_hook_still_runs_after_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The script's name needs an escape (``a\\ b.sh``): uninstall reads it as the shell does
    and keeps the script that the user's own copy of the entry runs."""
    world = ReplayWorld.create(tmp_path / "John Doe", apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
    package = world.sources / "copied"
    hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/a\\ b.sh"}
    write(package / ".apm/hooks/h.json", json.dumps({"hooks": {"Stop": [{"hooks": [hook]}]}}))
    write(package / "scripts/a b.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    write(package / "apm.yml", "name: copied\nversion: 1.0.0\n")
    settings = home / ".claude/settings.json"
    world.apm("install", "-g", str(package))
    merged = json.loads(settings.read_text(encoding="utf-8"))
    merged["hooks"]["Stop"] *= 2
    settings.write_text(json.dumps(merged), encoding="utf-8")

    world.apm("uninstall", "-g", str(package))

    done = run_bash(f" {_commands(settings)['Stop']}", env=world.env)
    assert (done.returncode, done.stdout, done.stderr) == (0, "hi\n", "")
