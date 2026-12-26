"""An install refused over one edited hook file writes nothing at all (#7743, #7793).

Kiro gets one hook file per event. When the user edited one of them and the package
changed it too, install refuses before the first write. Copilot gets one file per
hook source, and its refusal holds back the package's other files as well.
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
        self.copilot_hook = self.root / ".copilot" / "hooks" / "spaced-start.json"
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

    def render_skill(self, text: str) -> None:
        skill = self.package / ".apm" / "skills" / "greet" / "SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(f"---\nname: greet\ndescription: d\n---\n{text}\n", encoding="utf-8")

    def every_file(self) -> dict[str, bytes]:
        roots = {self.root, self.lock_dir, self.cwd}
        return {str(p): p.read_bytes() for r in roots for p in r.rglob("*") if p.is_file()}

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


@pytest.mark.parametrize("skill", [False, True], ids=["hook", "hook-and-skill"])
def test_an_edited_copilot_hook_file_refuses_before_any_write(
    tmp_path: Path, apm_binary_path: Path, skill: bool
) -> None:
    """Red on main e843f17f: the refused run rewrites apm.lock.yaml, and the changed
    skill with its receipt (#7793)."""
    world = _World(tmp_path, apm_binary_path, "user", "copilot")
    world.render_skill("v1")
    first = world.run("install")
    assert first.returncode == 0, _output(first)
    hook = world.copilot_hook
    world.render(f"{_SCRIPT} v2", f"{_SCRIPT} v2")
    if skill:
        world.render_skill("v2")
    _edit(hook)
    before = world.every_file()

    refused = world.run("install")

    assert refused.returncode == 1, _output(refused)
    assert (
        "Kept .copilot/hooks/spaced-start.json: it was modified since APM deployed it. "
        "Move it aside, then run 'apm install -g' to restore it"
    ) in _output(refused)
    assert world.every_file() == before, "a refused install wrote a file"

    hook.rename(tmp_path / "aside.json")
    restored = world.run("install")
    assert restored.returncode == 0, _output(restored)
    assert "start.sh v2" in hook.read_text(encoding="utf-8")
    deployed = [p for p in world.root.rglob("SKILL.md") if world.package not in p.parents]
    assert deployed
    assert all(("v2" if skill else "v1") in p.read_text(encoding="utf-8") for p in deployed)


def test_a_copilot_hook_change_without_an_edit_still_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "user", "copilot")
    world.render_skill("v1")
    assert world.run("install").returncode == 0
    world.render(f"{_SCRIPT} v2", f"{_SCRIPT} v2")
    world.render_skill("v2")

    result = world.run("install")

    assert result.returncode == 0, _output(result)
    hook = world.copilot_hook
    assert "start.sh v2" in hook.read_text(encoding="utf-8")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_at_the_copilot_hook_path_is_refused_by_name(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, "user", "copilot")
    assert world.run("install").returncode == 0
    world.render(f"{_SCRIPT} v2", f"{_SCRIPT} v2")
    world.copilot_hook.unlink()
    os.mkfifo(world.copilot_hook)

    refused = world.run("install")

    assert refused.returncode == 1, _output(refused)
    assert "is not a regular file" in _output(refused)


@pytest.mark.parametrize("target", ["copilot", "kiro"])
@pytest.mark.parametrize(
    ("command", "warning"),
    [
        ("./scripts/gone.sh", "Hook script not found for package"),
        ("${PLUGIN_ROOT}/scripts/gone.sh", "Hook script not found for package"),
        ("echo ${PLUGIN_ROOT}", "Plugin-root reference has no path in package"),
    ],
    ids=["missing-relative", "missing-plugin-root", "no-path"],
)
def test_a_hook_command_warning_is_printed_once(
    tmp_path: Path, apm_binary_path: Path, target: str, command: str, warning: str
) -> None:
    """Planning renders the hook file too; only the writer warns (#7922 review)."""
    world = _World(tmp_path, apm_binary_path, "user", target)
    world.render(command, _SCRIPT)

    result = world.run("install")

    assert result.returncode == 0, _output(result)
    assert _output(result).count(warning) == 1, _output(result)


@pytest.mark.parametrize("script_present", [False, True], ids=["missing", "present"])
def test_claude_relative_hook_script_warning(
    tmp_path: Path, apm_binary_path: Path, script_present: bool
) -> None:
    """A missing relative hook script produces one counted warning (#7836)."""
    world = _World(tmp_path, apm_binary_path, "project", "claude")
    world.render("bash ./scripts/check.sh", _SCRIPT)

    if script_present:
        script = world.package / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\necho hi\n", encoding="ascii")
        script.chmod(0o755)

    result = world.run("install")
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert output.isascii(), output

    warnings = [line for line in output.splitlines() if "Hook script not found" in line]

    if script_present:
        assert not warnings, output
        return

    assert len(warnings) == 1, output
    assert "[!]" in warnings[0], output
    assert "spaced" in warnings[0], output
    assert "SessionStart" in warnings[0], output
    assert "scripts/check.sh" in warnings[0], output
    summary = [line for line in output.splitlines() if "Installed 1 APM dependency" in line]
    assert len(summary) == 1, output
    assert "1 warning(s)" in summary[0], output
