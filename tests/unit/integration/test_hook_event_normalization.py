"""Regression coverage for native hook event normalization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apm_cli.integration.hook_integrator import (
    HookIntegrator,
)
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo

pytestmark = pytest.mark.component


def _entry(command: str) -> dict[str, Any]:
    return {"hooks": [{"type": "command", "command": command}]}


def _package(
    tmp_path: Path,
    hooks: dict[str, list[dict[str, Any]]],
    *,
    name: str = "native-event-kit",
) -> PackageInfo:
    package_root = tmp_path / "packages" / name
    hooks_dir = package_root / ".apm" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "events.json").write_text(
        json.dumps({"hooks": hooks}, indent=2),
        encoding="utf-8",
    )
    return PackageInfo(
        package=APMPackage(name=name, version="1.0.0"),
        install_path=package_root,
    )


def _commands(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["hooks"][0]["command"] for entry in entries]


def _flat_commands(entries: list[dict[str, Any]]) -> list[str]:
    """Copilot hook entries are flat handlers, never nested groups (#6061)."""
    assert all("hooks" not in entry for entry in entries), entries
    return [entry["command"] for entry in entries]


def test_copilot_alias_collisions_merge_in_source_order(tmp_path: Path) -> None:
    project = tmp_path / "project"
    package = _package(
        tmp_path,
        {
            "SessionStart": [_entry("echo start-pascal")],
            "sessionStart": [_entry("echo start-camel")],
            "Stop": [_entry("echo stop")],
            "AgentStop": [_entry("echo agent-pascal")],
            "agentStop": [_entry("echo agent-camel")],
        },
    )

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["copilot"],
        package,
        project,
    )

    target = project / ".github" / "hooks" / "native-event-kit-events.json"
    hooks = json.loads(target.read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["sessionStart", "agentStop"]
    assert _flat_commands(hooks["sessionStart"]) == [
        "echo start-pascal",
        "echo start-camel",
    ]
    assert _flat_commands(hooks["agentStop"]) == [
        "echo stop",
        "echo agent-pascal",
        "echo agent-camel",
    ]


def test_claude_alias_collisions_merge_in_source_order(tmp_path: Path) -> None:
    project = tmp_path / "project"
    package = _package(
        tmp_path,
        {
            "sessionStart": [_entry("echo start-camel")],
            "SessionStart": [_entry("echo start-pascal")],
            "agentStop": [_entry("echo agent-camel")],
            "AgentStop": [_entry("echo agent-pascal")],
            "Stop": [_entry("echo stop")],
        },
    )

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["claude"],
        package,
        project,
    )

    hooks = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["SessionStart", "Stop"]
    assert _commands(hooks["SessionStart"]) == [
        "echo start-camel",
        "echo start-pascal",
    ]
    assert _commands(hooks["Stop"]) == [
        "echo agent-camel",
        "echo agent-pascal",
        "echo stop",
    ]


def test_unknown_copilot_event_is_skipped_with_one_notice(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Supersedes R77's passthrough (QL rule (e)): an event without a documented Copilot
    equivalent is not written, and one [!] names the hook and the event. Records:
    #6644 scope (7749419823) "any source event without a documented equivalent in a
    harness is not written", and #6694 (7750015735) empty KNOWN_UNDOCUMENTED."""
    project = tmp_path / "project"
    package = _package(
        tmp_path,
        {"UnsupportedEvent": [_entry("echo unsupported")]},
    )

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["copilot"],
        package,
        project,
    )

    out = " ".join(capsys.readouterr().out.split())
    notice = "event 'UnsupportedEvent' is not a GitHub Copilot hook event"
    assert out.count(notice) == 1, out
    assert "may not be recognized" not in out, out
    written = sorted((project / ".github" / "hooks").glob("*.json"))
    assert not written or all(
        "UnsupportedEvent" not in json.loads(path.read_text(encoding="utf-8")).get("hooks", {})
        for path in written
    ), written


def test_unknown_event_is_not_written_for_claude(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#5584: Claude Code documents its events; an unknown one is skipped with a warning."""
    project = tmp_path / "project"
    package = _package(
        tmp_path,
        {"UnsupportedEvent": [_entry("echo unsupported")], "Stop": [_entry("echo stop")]},
    )

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["claude"],
        package,
        project,
    )

    warning = capsys.readouterr().out
    assert warning.count("Hook entry not supported by Claude Code") == 1, warning
    assert "'native-event-kit'" in warning and "event 'UnsupportedEvent'" in warning
    hooks = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["Stop"]


def test_reinstall_repairs_owned_stop_without_touching_user_hook(tmp_path: Path) -> None:
    project = tmp_path / "project"
    package = _package(
        tmp_path,
        {
            "SessionStart": [_entry("echo start")],
            "Stop": [_entry("echo managed-stop")],
        },
    )
    integrator = HookIntegrator()
    target = project / ".github" / "hooks" / "native-event-kit-events.json"
    user_target = project / ".github" / "hooks" / "user-hooks.json"
    user_payload = {
        "version": 1,
        "hooks": {"stop": [{"type": "command", "command": "echo user-stop"}]},
    }

    integrator.integrate_hooks_for_target(KNOWN_TARGETS["copilot"], package, project)
    stale = json.loads(target.read_text(encoding="utf-8"))
    stale["hooks"]["stop"] = stale["hooks"].pop("agentStop")
    target.write_text(json.dumps(stale, indent=2) + "\n", encoding="utf-8")
    user_target.write_text(json.dumps(user_payload, indent=2) + "\n", encoding="utf-8")

    integrator.integrate_hooks_for_target(
        KNOWN_TARGETS["copilot"],
        package,
        project,
        managed_files={".github/hooks/native-event-kit-events.json"},
    )

    repaired = json.loads(target.read_text(encoding="utf-8"))
    assert set(repaired["hooks"]) == {"sessionStart", "agentStop"}
    assert "stop" not in repaired["hooks"]
    assert json.loads(user_target.read_text(encoding="utf-8")) == user_payload
