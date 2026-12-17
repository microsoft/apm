"""Org policy over detected personal harnesses: nothing personal when all are refused,
and an allowed harness detected beside a refused one stays deployed (#6880, #5955 clause 8).

1. When the org's blocking ``compilation.target`` rule refuses every detected personal
   harness, the install writes no personal state and no exclude entry (a missing
   ``.git/info/exclude`` stays missing), and the withhold is named once: a linked
   exclude adds no second warning.
2. When the policy refuses one detected harness (cursor) and allows another
   (opencode), the allowed one is saved, so the next install keeps its personal files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle.scenarios.test_team_overlay import _args, _team_project
from tests.lifecycle.team_world import Dev, TeamWorld, harness_home_dir

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_CLAUDE_ONLY = (
    'name: claude-only\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n"
)
_ENFORCE_CLAUDE = (
    'name: enforce-claude\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: claude\n"
)
_CLAUDE_OPENCODE = (
    'name: claude-opencode\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n      - opencode\n"
)


def _with_policy(dev: Dev, tmp_path: Path, text: str) -> None:
    policy = tmp_path / "org-policy.yml"
    policy.write_text(text, encoding="utf-8")
    dev.env["APM_POLICY_SOURCE"] = str(policy)


def _receipt(dev: Dev) -> dict[str, dict]:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    if not state.is_file():
        return {}
    return json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})


def _with_helper_agent(ana: Dev) -> None:
    """Add a team package with one agent, which each harness writes under its own folder."""
    ana.write("packages/helper/apm.yml", "name: helper\nversion: 1.0.0\n")
    ana.write(
        "packages/helper/.apm/agents/helper.agent.md",
        "---\nname: helper\ndescription: Helper\n---\nHelp.\n",
    )
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/helper\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("a helper agent")


def _consumed_by(dev: Dev, harness: str) -> list[str]:
    """Receipt rows *harness* writes or shares (a shared root such as .agents/skills)."""
    return sorted(
        p
        for p, e in _receipt(dev).items()
        if e.get("harness") == harness or harness in (e.get("shared") or ())
    )


@pytest.mark.parametrize("exclude", ["missing", "linked"])
def test_an_all_withheld_install_writes_nothing_personal_and_warns_once(
    tmp_path: Path, exclude: str
) -> None:
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    _with_policy(bob, tmp_path, _CLAUDE_ONLY)
    info = bob.project / ".git" / "info"
    (info / "exclude").unlink(missing_ok=True)
    foreign = tmp_path / "foreign-exclude"
    if exclude == "linked":
        info.mkdir(exist_ok=True)
        foreign.write_bytes(b"# a foreign exclude file\n")
        (info / "exclude").symlink_to(foreign)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    warned = [
        line for line in result.stdout.splitlines() if "[!]" in line and "Policy:" not in line
    ]
    assert len(warned) == 1 and "Not deploying personal harness cursor" in warned[0], args
    if exclude == "missing":
        assert not (info / "exclude").exists(), args
    else:
        assert foreign.read_bytes() == b"# a foreign exclude file\n", args
    assert not (bob.project / ".git" / "apm" / "harness-overlay.json").exists(), args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args


def test_an_allowed_harness_detected_beside_a_refused_one_stays_deployed(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path / "team")
    # An agent: opencode writes it under its own .opencode folder (skills go to the
    # shared .agents/skills), so that folder becomes APM's output after the first install.
    _with_helper_agent(_team_project(world))
    # No harness in the home folder: detected from untracked project folders, which the
    # first install then fills with APM's own output.
    bob = world.dev("bob")
    (bob.project / ".cursor").mkdir()
    (bob.project / ".opencode").mkdir()
    _with_policy(bob, tmp_path, _CLAUDE_OPENCODE)
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    mine = sorted(p for p, e in _receipt(bob).items() if e.get("harness") == "opencode")
    assert mine, (_receipt(bob), _args(bob, first))

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    assert "Removed" not in again.stdout, args
    assert [p for p in mine if p.startswith(".opencode/")], mine
    assert all((bob.project / p).is_file() for p in mine), args
    kept = sorted(p for p, e in _receipt(bob).items() if e.get("harness") == "opencode")
    assert kept == mine, (kept, args)
    assert not [p for p, e in _receipt(bob).items() if e.get("harness") == "cursor"], args


def test_control_an_allowed_personal_harness_still_gets_its_exclude_block(
    tmp_path: Path,
) -> None:
    # #6880 negative control: with the harness allowed, the personal setup still runs:
    # the missing exclude file is created with APM's block and cursor deploys, receipted.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    _with_policy(
        bob, tmp_path, _CLAUDE_ONLY.replace("      - claude\n", "      - claude\n      - cursor\n")
    )
    exclude = bob.project / ".git" / "info" / "exclude"
    exclude.unlink(missing_ok=True)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "APM-managed personal harness files" in exclude.read_text("utf-8"), args
    assert [p for p, e in _receipt(bob).items() if e.get("harness") == "cursor"], args


def test_a_refused_receipted_harness_keeps_its_files_after_an_allowed_one_is_saved(
    tmp_path: Path,
) -> None:
    # #6915 review (overlay_policy:95): a --target cursor install receipted cursor; under
    # an allow-[claude, opencode] rule a detected install withholds cursor and saves only
    # opencode. The next install no longer names cursor at all, yet the unchanged policy
    # still refuses it: its receipted files, rows and exclude lines stay.
    world = TeamWorld(tmp_path / "team")
    _with_helper_agent(_team_project(world))
    bob = world.dev("bob", harness=("cursor", "opencode"))
    first = bob.apm("install", "--target", "cursor")
    assert first.returncode == 0, _args(bob, first)
    # cursor's own files (its agent under .cursor/), not the shared .agents/skills root.
    cursor = [p for p in _consumed_by(bob, "cursor") if p.startswith(".cursor/")]
    assert cursor, (_receipt(bob), _args(bob, first))
    _with_policy(bob, tmp_path, _CLAUDE_OPENCODE)
    mixed = bob.apm("install")
    assert mixed.returncode == 0, _args(bob, mixed)

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    assert all((bob.project / p).is_file() for p in cursor), args
    assert [p for p in _consumed_by(bob, "cursor") if p.startswith(".cursor/")] == cursor, (
        _receipt(bob),
        args,
    )
    assert "Removed" not in again.stdout, args


def test_a_harness_the_policy_refuses_is_never_recommended_or_recorded_as_hinted(
    tmp_path: Path,
) -> None:
    # #6915 review (harness_overlay:650): after a mixed detection saves only the allowed
    # opencode, the next install still detects cursor in the home folder; the unchanged
    # rule refuses it, so no "apm targets add cursor --local" hint is printed and cursor is
    # not recorded as hinted (its once-per-clone notice is kept for a policy that allows it).
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness=("cursor", "opencode"))
    _with_policy(bob, tmp_path, _CLAUDE_OPENCODE)
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    assert "targets add cursor" not in again.stdout + again.stderr, args
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert "cursor" not in (state.get("hinted") or ()), (state.get("hinted"), args)
    assert "opencode" in (state.get("choice") or ()), (state.get("choice"), args)


def test_a_harness_the_policy_allows_beside_the_team_is_still_hinted(tmp_path: Path) -> None:
    # #6915 review (overlay_withhold:894): the team is [claude] and the blocking rule
    # enforces claude. A developer with Claude Code and Cursor (saved as the clone's
    # choice) later installs OpenCode; the next install names OpenCode once and records it
    # as hinted, because [claude, opencode] passes the rule. Judging OpenCode without the
    # team's claude would refuse it.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness=("claude", "cursor"))
    _with_policy(bob, tmp_path, _ENFORCE_CLAUDE)
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    saved = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert "cursor" in (saved.get("choice") or ()), (saved.get("choice"), _args(bob, first))
    (bob.home / harness_home_dir("opencode")).mkdir(parents=True, exist_ok=True)

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    assert "targets add opencode" in again.stdout + again.stderr, args
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert "opencode" in (state.get("hinted") or ()), (state.get("hinted"), args)


_CLAUDE_COPILOT_KIRO = (
    'name: claude-copilot-kiro\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n      - copilot\n      - kiro\n"
)


def test_a_receipt_only_refused_harness_keeps_its_claim_when_the_team_takes_its_root(
    tmp_path: Path,
) -> None:
    # #6915 review (template.py:304): a one-off --target cursor receipts cursor's
    # .agents/skills copy; a mixed install under a rule that refuses cursor saves only
    # kiro (.kiro/skills), so cursor stays only in the receipt. The team then adds
    # copilot, which writes .agents/skills: the install adopts cursor's receipted copy
    # as APM's own (the receipt-aware withheld set), never refusing it as unknown.
    world = TeamWorld(tmp_path / "team")
    ana = _team_project(world)
    bob = world.dev("bob", harness=("cursor", "kiro"))
    once = bob.apm("install", "--target", "cursor")
    assert once.returncode == 0 and _consumed_by(bob, "cursor"), _args(bob, once)
    _with_policy(bob, tmp_path, _CLAUDE_COPILOT_KIRO)
    mixed = bob.apm("install")
    assert mixed.returncode == 0, _args(bob, mixed)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert state.get("choice") == ["kiro"], (state.get("choice"), _args(bob, mixed))
    assert _consumed_by(bob, "cursor"), _args(bob, mixed)  # receipt-only now
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: [claude, copilot]", 1))
    assert ana.apm("install").returncode == 0
    ana.commit_push("the team adds copilot")
    bob.pull()

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "no trustworthy local deployment baseline" not in result.stdout + result.stderr, args
    assert (bob.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args
