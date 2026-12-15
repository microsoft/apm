"""The personal harness overlay owner: source order, per-clone choice, joint plan (#5955)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apm_cli.install import harness_overlay as overlay
from apm_cli.install.harness_overlay import PersonalChoice, PlannedOutput

pytestmark = pytest.mark.component


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    return root


def _commit(root: Path, relative: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", relative], check=True)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    return home


def test_a_tracked_project_folder_is_the_teams_signal_never_a_personal_one(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".claude/settings.json")
    (project / ".cursor").mkdir()

    choice = overlay.personal_choice(project, env={}, home=home)

    assert choice == PersonalChoice(("cursor",), overlay.SOURCE_UNTRACKED)


@pytest.mark.parametrize(
    ("saved", "session", "in_home", "expected"),
    [
        pytest.param(
            ("opencode",), True, True, PersonalChoice(("opencode",), overlay.SOURCE_SAVED)
        ),
        pytest.param(None, True, True, PersonalChoice(("cursor",), overlay.SOURCE_SESSION)),
        pytest.param(None, False, True, PersonalChoice(("claude",), overlay.SOURCE_HOME)),
        pytest.param(None, False, False, PersonalChoice(("codex",), overlay.SOURCE_UNTRACKED)),
    ],
    ids=["saved-wins", "session-next", "home-next", "untracked-last"],
)
def test_the_first_source_that_names_a_harness_wins(
    tmp_path: Path, home: Path, saved, session, in_home, expected
) -> None:
    project = _repo(tmp_path / "p")
    (project / ".codex").mkdir()
    if in_home:
        (home / ".claude").mkdir()
    if saved is not None:
        overlay.save_choice(project, saved)
    env = {"CURSOR_TRACE_ID": "1"} if session else {}

    assert overlay.personal_choice(project, env=env, home=home) == expected


def test_the_saved_choice_lives_in_this_worktrees_git_dir(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")

    path = overlay.save_choice(project, ["cursor", "cursor"])

    assert path == (project / ".git" / "apm" / "personal-harness.json")
    assert overlay.read_saved_choice(project) == ("cursor",)
    assert (
        subprocess.run(
            ["git", "-C", str(project), "status", "--porcelain"], capture_output=True, text=True
        ).stdout
        == ""
    )


def test_outside_git_the_choice_lives_under_apm_home(tmp_path: Path, home: Path) -> None:
    project = tmp_path / "plain"
    project.mkdir()

    path = overlay.save_choice(project, [])

    assert home / ".apm" / "projects" in path.parents
    assert overlay.read_saved_choice(project) == ()


def test_a_target_flag_beyond_the_team_set_is_the_personal_choice() -> None:
    saved = PersonalChoice(("codex",), overlay.SOURCE_SAVED)

    assert overlay.personal_targets(["claude"], ["cursor"], saved) == PersonalChoice(
        ("cursor",), overlay.SOURCE_FLAG
    )
    assert overlay.personal_targets(["claude", "codex"], [], saved) == PersonalChoice(
        (), overlay.SOURCE_SAVED
    )


def _out(destination: str, digest: str = "a", **kw) -> PlannedOutput:
    return PlannedOutput(
        harness=kw.pop("harness", "cursor"), destination=destination, digest=digest, **kw
    )


def test_a_personal_output_with_no_claim_on_it_is_written() -> None:
    plan = overlay.plan_personal([], [_out(".cursor/rules/r.mdc")], team_harnesses=["claude"])

    assert [o.destination for o in plan.write] == [".cursor/rules/r.mdc"]
    assert plan.withheld == () and plan.reuse == ()


@pytest.mark.parametrize(
    ("team", "personal", "tracked", "reason"),
    [
        pytest.param(
            [],
            _out(".cursor/mcp.json", entry_key="srv"),
            [".cursor/mcp.json"],
            overlay.WITHHELD_TRACKED,
            id="tracked-merged-file",
        ),
        pytest.param(
            [_out(".cursor/rules/r.mdc", "team", harness="claude")],
            _out(".cursor/rules/r.mdc", "mine"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-destination-different-bytes",
        ),
        pytest.param(
            [_out(".cursor/mcp.json", "team", entry_key="srv", harness="claude")],
            _out(".cursor/mcp.json", "mine", entry_key="srv"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-native-entry",
        ),
        pytest.param(
            [_out(".agents/skills/review/SKILL.md", "team", skill="review", harness="copilot")],
            _out(".cursor/skills/review/SKILL.md", "mine", skill="review"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-visible-skill-name",
        ),
        pytest.param(
            [],
            _out(".agents/skills/mine/SKILL.md", skill="mine"),
            [],
            overlay.WITHHELD_SHARED_ROOT,
            id="adds-to-a-team-read-root",
        ),
    ],
)
def test_the_team_wins_every_collision(team, personal, tracked, reason) -> None:
    plan = overlay.plan_personal(team, [personal], team_harnesses=["copilot"], tracked=tracked)

    assert plan.write == ()
    assert [(w.output, w.reason) for w in plan.withheld] == [(personal, reason)]


def test_an_identical_team_output_is_reused_not_written_twice() -> None:
    team = [_out(".agents/skills/review/SKILL.md", "same", skill="review", harness="copilot")]
    mine = _out(".agents/skills/review/SKILL.md", "same", skill="review")

    plan = overlay.plan_personal(team, [mine], team_harnesses=["copilot"])

    assert plan.reuse == (mine,) and plan.write == () and plan.withheld == ()


def test_a_harness_that_ignores_git_ignored_files_is_withheld_not_silently_broken() -> None:
    mine = _out(".cursor/rules/r.mdc")

    plan = overlay.plan_personal(
        [], [mine], team_harnesses=["claude"], loads_ignored={"cursor": False}
    )

    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_IGNORED)]
