"""The native-route notice offers the loose route only where it exists (#4998).

Only a Claude-format plugin with selectable skills, at project scope, deploys
loose under ``skills: ["*"]``. At user scope such a plugin parks, an Agent
Plugin (even one that also ships a Claude manifest) stays native, and a
commands-only plugin has no skill to select, so their notice omits the hint.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.claude_plugins.admission import NATIVE_ROUTE_NOTICE, ClaudeNativePlugin
from apm_cli.core.scope import InstallScope
from apm_cli.deps.plugin_parser import normalize_plugin_directory
from apm_cli.install.phases.claude_plugins import _note_native_route
from apm_cli.native_plugins.scopes import COPILOT
from apm_cli.utils.diagnostics import DiagnosticCollector

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-claude-native-plugin-registration")]

_HINT = ' To deploy its skills loose instead, set skills: ["*"] on this dependency in apm.yml.'


def _claude_root(root: Path, *, skills: bool) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": root.name}), encoding="utf-8"
    )
    if skills:
        (root / "skills/alpha").mkdir(parents=True)
        (root / "skills/alpha/SKILL.md").write_text("---\nname: alpha\n---\n", "utf-8")
    else:
        (root / "commands").mkdir()
        (root / "commands/hello.md").write_text("Say hello.\n", encoding="utf-8")
    # As install does: the parser records the plugin's selectable skills.
    normalize_plugin_directory(root, root / ".claude-plugin/plugin.json")
    return root


def _plugins(tmp_path: Path) -> dict[str, ClaudeNativePlugin]:
    skills_root = _claude_root(tmp_path / "skills-kit", skills=True)
    commands_root = _claude_root(tmp_path / "commands-kit", skills=False)
    # An Agent Plugin may also ship a Claude manifest; its admitted format decides.
    agent_root = _claude_root(tmp_path / "agent-kit", skills=True)
    return {
        "owner/skills-kit": ClaudeNativePlugin("owner/skills-kit", "skills-kit", skills_root, "h"),
        "owner/commands-kit": ClaudeNativePlugin(
            "owner/commands-kit", "commands-kit", commands_root, "h"
        ),
        "owner/agent-kit": ClaudeNativePlugin(
            "owner/agent-kit",
            "agent-kit",
            agent_root,
            "h",
            harnesses=frozenset({COPILOT}),
            agent_plugin=True,
        ),
    }


def _notices(tmp_path: Path, scope: InstallScope, capsys) -> tuple[dict[str, str], str]:
    """The recorded notice per plugin, and the install summary as printed."""
    ctx = SimpleNamespace(
        diagnostics=DiagnosticCollector(), scope=scope, claude_native_plugins=_plugins(tmp_path)
    )
    _note_native_route(ctx)
    recorded = {d.package: d.message for d in ctx.diagnostics.by_category()["warning"]}
    ctx.diagnostics.render_summary()
    return recorded, " ".join(capsys.readouterr().out.split())


def test_project_scope_hint_only_for_a_claude_format_plugin_with_skills(
    tmp_path: Path, capsys
) -> None:
    recorded, shown = _notices(tmp_path, InstallScope.PROJECT, capsys)
    assert recorded == {
        "owner/skills-kit": NATIVE_ROUTE_NOTICE + _HINT,
        "owner/commands-kit": NATIVE_ROUTE_NOTICE,
        "owner/agent-kit": NATIVE_ROUTE_NOTICE,
    }
    assert shown.count("[!] [owner/") == 3, shown
    assert shown.count(" ".join(_HINT.split())) == 1, shown


def test_user_scope_never_offers_the_loose_route(tmp_path: Path, capsys) -> None:
    recorded, shown = _notices(tmp_path, InstallScope.USER, capsys)
    assert recorded == {
        "owner/skills-kit": NATIVE_ROUTE_NOTICE,
        "owner/commands-kit": NATIVE_ROUTE_NOTICE,
        "owner/agent-kit": NATIVE_ROUTE_NOTICE,
    }
    assert shown.count("[!] [owner/") == 3, shown
    assert " ".join(_HINT.split()) not in shown, shown


@pytest.mark.parametrize(("skills", "dropped"), [(["two"], True), (["*"], False), (None, False)])
def test_agent_plugin_selection_clause_is_the_same_on_full_run_and_replay(
    tmp_path: Path, skills: list[str] | None, dropped: bool
) -> None:
    """#7513: a whole Agent Plugin load names a skills: selection it cannot honor;
    ``["*"]`` selects every skill, so it is honored. The no-op replay re-derives
    the full run's notice from the lock row."""
    from apm_cli.claude_plugins.admission import (
        REMOVE_SKILL_SELECTION,
        native_route_notice,
        whole_plugin_selection_reason,
    )
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.install.native_replay import route_notice

    row = {"repo_url": "_local/kit", "name": "kit", "package_type": "agent_plugin"}
    row |= {"source": "local", "local_path": "./vendor/kit"}
    if skills is not None:
        row["skill_subset"] = skills
    replayed = route_notice(tmp_path, LockedDependency.from_dict(row))

    assert replayed == native_route_notice(loose_route=False, dropped_selection=dropped)
    clause = whole_plugin_selection_reason("GitHub Copilot")
    assert (clause in replayed) is dropped
    assert (REMOVE_SKILL_SELECTION in replayed) is dropped


def test_claude_park_for_a_skills_selection_keeps_main_text(tmp_path: Path) -> None:
    """#7513 shares the reason and remedy with the Claude park; its text is main's."""
    from apm_cli.claude_plugins.admission import _intact_source

    parked = _intact_source(_claude_root(tmp_path / "kit", skills=True), ("alpha",))

    assert parked.why == "Claude loads whole plugins, so its skills: selection cannot be honored"
    assert parked.step == (
        "Remove the skills: selection to install the complete plugin, "
        "or exclude Claude from this dependency's targets"
    )
