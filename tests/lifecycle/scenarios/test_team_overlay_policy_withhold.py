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
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_CLAUDE_ONLY = (
    'name: claude-only\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n"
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
    ana = _team_project(world)
    # An agent: opencode writes it under its own .opencode folder (skills go to the
    # shared .agents/skills), so that folder becomes APM's output after the first install.
    ana.write("packages/helper/apm.yml", "name: helper\nversion: 1.0.0\n")
    ana.write(
        "packages/helper/.apm/agents/helper.agent.md",
        "---\nname: helper\ndescription: Helper\n---\nHelp.\n",
    )
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/helper\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("a helper agent")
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
