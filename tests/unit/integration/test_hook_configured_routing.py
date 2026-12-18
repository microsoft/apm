"""Configuration-led hook routing and Claude event rendering (#3226).

Hook filenames no longer choose destinations. Packages that relied on the
retired filename convention fail with migration guidance instead of silently
activating hooks the convention excluded or shadowed. Claude output only
contains events Claude Code accepts.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apm_cli.hook_contract import HookContractError
from apm_cli.install.services import IntegratorBundle, integrate_package_primitives
from apm_cli.integration.hook_integrator import (
    _MERGE_HOOK_TARGETS,
    HookIntegrator,
    native_hook_config,
)
from apm_cli.integration.skill_support import SkillIntegrationResult
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.apm_package import APMPackage, PackageInfo
from apm_cli.security.executables import AUTHORIZED_GATE_DISABLED, authorized_exec_map
from apm_cli.utils.diagnostics import DiagnosticCollector

pytestmark = pytest.mark.component


class _NoopSkillIntegrator:
    def integrate_package_skill(self, package_info, project_root: Path, **kwargs):
        return SkillIntegrationResult(
            skill_created=False,
            skill_updated=False,
            skill_skipped=True,
            skill_path=None,
            references_copied=0,
        )


def _hook_only_target(name: str):
    target = KNOWN_TARGETS[name]
    return replace(target, primitives={"hooks": target.primitives["hooks"]})


def _command_hook(command: str, event: str = "Stop") -> dict[str, Any]:
    return {"hooks": {event: [{"type": "command", "command": command}]}}


def _package(tmp_path: Path, files: dict[str, dict[str, Any]], *, target=None) -> PackageInfo:
    package_root = tmp_path / "pkg"
    hooks_dir = package_root / "hooks"
    hooks_dir.mkdir(parents=True)
    for name, document in files.items():
        (hooks_dir / name).write_text(json.dumps(document), encoding="utf-8")
    package = APMPackage(name="hook-pkg", version="1.0.0", source="owner/hook-pkg")
    if target is not None:
        package.target = target
    return PackageInfo(package=package, install_path=package_root)


def _install(
    package_info: PackageInfo,
    project: Path,
    targets: list[str],
    *,
    dep_target_subset: list[str] | None = None,
) -> dict:
    project.mkdir(parents=True, exist_ok=True)
    return integrate_package_primitives(
        package_info,
        project,
        skill_subset=None,
        targets=[_hook_only_target(name) for name in targets],
        integrators=IntegratorBundle(
            prompt=None,
            agent=None,
            skill=_NoopSkillIntegrator(),
            instruction=None,
            command=None,
            hook=HookIntegrator(),
            canvas=None,
        ),
        force=False,
        managed_files=set(),
        diagnostics=DiagnosticCollector(),
        package_name="hook-pkg",
        dep_target_subset=dep_target_subset,
        allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
    )


def _claude_hooks(project: Path) -> dict[str, list[dict[str, Any]]]:
    settings = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
    return settings["hooks"]


def _commands(entries: list[dict[str, Any]]) -> list[str]:
    return [handler["command"] for entry in entries for handler in entry["hooks"]]


# -- configuration-led routing ------------------------------------------------


def test_generic_hook_file_reaches_every_effective_target(tmp_path: Path) -> None:
    package_info = _package(tmp_path, {"checks.json": _command_hook("echo checks")})
    project = tmp_path / "project"

    result = _install(package_info, project, ["claude", "copilot"])

    assert result["hooks"] == 2
    assert _commands(_claude_hooks(project)["Stop"]) == ["echo checks"]
    assert [path.name for path in (project / ".github" / "hooks").glob("*.json")] == [
        "pkg-checks.json"
    ]


def test_reporter_dot_suffix_name_is_an_ordinary_generic_file(tmp_path: Path) -> None:
    """``checks.claude.json`` never routed, so it stays a generic file."""
    package_info = _package(tmp_path, {"checks.claude.json": _command_hook("echo checks")})
    project = tmp_path / "project"

    result = _install(package_info, project, ["claude", "copilot"])

    assert result["hooks"] == 2
    assert (project / ".github" / "hooks" / "pkg-checks.claude.json").exists()


def test_package_target_declaration_limits_generic_hooks(tmp_path: Path) -> None:
    package_info = _package(
        tmp_path, {"checks.json": _command_hook("echo checks")}, target="claude"
    )
    project = tmp_path / "project"

    result = _install(package_info, project, ["claude", "copilot"])

    assert result["hooks"] == 1
    assert _commands(_claude_hooks(project)["Stop"]) == ["echo checks"]
    assert not (project / ".github" / "hooks").exists()


def test_legacy_name_without_hidden_files_installs_for_its_configured_target(
    tmp_path: Path,
) -> None:
    package_info = _package(tmp_path, {"my-pkg-claude-hooks.json": _command_hook("echo claude")})
    project = tmp_path / "project"

    result = _install(package_info, project, ["claude", "copilot"], dep_target_subset=["claude"])

    assert result["hooks"] == 1
    assert _commands(_claude_hooks(project)["Stop"]) == ["echo claude"]


def test_target_word_in_filename_no_longer_alters_destination(tmp_path: Path) -> None:
    """A Copilot-named file follows configuration, not its name."""
    package_info = _package(
        tmp_path,
        {"my-pkg-copilot-hooks.json": _command_hook("echo named")},
        target="claude",
    )
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)

    with pytest.raises(HookContractError, match=r"Target 'claude' would newly activate"):
        _install(package_info, project, ["claude", "copilot"])


@pytest.mark.parametrize(
    ("files", "targets", "widened"),
    [
        pytest.param(
            {
                "hooks.json": _command_hook("echo generic"),
                "x-claude-hooks.json": _command_hook("c"),
            },
            ["claude"],
            {"claude": "hooks/hooks.json"},
            id="shadowed-generic-hook",
        ),
        pytest.param(
            {"x-claude-hooks.json": _command_hook("echo claude")},
            ["copilot"],
            {"copilot": "hooks/x-claude-hooks.json"},
            id="other-target-script",
        ),
        pytest.param(
            {
                "hooks.json": _command_hook("echo generic"),
                "hooks-copilot.json": _command_hook("echo copilot"),
            },
            ["claude", "copilot"],
            {"claude": "hooks/hooks-copilot.json", "copilot": "hooks/hooks.json"},
            id="split-per-target-files",
        ),
    ],
)
def test_legacy_reliance_fails_before_any_hook_write(
    tmp_path: Path,
    files: dict[str, dict[str, Any]],
    targets: list[str],
    widened: dict[str, str],
) -> None:
    package_info = _package(tmp_path, files)
    project = tmp_path / "project"
    claude_settings = project / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    known_good = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}
    claude_settings.write_text(json.dumps(known_good), encoding="utf-8")

    with pytest.raises(HookContractError) as excinfo:
        _install(package_info, project, targets)

    message = str(excinfo.value)
    assert "owner/hook-pkg: hook filename target routing was removed" in message
    for target_name, path in widened.items():
        assert f"Target '{target_name}' would newly activate: " in message
        assert path in message
    assert "target: <name>" in message
    assert "targets: [...]" in message
    assert json.loads(claude_settings.read_text(encoding="utf-8")) == known_good
    assert not (project / ".github" / "hooks").exists()
    assert not (project / ".claude" / "hooks").exists()


def test_direct_target_integration_refuses_legacy_widening(tmp_path: Path) -> None:
    package_info = _package(
        tmp_path,
        {"hooks.json": _command_hook("echo generic"), "x-claude-hooks.json": _command_hook("c")},
    )
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(HookContractError, match=r"newly activate: hooks/hooks\.json"):
        HookIntegrator().integrate_package_hooks_claude(package_info, project)
    assert not (project / ".claude" / "settings.json").exists()


# -- Claude native events -----------------------------------------------------


def test_copilot_events_render_as_claude_events_without_duplicates(tmp_path: Path) -> None:
    """The reported manifest: both spellings in one file, installed for Claude."""
    hooks = {
        "SubagentStop": [{"matcher": "*", "hooks": [{"type": "command", "command": "ledger"}]}],
        "subagentStop": [{"type": "command", "command": "ledger"}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}],
        "preToolUse": [{"type": "command", "command": "guard"}],
    }
    package_info = _package(tmp_path, {"hooks.json": {"hooks": hooks}})
    project = tmp_path / "project"

    for _ in range(2):
        _install(package_info, project, ["claude"])

    claude = _claude_hooks(project)
    assert set(claude) == {"SubagentStop", "PreToolUse"}
    assert len(claude["SubagentStop"]) == 1
    assert sorted(entry["matcher"] for entry in claude["PreToolUse"]) == ["*", "Bash"]


@pytest.mark.parametrize(
    ("source_event", "claude_event"),
    [
        ("subagentStop", "SubagentStop"),
        ("sessionEnd", "SessionEnd"),
        ("userPromptSubmitted", "UserPromptSubmit"),
        ("userPromptSubmit", "UserPromptSubmit"),
        ("postToolUseFailure", "PostToolUseFailure"),
        ("preCompact", "PreCompact"),
    ],
)
def test_documented_copilot_aliases_render_claude_events(
    tmp_path: Path, source_event: str, claude_event: str
) -> None:
    package_info = _package(tmp_path, {"hooks.json": _command_hook("echo x", source_event)})
    project = tmp_path / "project"

    _install(package_info, project, ["claude"])

    assert set(_claude_hooks(project)) == {claude_event}


@pytest.mark.parametrize("event", ["errorOccurred", "subagentStart", "stop"])
def test_event_without_claude_equivalent_fails_before_settings_change(
    tmp_path: Path, event: str
) -> None:
    package_info = _package(
        tmp_path,
        {"hooks.json": {"hooks": {"Stop": [{"type": "command", "command": "ok"}], event: []}}},
    )
    project = tmp_path / "project"
    claude_settings = project / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    claude_settings.write_text('{"model": "keep"}', encoding="utf-8")

    with pytest.raises(
        HookContractError, match=rf"no documented Claude Code name \(hooks.json: {event}\)"
    ):
        _install(package_info, project, ["claude"])

    assert claude_settings.read_text(encoding="utf-8") == '{"model": "keep"}'


def test_copilot_only_event_still_installs_for_copilot(tmp_path: Path) -> None:
    package_info = _package(tmp_path, {"hooks.json": _command_hook("echo err", "errorOccurred")})
    project = tmp_path / "project"

    result = _install(package_info, project, ["claude", "copilot"], dep_target_subset=["copilot"])

    assert result["hooks"] == 1
    deployed = json.loads(
        (project / ".github" / "hooks" / "pkg-hooks.json").read_text(encoding="utf-8")
    )
    assert set(deployed["hooks"]) == {"errorOccurred"}
    assert not (project / ".claude").exists()


# -- entries and events a target cannot represent (#5577, #5584) ---------------

_SKIP_NOTICE = "Hook entry not supported by"
_BARE = "${CLAUDE_PLUGIN_ROOT}/scripts/check.sh"
_GUARD = {"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}

# Quoted from the event table of https://code.claude.com/docs/en/hooks (2026-11-30).
_DOCUMENTED_CLAUDE_EVENTS = [
    "SessionStart",
    "Setup",
    "UserPromptSubmit",
    "UserPromptExpansion",
    "PreSkillShellCommand",
    "PreToolUse",
    "PermissionRequest",
    "PermissionDenied",
    "PostToolUse",
    "PostToolUseFailure",
    "PostToolBatch",
    "Notification",
    "MessageDisplay",
    "SubagentStart",
    "SubagentStop",
    "TaskCreated",
    "TaskCompleted",
    "Stop",
    "StopFailure",
    "TeammateIdle",
    "InstructionsLoaded",
    "ConfigChange",
    "CwdChanged",
    "DirectoryAdded",
    "FileChanged",
    "WorktreeCreate",
    "WorktreeRemove",
    "PreCompact",
    "PostCompact",
    "PreModelSwitch",
    "PostModelSwitch",
    "Elicitation",
    "ElicitationResult",
    "SessionEnd",
]


def _native_hooks(project: Path, target: str) -> dict[str, Any]:
    config = native_hook_config(target)
    path = project / KNOWN_TARGETS[target].root_dir / config.config_filename
    return json.loads(path.read_text(encoding="utf-8"))[config.event_container_key]


# Merged hook targets that accept nested Claude groups, from the registry (#6694).
_NESTED_MERGE_TARGETS = sorted(
    name
    for name, config in _MERGE_HOOK_TARGETS.items()
    if "hooks" in KNOWN_TARGETS[name].primitives and config.nested_handlers is not False
)


@pytest.mark.parametrize("target", _NESTED_MERGE_TARGETS)
def test_bare_string_hook_entry_is_skipped_only_for_that_entry(
    tmp_path: Path, target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """#5577: a non-object entry is never written; its sibling still deploys."""
    package_info = _package(tmp_path, {"hooks.json": {"hooks": {"PreToolUse": [_BARE, _GUARD]}}})
    project = tmp_path / "project"
    (project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True)

    result = _install(package_info, project, [target])

    assert result["hooks"] == 1
    hooks = _native_hooks(project, target)
    entries = [entry for event in hooks.values() for entry in event]
    assert entries and all(isinstance(entry, dict) for entry in entries)
    assert "CLAUDE_PLUGIN_ROOT" not in json.dumps(hooks)
    out = capsys.readouterr().out
    assert out.count(_SKIP_NOTICE) == 1, out
    notice = out[out.index(_SKIP_NOTICE) :]
    assert "'pkg'" in notice and "hooks.json" in notice and "PreToolUse" in notice
    assert "scripts/check.sh" in notice and "is not a hook object" in notice


@pytest.mark.parametrize("target", ["claude", "antigravity"])
def test_file_of_only_bare_strings_deploys_nothing_for_the_target(
    tmp_path: Path, target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    package_info = _package(tmp_path, {"hooks.json": {"hooks": {"PreToolUse": [_BARE]}}})
    project = tmp_path / "project"
    (project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True)

    result = _install(package_info, project, [target])

    assert result["hooks"] == 0
    config = project / KNOWN_TARGETS[target].root_dir / native_hook_config(target).config_filename
    assert "CLAUDE_PLUGIN_ROOT" not in (
        config.read_text(encoding="utf-8") if config.exists() else ""
    )
    out = capsys.readouterr().out
    assert out.count(_SKIP_NOTICE) == 1 and "contributed no" not in out, out


def test_every_documented_claude_event_is_written(tmp_path: Path) -> None:
    """#5584 record: each event the Claude Code reference documents is accepted."""
    hooks = {event: [_GUARD] for event in _DOCUMENTED_CLAUDE_EVENTS}
    package_info = _package(tmp_path, {"hooks.json": {"hooks": hooks}})
    project = tmp_path / "project"

    _install(package_info, project, ["claude"])

    settings = (project / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert set(json.loads(settings)["hooks"]) == set(_DOCUMENTED_CLAUDE_EVENTS)


@pytest.mark.parametrize("event", ["PreToolUseX", "PreTaskExecution", "BeforeTool"])
def test_unknown_claude_event_is_skipped_and_siblings_deploy(
    tmp_path: Path, event: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """#5584: an undocumented PascalCase event is never written to .claude/settings.json."""
    hooks = {"PreToolUse": [_GUARD], event: [_GUARD]}
    package_info = _package(tmp_path, {"hooks.json": {"hooks": hooks}})
    project = tmp_path / "project"

    result = _install(package_info, project, ["claude"])

    assert result["hooks"] == 1
    assert set(_claude_hooks(project)) == {"PreToolUse"}
    out = capsys.readouterr().out
    assert out.count(_SKIP_NOTICE) == 1, out
    notice = out[out.index(_SKIP_NOTICE) :]
    assert "'pkg'" in notice and f"event '{event}'" in notice
    assert "code.claude.com/docs/en/hooks" in notice


def test_refused_claude_event_never_retires_an_owned_entry(tmp_path: Path) -> None:
    """#5584 record: the refusal itself retires nothing the package already owns."""
    project = tmp_path / "project"
    first = _package(tmp_path / "v1", {"hooks.json": {"hooks": {"PreToolUse": [_GUARD]}}})
    _install(first, project, ["claude"])
    settings = project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    legacy = dict(data["hooks"]["PreToolUse"][0])  # as an older APM wrote PreToolUseX
    data["hooks"]["PreToolUseX"] = [legacy]
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    sidecar = project / ".claude" / "apm-hooks.json"
    if sidecar.exists():
        side = json.loads(sidecar.read_text(encoding="utf-8"))
        side.setdefault("PreToolUseX", side.get("PreToolUse"))
        sidecar.write_text(json.dumps(side, indent=2) + "\n", encoding="utf-8")
    second = _package(
        tmp_path / "v2",
        {"hooks.json": {"hooks": {"PreToolUse": [_GUARD], "PreToolUseX": [_GUARD]}}},
    )

    _install(second, project, ["claude"])

    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    assert len(hooks["PreToolUse"]) == 1
    assert len(hooks["PreToolUseX"]) == 1


def _hook_targets() -> list[str]:
    return sorted(name for name, target in KNOWN_TARGETS.items() if "hooks" in target.primitives)


@pytest.mark.parametrize("target", _hook_targets())
def test_no_target_config_holds_an_unexpanded_plugin_root(
    tmp_path: Path, target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """#5577 record: on every hook target the bare entry is skipped with one [!] naming
    the package and event, the sibling deploys, and nothing holds ${CLAUDE_PLUGIN_ROOT}."""
    # A match-all sibling: Copilot skips a group with a specific matcher (#6061).
    sibling = {"hooks": [{"type": "command", "command": "guard"}]}
    package_info = _package(tmp_path, {"hooks.json": {"hooks": {"PreToolUse": [_BARE, sibling]}}})
    project = tmp_path / "project"
    (project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True)

    _install(package_info, project, [target])

    written = [path for path in project.rglob("*") if path.is_file()]
    texts = [path.read_text(encoding="utf-8") for path in written]
    assert all("CLAUDE_PLUGIN_ROOT" not in text for text in texts), written
    assert any("guard" in text for text in texts), written  # the sibling deployed
    out = capsys.readouterr().out
    assert out.count(_SKIP_NOTICE) == 1, out
    notice = out[out.index(_SKIP_NOTICE) :]
    assert "'pkg'" in notice and "PreToolUse" in notice, notice


@pytest.mark.parametrize("target", sorted(t for t in _hook_targets() if native_hook_config(t)))
def test_only_antigravity_snapshots_the_merged_config(
    tmp_path: Path, target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ5 (R82): the pre-merge config copy runs for Antigravity only; output is unchanged."""
    from apm_cli.integration import hook_reserved_container as reserved

    def install(project: Path) -> dict[str, bytes]:
        package_info = _package(project.parent / "src", {"hooks.json": _command_hook("echo ok")})
        (project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True)
        _install(package_info, project, [target])
        return {
            str(p.relative_to(project)): p.read_bytes() for p in project.rglob("*") if p.is_file()
        }

    copies: list[object] = []
    real = reserved.copy.deepcopy

    def spy(value, *args, **kwargs):
        copies.append(value)
        return real(value, *args, **kwargs)

    monkeypatch.setattr(reserved, "copy", SimpleNamespace(deepcopy=spy))
    gated = install(tmp_path / "gated" / "project")
    assert len(copies) == (1 if target == "antigravity" else 0)
    config = Path(KNOWN_TARGETS[target].root_dir, native_hook_config(target).config_filename)
    project_config = tmp_path / "gated" / "project" / config
    assert gated[str(config)] == project_config.read_bytes()

    # Negative control: a snapshot forced on every target is seen by the same spy (the
    # count assertion above would go red), and it changes no deployed byte.
    copies.clear()

    def forced(_target, config):
        return reserved.copy.deepcopy(config)

    monkeypatch.setattr("apm_cli.integration.hook_integrator.reserved_container_snapshot", forced)
    assert install(tmp_path / "forced" / "project") == gated
    assert len(copies) == 1, "the spy must see a forced copy on every target"


def test_malformed_claude_event_name_fails_closed_before_any_write(tmp_path: Path) -> None:
    """PGM (c): a malformed name is refused (exit 1 path); only a well-formed one is skipped."""
    package_info = _package(tmp_path, {"hooks.json": {"hooks": {"X\u001bEvt": [_GUARD]}}})
    project = tmp_path / "project"
    settings = project / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"model": "keep"}', encoding="utf-8")

    with pytest.raises(
        HookContractError, match=r"no documented Claude Code name \(hooks.json: X\?Evt\)"
    ):
        _install(package_info, project, ["claude"])

    assert settings.read_text(encoding="utf-8") == '{"model": "keep"}'


def test_refused_claude_event_keeps_the_script_its_kept_entry_runs(tmp_path: Path) -> None:
    """Thread hook_integrator.py:1478: a file holding only a refused event that an older
    APM deployed still deploys and returns its script, so cleanup never deletes it."""
    script_entry = {"hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
    package_info = _package(
        tmp_path,
        {
            "a.json": {"hooks": {"Stop": [script_entry]}},
            "b.json": {"hooks": {"PreToolUse": [_GUARD]}},
        },
    )
    hooks_dir = Path(package_info.install_path) / "hooks"
    (hooks_dir / "scripts").mkdir()
    (hooks_dir / "scripts" / "x.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    project = tmp_path / "project"
    claude = KNOWN_TARGETS["claude"]
    HookIntegrator().integrate_hooks_for_target(claude, package_info, project)
    # As an older APM wrote it: the same entry under the now-refused event name.
    for name in ("settings.json", "apm-hooks.json"):
        path = project / ".claude" / name
        data = json.loads(path.read_text(encoding="utf-8"))
        container = data.get("hooks", data)
        container["PreToolUseX"] = container.pop("Stop")
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (hooks_dir / "a.json").write_text(
        json.dumps({"hooks": {"PreToolUseX": [script_entry]}}), encoding="utf-8"
    )

    result = HookIntegrator().integrate_hooks_for_target(claude, package_info, project)

    assert any(Path(path).name == "x.sh" for path in result.target_paths), result.target_paths
    hooks = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert "x.sh" in json.dumps(hooks["PreToolUseX"]) and set(hooks) == {
        "PreToolUse",
        "PreToolUseX",
    }


def test_local_bundle_retire_keeps_entries_of_a_refused_claude_event(tmp_path: Path) -> None:
    """Thread local_bundle_hooks.py:156: the pre-integration retire keeps the bundle's
    entries under an event Claude refuses (#5584); its other entries are replaced."""
    from apm_cli.install.local_bundle_hook_trust import retire_merged_bundle_entries
    from apm_cli.integration.hook_ownership import local_bundle_hook_source_marker

    marker = local_bundle_hook_source_marker("agy", "agy#1.0.0@sha256:" + "0" * 64)
    owned = {"matcher": "*", "hooks": [{"type": "command", "command": "x"}], "_apm_source": marker}
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps({"hooks": {"PreToolUse": [dict(owned)], "PreToolUseX": [dict(owned)]}}),
        encoding="utf-8",
    )

    failed = retire_merged_bundle_entries(
        tmp_path, [KNOWN_TARGETS["claude"]], "agy", keep={"PreToolUseX"}
    )

    assert failed == []
    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == {"PreToolUseX"}
    sidecar = json.loads((settings.parent / "apm-hooks.json").read_text(encoding="utf-8"))
    assert [entry["_apm_source"] for entry in sidecar["PreToolUseX"]] == [marker]


def test_bundle_script_retirement_keeps_and_names_edited_and_unprovable_files(
    tmp_path: Path,
) -> None:
    """R94 S2/S3/S4 (files): only a provably unchanged script is deleted; an edited or
    unrecorded one is kept and reported for naming; a user-deleted one is silent."""
    from apm_cli.install.local_bundle_hook_scripts import held_scripts, remove_unedited_scripts
    from apm_cli.utils.content_hash import compute_file_hash

    base = tmp_path / ".claude" / "hooks" / "agy"
    base.mkdir(parents=True)
    rows = {name: f".claude/hooks/agy/{name}.sh" for name in ("same", "edited", "unproven")}
    for name, row in rows.items():
        (tmp_path / row).write_text(f"#!/bin/sh\necho {name}\n", encoding="ascii")
    recorded = {
        rows["same"]: compute_file_hash(tmp_path / rows["same"]),
        rows["edited"]: "sha256:" + "0" * 64,
        ".claude/hooks/agy/gone.sh": "sha256:" + "1" * 64,  # S3: the user deleted it
    }
    kept: dict[str, str] = {}
    every = [*rows.values(), ".claude/hooks/agy/gone.sh"]
    held = held_scripts(tmp_path, every, recorded, [KNOWN_TARGETS["claude"]])
    assert held == {rows["edited"]: "edited", rows["unproven"]: "unprovable"}

    failed = remove_unedited_scripts(
        tmp_path,
        [*rows.values(), ".claude/hooks/agy/gone.sh"],
        recorded,
        [KNOWN_TARGETS["claude"]],
        kept,
    )

    assert failed == set()
    assert not (tmp_path / rows["same"]).exists()
    assert (tmp_path / rows["edited"]).read_text(encoding="ascii") == "#!/bin/sh\necho edited\n"
    assert (tmp_path / rows["unproven"]).read_text(encoding="ascii") == "#!/bin/sh\necho unproven\n"
    assert kept == {rows["edited"]: "edited", rows["unproven"]: "unprovable"}


def test_bundle_kept_script_note_names_path_owner_and_remedy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from apm_cli.install.local_bundle_hook_scripts import note_kept_script
    from apm_cli.utils.console import _rich_warning

    class _Logger:
        def warning(self, message: str) -> None:
            _rich_warning(message, symbol="warning")

    note_kept_script(".claude/hooks/agy/x.sh", "agy", _Logger(), None, "unprovable")

    out = " ".join(capsys.readouterr().out.split())
    assert out.count("[!]") == 1 and ".claude/hooks/agy/x.sh" in out, out
    assert "local bundle 'agy'" in out and "proves APM deployed it" in out, out
    assert "no longer managed" not in out, out  # R94b: the claim is retained
    assert out.endswith(
        "Move it aside or restore it, then rerun `apm install` to finish cleanup."
    ), out  # R143: non-destructive first


@pytest.mark.parametrize("reason", ["edited", "unprovable"])
def test_bundle_kept_script_line_has_one_owner(
    reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """R143: the printed bundle line is kept_file_line's, never a wording of its own."""
    from apm_cli.core import remediation
    from apm_cli.install.local_bundle_hook_scripts import note_kept_script
    from apm_cli.integration.cleanup_verdict import kept_file_line
    from apm_cli.utils.console import _rich_warning

    class _Logger:
        def warning(self, message: str) -> None:
            _rich_warning(message, symbol="warning")

    note_kept_script(".agents/hooks/agy/x.sh", "agy", _Logger(), None, reason)

    verdict = "edited" if reason == "edited" else "unproven"
    owned = kept_file_line(
        ".agents/hooks/agy/x.sh", verdict, owner="local bundle 'agy'", claim_kept=True
    )
    printed = " ".join(capsys.readouterr().out.split())
    assert printed == f"[!] {owned}", printed
    assert not hasattr(remediation, "kept_edited_file_note")  # no second renderer


def _with_legacy_unknown_event(tmp_path: Path, project: Path) -> PackageInfo:
    """Deploy PreToolUse, then add the owned PreToolUseX entry an older APM wrote and a
    user's own Stop entry; return the package (still shipping only PreToolUse)."""
    package_info = _package(tmp_path, {"hooks.json": {"hooks": {"PreToolUse": [_GUARD]}}})
    _install(package_info, project, ["claude"])
    claude = project / ".claude"
    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    sidecar = json.loads((claude / "apm-hooks.json").read_text(encoding="utf-8"))
    settings["hooks"]["PreToolUseX"] = [dict(settings["hooks"]["PreToolUse"][0])]
    settings["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "mine"}]}]
    sidecar["PreToolUseX"] = [dict(sidecar["PreToolUse"][0])]
    (claude / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    return package_info


def test_dropped_owned_unknown_event_entry_is_retired_on_install(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """G1(a), R132b: an owned entry under an event the package no longer declares is
    retired as S1 (keep_events derives only from the current source): no keep, no [!]."""
    project = tmp_path / "project"
    package_info = _with_legacy_unknown_event(tmp_path, project)
    capsys.readouterr()

    _install(package_info, project, ["claude"])

    claude = project / ".claude"
    hooks = json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == {"PreToolUse", "Stop"}
    assert hooks["Stop"] == [{"hooks": [{"type": "command", "command": "mine"}]}]
    sidecar = json.loads((claude / "apm-hooks.json").read_text(encoding="utf-8"))
    assert "PreToolUseX" not in sidecar and "PreToolUse" in sidecar
    out = capsys.readouterr().out
    assert "Kept" not in out and "[!]" not in out, out


def test_owned_unknown_event_entry_is_retired_on_uninstall(tmp_path: Path) -> None:
    """G1(b), R132b: uninstalling the package retires its entry under an unrecognised event
    like any other owned entry; the user's Stop entry stays and nothing is refused."""
    project = tmp_path / "project"
    _with_legacy_unknown_event(tmp_path, project)

    stats = HookIntegrator().sync_integration(None, project, targets=[KNOWN_TARGETS["claude"]])

    assert stats["errors"] == 0, stats
    claude = project / ".claude"
    hooks = json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert hooks == {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}
    assert not (claude / "apm-hooks.json").exists()
