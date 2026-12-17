"""Behavioral receipts for OpenAPM target requirements (req-tg-*).

Per-target parameters derive from KNOWN_TARGETS; no target name is
hard-coded except the spec's own explicit-only list and the Claude hook
contract of req-tg-010.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.core.target_detection import parse_target_field
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS, active_targets
from tests.unit.integration.test_hook_integrator_defect_regression import (
    _package_info,
    _session_start_hook,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("req-tg-001", "req-tg-004", "req-tg-010")]

_DETECTABLE = sorted(name for name, profile in KNOWN_TARGETS.items() if profile.detect_by_dir)
_EXPLICIT_ONLY = sorted(
    name for name, profile in KNOWN_TARGETS.items() if profile.capability.explicit_only
)


def _names(profiles) -> list[str]:
    return sorted(profile.name for profile in profiles)


# --- req-tg-001: detection only through the registered predicate ------------


@pytest.mark.req("req-tg-001")
@pytest.mark.parametrize("name", _DETECTABLE)
def test_target_is_detected_only_by_its_own_root(tmp_path: Path, name: str) -> None:
    """Creating one target's root activates that target and no other."""
    root_dir = KNOWN_TARGETS[name].root_dir
    (tmp_path / root_dir).mkdir(parents=True)
    expected = sorted(n for n in _DETECTABLE if KNOWN_TARGETS[n].root_dir == root_dir)

    assert _names(active_targets(tmp_path, create_config=False)) == expected


@pytest.mark.req("req-tg-001")
def test_explicit_only_targets_are_never_auto_detected_or_in_all(tmp_path: Path) -> None:
    """agent-skills, antigravity, hermes and grok-bot need an explicit selection."""
    spec_explicit_only = ["agent-skills", "antigravity", "grok-bot", "hermes"]
    assert set(spec_explicit_only) <= set(_EXPLICIT_ONLY)
    for name in _EXPLICIT_ONLY:
        (tmp_path / KNOWN_TARGETS[name].root_dir).mkdir(parents=True, exist_ok=True)

    detected = set(_names(active_targets(tmp_path, create_config=False)))
    expanded = set(_names(active_targets(tmp_path, "all", create_config=False)))
    assert detected.isdisjoint(_EXPLICIT_ONLY)
    assert expanded.isdisjoint(_EXPLICIT_ONLY)
    for name in spec_explicit_only:
        assert _names(active_targets(tmp_path, name, create_config=False)) == [name]


_USER_SCOPE_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "spec-conformance"
    / "targets"
    / "req-tg-001-user-scope.json"
)
_USER_SCOPE_CASES = json.loads(_USER_SCOPE_FIXTURE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.req("req-tg-001")
@pytest.mark.parametrize("case", _USER_SCOPE_CASES, ids=[c["id"] for c in _USER_SCOPE_CASES])
def test_agent_skills_is_detected_at_user_scope_only_by_its_skills_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: dict
) -> None:
    """Amendment 0.1.102: agent-skills is explicit-only at project scope only; at user
    scope an existing ~/.agents/skills/ selects it, a bare ~/.agents/ does not, and
    `all` never includes it."""
    from apm_cli.integration.targets import USER_ROOT_VARIABLES, active_targets_user_scope

    home = tmp_path / "home"
    for rel in case["home"]:
        path = home / rel.rstrip("/")
        if rel.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("---\nname: review\n---\nReview.\n", encoding="utf-8")
    for variable in USER_ROOT_VARIABLES.values():
        monkeypatch.delenv(variable.env_var, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    assert _names(active_targets_user_scope(create_config=False)) == sorted(case["detected"])
    assert "agent-skills" not in _names(active_targets_user_scope("all", create_config=False))
    assert (home / ".agents").is_dir()


# --- req-tg-004: vendor-extension target identifiers -------------------------


@pytest.mark.req("req-tg-004")
def test_vendor_target_identifier_parses(tmp_path: Path) -> None:
    """x-<vendor>-<name> parses (#4251); an arbitrary unknown token does not."""
    assert parse_target_field("x-acme-foo") == "x-acme-foo"
    with pytest.raises(ValueError, match="bogus"):
        parse_target_field("bogus")


# --- req-tg-010: Claude project hooks are anchored to the project -------------


def _claude_hook_project(tmp_path: Path, script: str) -> tuple[Path, Path]:
    project = tmp_path / "project"
    package = tmp_path / "hookpkg"
    hooks = package / "hooks"
    hooks.mkdir(parents=True)
    script_path = hooks / script
    script_path.write_text('#!/bin/sh\necho "ran:$1" > "$HOOK_OUT"\n', encoding="utf-8")
    script_path.chmod(0o755)
    (hooks / "hooks.json").write_text(
        json.dumps(_session_start_hook(f"./hooks/{script} start")), encoding="utf-8"
    )
    return project, package


@pytest.mark.req("req-tg-010")
def test_claude_hook_command_runs_from_outside_the_project(tmp_path: Path) -> None:
    """The deployed command uses $CLAUDE_PROJECT_DIR, embeds no checkout path, and runs."""
    project, package = _claude_hook_project(tmp_path, "run.sh")

    HookIntegrator().integrate_package_hooks_claude(_package_info(package, "hookpkg"), project)

    settings = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
    command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "${CLAUDE_PROJECT_DIR}/.claude/hooks/hookpkg/hooks/run.sh" in command
    assert str(tmp_path) not in command and str(tmp_path.resolve()) not in command
    if sys.platform == "win32":
        pytest.skip("POSIX shell execution of the deployed command")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = tmp_path / "hook.out"
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "HOOK_OUT": str(out)}
    subprocess.run(["sh", "-c", command], cwd=elsewhere, env=env, check=True)
    assert out.read_text(encoding="utf-8").strip() == "ran:start"


@pytest.mark.req("req-tg-010")
@pytest.mark.parametrize("script", ["run$HOME.sh", "run`id`.sh"], ids=["dollar", "backtick"])
def test_claude_hook_path_with_shell_expansion_character_is_rejected(
    tmp_path: Path, script: str
) -> None:
    project, package = _claude_hook_project(tmp_path, script)

    with pytest.raises(ValueError, match="shell expansion characters"):
        HookIntegrator().integrate_package_hooks_claude(_package_info(package, "hookpkg"), project)
    settings = project / ".claude" / "settings.json"
    assert not settings.exists() or "run" not in settings.read_text(encoding="utf-8")
