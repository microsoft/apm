"""An install refused over one edited Kiro hook file writes nothing at all (#7743).

Kiro gets one hook file per event. When the user edited one of them and the package
changed it too, install refuses before the first write.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state", "P-INV-I7"),
]

_START = "spaced-start-sessionstart-1.json"
_TOOL = "spaced-start-pretooluse-1.json"
_SCRIPT = "./scripts/start.sh"


class _World:
    def __init__(self, tmp_path: Path, apm: Path, scope: str, target: str) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.runner = ApmLifecycleRunner((str(apm),), timeout_seconds=120)
        self.user = scope == "user"
        self.package = LocalPackageFactory(isolated.package_root).create("spaced").root
        script = self.package / "scripts" / "start.sh"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        script.chmod(0o755)
        self.render(_SCRIPT, _SCRIPT)
        self.cwd = isolated.work_root / "project"
        self.cwd.mkdir()
        self.root = Path(self.env["HOME"]) if self.user else self.cwd
        self.lock_dir = Path(self.env["APM_HOME"]) if self.user else self.cwd
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        (self.lock_dir / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n"
            f"dependencies:\n  apm:\n    - path: {self.package}\n",
            encoding="utf-8",
        )

    def render(self, start: str, tool: str) -> None:
        hooks = self.package / ".apm" / "hooks" / "start.json"
        hooks.parent.mkdir(parents=True, exist_ok=True)
        hooks.write_text(
            json.dumps(
                {
                    "hooks": {
                        event: [{"hooks": [{"type": "command", "command": command}]}]
                        for event, command in (("SessionStart", start), ("PreToolUse", tool))
                    }
                }
            ),
            encoding="utf-8",
        )

    def run(self, *args: str) -> CommandResult:
        if self.user and args[0] == "install":
            args = (*args, "-g")
        return self.runner.run(args, scenario_id="refused-hook", cwd=self.cwd, env=self.env)

    def state(self) -> dict[str, bytes]:
        files = [self.lock_dir / "apm.lock.yaml"]
        for folder in (".kiro", ".copilot", ".github", ".agents"):
            files += [p for p in (self.root / folder).rglob("*") if p.is_file()]
        return {str(path): path.read_bytes() for path in files}


def _edit(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "start.sh" in text, text
    path.write_text(text.replace("start.sh", "start.sh --verbose", 1), encoding="utf-8")


def _output(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize("scope", ["user", "project"])
def test_an_edited_kiro_event_file_refuses_before_any_write(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Red on main 007144dd: the refused run rewrites the other event's
    file and apm.lock.yaml."""
    world = _World(tmp_path, apm_binary_path, scope, "kiro")
    first = world.run("install")
    assert first.returncode == 0, _output(first)
    hooks = world.root / ".kiro" / "hooks"
    world.render(f"{_SCRIPT} v2", f"{_SCRIPT} v2")
    _edit(hooks / _START)
    before = world.state()

    refused = world.run("install")

    assert refused.returncode == 1, _output(refused)
    install = "apm install -g" if scope == "user" else "apm install"
    assert (
        f"Kept .kiro/hooks/{_START}: it was modified since APM deployed it. "
        f"Move it aside, then run '{install}' to restore it"
    ) in _output(refused)
    assert world.state() == before, "a refused install wrote a file"

    (hooks / _START).rename(tmp_path / "aside.json")
    restored = world.run("install")
    assert restored.returncode == 0, _output(restored)
    for name in (_START, _TOOL):
        assert "start.sh v2" in (hooks / name).read_text(encoding="utf-8")
    world.cwd = world.lock_dir  # audit reads the apm.yml of the directory it runs in
    audited = world.run("audit", "--ci")
    assert audited.returncode == 0, _output(audited)


@pytest.mark.parametrize("scope", ["user", "project"])
def test_a_change_to_an_unedited_event_still_installs(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    world = _World(tmp_path, apm_binary_path, scope, "kiro")
    assert world.run("install").returncode == 0
    hooks = world.root / ".kiro" / "hooks"
    world.render(_SCRIPT, f"{_SCRIPT} v2")
    _edit(hooks / _START)
    edited = (hooks / _START).read_bytes()

    result = world.run("install")

    assert result.returncode == 0, _output(result)
    assert (hooks / _START).read_bytes() == edited
    assert "start.sh v2" in (hooks / _TOOL).read_text(encoding="utf-8")


def test_an_edited_copilot_hook_file_still_refuses_and_writes_no_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "user", "copilot")
    assert world.run("install").returncode == 0
    world.render(f"{_SCRIPT} v2", f"{_SCRIPT} v2")
    _edit(world.root / ".copilot" / "hooks" / "spaced-start.json")
    before = world.state()

    refused = world.run("install")

    assert refused.returncode == 1, _output(refused)
    lock = str(world.lock_dir / "apm.lock.yaml")
    after = world.state()
    assert {p: b for p, b in after.items() if p != lock} == {
        p: b for p, b in before.items() if p != lock
    }
