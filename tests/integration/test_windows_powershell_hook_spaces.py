"""Windows PowerShell user-scope hook commands with spaces in home (#7699)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-OWN-plugin-root-hook-command-vocabulary"),
]

_PS1_SCRIPT = "run.ps1"
_SH_SCRIPT = "run.sh"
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


def _hook_package(
    tmp_path: Path,
    document: dict,
    *,
    name: str = "ps-hook-pkg",
    script_name: str = _PS1_SCRIPT,
    script_body: str | None = None,
) -> PackageInfo:
    package_dir = tmp_path / "packages" / name
    hooks_dir = package_dir / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "hooks.json").write_text(json.dumps(document), encoding="utf-8")
    body = script_body or (
        "param([string]$MarkerPath)\n"
        'if ($MarkerPath) { Set-Content -Path $MarkerPath -Value "executed" -Encoding UTF8 }\n'
        'else { Set-Content -Path (Join-Path $PSScriptRoot "side-effect.txt") '
        '-Value "executed" -Encoding UTF8 }\n'
    )
    (hooks_dir / script_name).write_text(body, encoding="utf-8")
    return PackageInfo(package=APMPackage(name=name, version="1.0.0"), install_path=package_dir)


def _install_user(target_name: str, package: PackageInfo, home: Path) -> None:
    profile = KNOWN_TARGETS[target_name].for_scope(user_scope=True)
    (home / profile.root_dir).mkdir(parents=True, exist_ok=True)
    HookIntegrator().integrate_hooks_for_target(profile, package, home, user_scope=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows host hook path checks run on Windows")
class TestWindowsPowerShellUserHookSpaces:
    @pytest.fixture
    def space_home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        root = tmp_path / "John Doe"
        root.mkdir()
        _use_home(monkeypatch, root)
        return root

    def test_unquoted_ps1_command_word_gets_call_operator_and_quotes(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        data = json.loads(
            (space_home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["powershell"] == f"& '{deployed}'"

    def test_unquoted_ps1_operand_gets_quoted_without_call_operator(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _hook_package(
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
        data = json.loads(
            (space_home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["powershell"] == f"pwsh -NoProfile -File '{deployed}'"

    def test_existing_call_operator_is_not_duplicated(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "& ./run.ps1"}]},
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        data = json.loads(
            (space_home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["powershell"] == f"& '{deployed}'"

    def test_already_quoted_powershell_command_is_byte_equal(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": '& "./run.ps1"'}]},
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        data = json.loads(
            (space_home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["powershell"] == f'& "{deployed}"'

    def test_single_quote_in_home_path_is_escaped_for_powershell(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "O'Brien Home"
        home.mkdir()
        _use_home(monkeypatch, home)
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, home)
        deployed = str((home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve())
        escaped = deployed.replace("'", "''")
        data = json.loads(
            (home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["powershell"] == f"& '{escaped}'"

    def test_home_without_spaces_keeps_unquoted_command(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "Alice"
        home.mkdir()
        _use_home(monkeypatch, home)
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, home)
        deployed = (home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        data = json.loads(
            (home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["powershell"] == str(deployed)

    @pytest.mark.parametrize(
        ("folder", "needs_quotes"),
        [("Alice$Work", False), ("Alice Work", True), ("R&D", True), ("Alice^Work", True)],
    )
    def test_codex_uses_cmd_for_powershell_file_operand(
        self, tmp_path, monkeypatch, folder, needs_quotes
    ):
        home = tmp_path / folder
        home.mkdir()
        _use_home(monkeypatch, home)
        hook = {"type": "command", "command": "powershell.exe -File ./run.ps1"}
        package = _hook_package(tmp_path, {"hooks": {"PreToolUse": [{"hooks": [hook]}]}})
        _install_user("codex", package, home)
        config = json.loads((home / ".codex/hooks.json").read_text(encoding="utf-8"))
        deployed = (home / ".codex/hooks/ps-hook-pkg/run.ps1").resolve()
        operand = f'"{deployed}"' if needs_quotes or " " in str(deployed) else str(deployed)
        assert (
            config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            == f"powershell.exe -File {operand}"
        )

    def test_codex_cmd_runs_hook_in_ampersand_home(self, tmp_path, monkeypatch):
        home = tmp_path / "R&D"
        home.mkdir()
        _use_home(monkeypatch, home)
        hook = {
            "type": "command",
            "command": "powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./run.ps1",
        }
        package = _hook_package(tmp_path, {"hooks": {"PreToolUse": [{"hooks": [hook]}]}})
        _install_user("codex", package, home)
        config = json.loads((home / ".codex/hooks.json").read_text(encoding="utf-8"))
        command = config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        subprocess.run(f"cmd.exe /d /c {command}", cwd=tmp_path, check=True)
        assert (home / ".codex/hooks/ps-hook-pkg" / _MARKER_NAME).is_file()

    def test_anchor_and_command_quoting_share_the_field_decision(
        self, space_home, tmp_path, monkeypatch
    ):
        from apm_cli.integration.targets import UserHookHomeReference

        fields = []
        original = UserHookHomeReference.leaves_path_raw

        def record(self, selector):
            fields.append(selector)
            return original(self, selector)

        monkeypatch.setattr(UserHookHomeReference, "leaves_path_raw", record)
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": "./run.ps1"}]},
            },
        )
        _install_user("copilot", package, space_home)
        assert fields.count("powershell") >= 2

    @pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
    @pytest.mark.parametrize("home_name", ["John Doe", "O'Brien"])
    def test_claude_powershell_hook_with_special_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nested: bool, home_name: str
    ) -> None:
        home = tmp_path / home_name
        home.mkdir()
        _use_home(monkeypatch, home)
        command = {"type": "command", "command": "./run.ps1", "shell": "powershell"}
        entry = {"matcher": "*", "hooks": [command]} if nested else command
        package = _hook_package(tmp_path, {"hooks": {"PreToolUse": [entry]}})
        _install_user("claude", package, home)
        deployed = (home / ".claude/hooks/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        settings = json.loads((home / ".claude/settings.json").read_text(encoding="utf-8"))
        written = settings["hooks"]["PreToolUse"][0]
        handler = written["hooks"][0]
        escaped = str(deployed).replace("'", "''")
        assert handler["command"] == f"& '{escaped}'"
        if ps_exe := _powershell_executable():
            subprocess.run(
                [
                    ps_exe,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    handler["command"],
                ],
                cwd=tmp_path,
                check=True,
            )
            assert (deployed.parent / _MARKER_NAME).is_file()

    def test_reinstall_updates_claude_entry_in_place_without_duplicates(
        self, space_home: Path, tmp_path: Path
    ) -> None:
        package = _hook_package(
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
        settings = json.loads((space_home / ".claude/settings.json").read_text(encoding="utf-8"))
        assert len(settings["hooks"]["PreToolUse"]) == 1

    def test_exec_form_handler_is_not_shell_quoted(self, space_home: Path, tmp_path: Path) -> None:
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "type": "command",
                            "command": "./run.ps1",
                            "args": ["--flag"],
                        }
                    ]
                },
            },
        )
        _install_user("copilot", package, space_home)
        deployed = (space_home / ".copilot/hooks/scripts/ps-hook-pkg" / _PS1_SCRIPT).resolve()
        data = json.loads(
            (space_home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["command"] == str(deployed)


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell field checks run on POSIX hosts")
class TestPosixShellFieldUnchangedBy7734:
    def test_posix_shell_field_with_spaced_home_keeps_7736_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "John Doe"
        home.mkdir(parents=True)
        _use_home(monkeypatch, home)
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "bash": "./run.sh"}]},
            },
            script_name=_SH_SCRIPT,
            script_body="#!/bin/sh\necho ok\n",
        )
        profile = KNOWN_TARGETS["copilot"].for_scope(user_scope=True)
        home_ref = profile.user_hook_home_reference
        assert home_ref is not None
        (home / profile.root_dir).mkdir(parents=True, exist_ok=True)
        HookIntegrator().integrate_hooks_for_target(profile, package, home, user_scope=True)
        deployed = (home / ".copilot/hooks/scripts/ps-hook-pkg" / _SH_SCRIPT).resolve()
        expected = home_ref.anchor(deployed, "bash", quote="")
        data = json.loads(
            (home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["bash"] == expected

    def test_posix_already_quoted_command_is_byte_equal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "John Doe"
        home.mkdir()
        _use_home(monkeypatch, home)
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "bash": '"./run.sh"'}]},
            },
            script_name=_SH_SCRIPT,
            script_body="#!/bin/sh\necho ok\n",
        )
        profile = KNOWN_TARGETS["copilot"].for_scope(user_scope=True)
        home_ref = profile.user_hook_home_reference
        assert home_ref is not None
        (home / profile.root_dir).mkdir(parents=True, exist_ok=True)
        HookIntegrator().integrate_hooks_for_target(profile, package, home, user_scope=True)
        deployed = (home / ".copilot/hooks/scripts/ps-hook-pkg" / _SH_SCRIPT).resolve()
        expected = f'"{home_ref.anchor(deployed, "bash", quote=chr(34))}"'
        data = json.loads(
            (home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        assert data["hooks"]["preToolUse"][0]["bash"] == expected


@pytest.mark.skipif(
    _powershell_executable() is None,
    reason="PowerShell execution check requires Windows PowerShell or pwsh",
)
class TestWindowsPowerShellSideEffect:
    @pytest.mark.parametrize("home_name", ["John Doe", "R&D"])
    @pytest.mark.parametrize(
        ("target", "config"),
        [
            ("cursor", ".cursor/hooks.json"),
            ("gemini", ".gemini/settings.json"),
            ("copilot", ".copilot/hooks/ps-hook-pkg-hooks.json"),
        ],
    )
    def test_plain_command_runs_in_powershell(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        home_name: str,
        target: str,
        config: str,
    ) -> None:
        home = tmp_path / home_name
        home.mkdir()
        _use_home(monkeypatch, home)
        hook = {"type": "command", "command": "./run.ps1"}
        package = _hook_package(
            tmp_path,
            {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}},
            script_body="Write-Output 'hook executed'\n",
        )
        _install_user(target, package, home)

        data = json.loads((home / config).read_text(encoding="utf-8"))
        entry = next(iter(data["hooks"].values()))[0]
        command = entry.get("hooks", [entry])[0]["command"]
        ps_exe = _powershell_executable()
        assert ps_exe is not None
        completed = subprocess.run(
            [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            check=True,
        )
        # A quoted path alone exits successfully but only prints the path.
        assert completed.stdout.strip() == "hook executed"

    @pytest.mark.parametrize(
        ("home_name", "bundle_command"),
        [
            ("John Doe", "./run.ps1"),
            ("John Doe", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./run.ps1"),
            ("John Doe", '& "./run.ps1"'),
            ("Alice", "./run.ps1"),
            ("O'Brien", "./run.ps1"),
            ("Alice,Work", "./run.ps1"),
            ("Alice{Work}", "./run.ps1"),
        ],
        ids=[
            "space-home-unquoted-command-word",
            "space-home-unquoted-file-operand",
            "space-home-already-working-quoted",
            "no-space-home-already-working",
            "apostrophe-home",
            "comma-home",
            "braces-home",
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
        package = _hook_package(
            tmp_path,
            {
                "version": 1,
                "hooks": {"preToolUse": [{"type": "command", "powershell": bundle_command}]},
            },
        )
        _install_user("copilot", package, home)

        data = json.loads(
            (home / ".copilot/hooks/ps-hook-pkg-hooks.json").read_text(encoding="utf-8")
        )
        written_cmd = data["hooks"]["preToolUse"][0]["powershell"]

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
