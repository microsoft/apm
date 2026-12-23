"""Windows PowerShell user-scope hook commands with spaces in home (#7699)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.integration import targets as targets_mod
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo

pytestmark = pytest.mark.component

_PS1_SCRIPT = "run.ps1"
_MARKER_NAME = "side-effect.txt"


def _powershell_executable() -> str | None:
    if sys.platform != "win32":
        return None
    return shutil.which("pwsh") or shutil.which("powershell")


def _use_home(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("COPILOT_HOME", raising=False)


def _ps1_package(
    tmp_path: Path,
    document: dict,
    *,
    name: str = "ps-hook-pkg",
    script_body: str | None = None,
) -> PackageInfo:
    package_dir = tmp_path / "packages" / name
    hooks_dir = package_dir / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "hooks.json").write_text(json.dumps(document), encoding="utf-8")
    body = script_body or (
        "param([string]$MarkerPath)\n"
        'if ($MarkerPath) { Set-Content -Path $MarkerPath -Value "executed" -Encoding UTF8 }\n'
        'else { Set-Content -Path (Join-Path $PSScriptRoot "side-effect.txt") -Value "executed" -Encoding UTF8 }\n'
    )
    (hooks_dir / _PS1_SCRIPT).write_text(body, encoding="utf-8")
    return PackageInfo(package=APMPackage(name=name, version="1.0.0"), install_path=package_dir)


def _install_user(target_name: str, package: PackageInfo, home: Path) -> None:
    profile = KNOWN_TARGETS[target_name].for_scope(user_scope=True)
    (home / profile.root_dir).mkdir(parents=True, exist_ok=True)
    HookIntegrator().integrate_hooks_for_target(profile, package, home, user_scope=True)


def _commands(home: Path, target_name: str) -> list[str]:
    root = home / KNOWN_TARGETS[target_name].for_scope(user_scope=True).root_dir
    found: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str) and _PS1_SCRIPT in value:
            found.append(value)

    for path in sorted(root.rglob("*.json")):
        if path.name != "apm-hooks.json":
            walk(json.loads(path.read_text(encoding="utf-8")))
    return found


class TestWindowsPowerShellUserHookSpaces:
    @pytest.fixture
    def space_home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        root = tmp_path / "John Doe"
        root.mkdir()
        _use_home(monkeypatch, root)
        monkeypatch.setattr(targets_mod, "_posix_shell_host", lambda: False)
        return root

    def test_unquoted_ps1_command_word_gets_call_operator_and_quotes(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        assert _commands(space_home, "copilot") == [f"& '{deployed}'"]

    def test_unquoted_ps1_operand_gets_quoted_without_call_operator(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "type": "command",
                            "powershell": "pwsh -NoProfile -File ${CLAUDE_PLUGIN_ROOT}/hooks/run.ps1",
                        }
                    ]
                },
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg/hooks" / _PS1_SCRIPT).resolve()
        assert _commands(space_home, "copilot") == [f"pwsh -NoProfile -File '{deployed}'"]

    def test_existing_call_operator_is_not_duplicated(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "& ./run.ps1"}]},
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        assert _commands(space_home, "copilot") == [f"& '{deployed}'"]

    def test_already_quoted_command_keeps_existing_quotes(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": '& "./run.ps1"'}]},
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        assert _commands(space_home, "copilot") == [f'& "{deployed}"']

    def test_single_quote_in_home_path_is_escaped_for_powershell(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "O'Brien Home"
        home.mkdir()
        _use_home(monkeypatch, home)
        monkeypatch.setattr(targets_mod, "_posix_shell_host", lambda: False)
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, home)
        deployed = str((home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve())
        escaped = deployed.replace("'", "''")
        assert _commands(home, "copilot") == [f"& '{escaped}'"]

    def test_home_without_spaces_keeps_unquoted_command(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "Alice"
        home.mkdir()
        _use_home(monkeypatch, home)
        monkeypatch.setattr(targets_mod, "_posix_shell_host", lambda: False)
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, home)
        deployed = (home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        assert _commands(home, "copilot") == [str(deployed)]

    def test_claude_powershell_hook_with_space_home(self, space_home: Path, tmp_path: Path) -> None:
        package = _ps1_package(
            tmp_path,
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {"type": "command", "command": "./run.ps1", "shell": "powershell"}
                            ],
                        }
                    ]
                }
            },
        )
        _install_user("claude", package, space_home)
        deployed = (space_home / ".claude/hooks/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        assert _commands(space_home, "claude") == [f"& '{deployed}'"]

    def test_reinstall_updates_claude_entry_in_place_without_duplicates(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _ps1_package(
            tmp_path,
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {"type": "command", "command": "./run.ps1", "shell": "powershell"}
                            ],
                        }
                    ]
                }
            },
        )
        _install_user("claude", package, space_home)
        _install_user("claude", package, space_home)
        commands = _commands(space_home, "claude")
        assert len(commands) == 1


@pytest.mark.skipif(
    _powershell_executable() is None,
    reason="PowerShell execution check requires Windows PowerShell or pwsh",
)
class TestWindowsPowerShellSideEffect:
    @pytest.mark.parametrize(
        ("home_name", "bundle_command"),
        [
            ("John Doe", "./run.ps1"),
            ("John Doe", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./run.ps1"),
            ("John Doe", '& "./run.ps1"'),
            ("Alice", "./run.ps1"),
        ],
        ids=[
            "space-home-unquoted-command-word",
            "space-home-unquoted-file-operand",
            "space-home-already-working-quoted",
            "no-space-home-already-working",
        ],
    )
    def test_written_hook_command_runs_and_writes_side_effect(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        home_name: str,
        bundle_command: str,
    ) -> None:
        home = tmp_path / home_name
        home.mkdir()
        _use_home(monkeypatch, home)
        package = _ps1_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": bundle_command}]},
            },
        )
        _install_user("copilot", package, home)

        commands = _commands(home, "copilot")
        assert len(commands) == 1
        written_cmd = commands[0]

        ps_exe = _powershell_executable()
        assert ps_exe is not None
        marker = home / ".copilot/hooks/scripts/ps-hook-pkg" / _MARKER_NAME
        assert not marker.exists()

        completed = subprocess.run(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", written_cmd],
            capture_output=True,
            text=True,
            cwd=str(tmp_path),
            check=False,
        )
        assert completed.returncode == 0, f"stderr={completed.stderr!r} stdout={completed.stdout!r}"
        assert marker.is_file(), f"Hook command did not execute script: {written_cmd}"
        assert "executed" in marker.read_text(encoding="utf-8")
