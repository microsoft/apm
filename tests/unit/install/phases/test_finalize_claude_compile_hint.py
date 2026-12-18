"""Install names Claude in its compile hint whenever a compile has work for Claude (#6976).

J01 step 7 (G4/G9 S3 fold): an always-on instruction an earlier install routed to
AGENTS.md, which no compile has carried yet, keeps the hint on a later install that
routes nothing itself; a path-scoped one .claude/rules/ delivers does not.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.phases.finalize import _hint_project_compile_needed

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


def _claude_target():
    target = SimpleNamespace(name="claude", compile_family="claude")
    target.include_scoped_in_user_root_context = False
    target.for_scope = lambda user_scope: target
    return target


@pytest.mark.parametrize(
    ("apply_to", "hinted"),
    [
        pytest.param('"**"', True, id="always-on-routed"),
        pytest.param('"**/*.py"', False, id="path-scoped"),
    ],
)
def test_a_later_install_names_claude_while_a_routed_instruction_awaits_compile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apply_to: str, hinted: bool
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    instructions = project / "apm_modules" / "acme" / "kit" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "rules.instructions.md").write_text(
        f"---\napplyTo: {apply_to}\n---\nKeep reviews kind.\n", encoding="utf-8"
    )
    printed: list[str] = []
    ctx = SimpleNamespace(
        dry_run=False,
        installed_count=1,
        targets=[_claude_target()],
        integrators={"instruction": SimpleNamespace(agents_md_stale=set())},
        apm_modules_dir=project / "apm_modules",
        project_root=project,
        diagnostics=None,
        logger=SimpleNamespace(info=lambda message, symbol=None: printed.append(message)),
    )

    _hint_project_compile_needed(ctx)

    expected = (
        "Instructions installed for claude. Run 'apm compile' to update AGENTS.md / CLAUDE.md."
    )
    assert printed == ([expected] if hinted else []), printed


@pytest.mark.parametrize(
    ("claude_md", "hinted"),
    [
        pytest.param(None, True, id="no-claude-md-compile-writes-one"),
        pytest.param("# Our notes\n", False, id="hand-authored-claude-md-kept"),
    ],
)
def test_a_hand_written_agents_md_names_claude_while_compile_would_write_its_claude_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude_md: str | None, hinted: bool
) -> None:
    """J34 step 2: a hand-written root AGENTS.md keeps every instruction in .claude/rules/,
    yet compile still writes the CLAUDE.md that imports it, so install names Claude. A
    hand-authored CLAUDE.md is never rewritten, so then compile has nothing to do."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    instructions = project / "apm_modules" / "acme" / "kit" / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "rules.instructions.md").write_text(
        '---\napplyTo: "**"\n---\nKeep reviews kind.\n', encoding="utf-8"
    )
    (project / "AGENTS.md").write_text("# Team agents\n\nHand-written.\n", encoding="utf-8")
    if claude_md is not None:
        (project / "CLAUDE.md").write_text(claude_md, encoding="utf-8")
    printed: list[str] = []
    ctx = SimpleNamespace(
        dry_run=False,
        installed_count=1,
        targets=[_claude_target()],
        integrators={"instruction": SimpleNamespace(agents_md_stale=set())},
        apm_modules_dir=project / "apm_modules",
        project_root=project,
        diagnostics=None,
        logger=SimpleNamespace(info=lambda message, symbol=None: printed.append(message)),
    )

    _hint_project_compile_needed(ctx)

    expected = (
        "Instructions installed for claude. Run 'apm compile' to update AGENTS.md / CLAUDE.md."
    )
    assert printed == ([expected] if hinted else []), printed
